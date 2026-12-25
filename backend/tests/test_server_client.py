"""Server-client protocol tests: discovery, CORS, open mode and the operator invites API.

Runs against the in-memory fakes. CORS is wired when ``app.main`` is imported,
so the configured origin and regex cases run in a subprocess with their own env.
"""

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import pytest_asyncio
from pydantic import ValidationError

from app import config, main
from app.auth import hash_token
from app.config import Config
from app.models import Tenant, TenantKind
from app.ratelimit import limiter
from app.storage import store
from app.workspace import build_connect_uri

OPERATOR = {"Authorization": "Bearer static-operator-token"}
MEMBER = {"Authorization": "Bearer member-token"}
INFO_KEYS = {
    "service", "protocol_version", "server_name", "public_server_url", "version", "commit",
    "auth_mode", "invites_enabled", "embedding_provider", "classification_provider",
    "classification_model", "operator_name", "operator_contact", "privacy_url", "terms_url",
    "source_url",
}


@pytest_asyncio.fixture
async def make_client(fake_redis, monkeypatch):
    """Build an app client under the given environment, with auth on by default."""
    clients = []

    async def build(**env):
        values = {"AUTH_DISABLED": "false", "API_AUTH_TOKEN": "static-operator-token", **env}
        for name, value in values.items():
            monkeypatch.setenv(name, value)
        config.get_config.cache_clear()
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://localhost")
        clients.append(client)
        return client

    yield build
    for client in clients:
        await client.aclose()
    config.get_config.cache_clear()


@pytest_asyncio.fixture
async def client(make_client, fake_db):
    await fake_db.create_tenant(Tenant(id="default", name="Default", kind=TenantKind.LAB))
    await fake_db.create_tenant(
        Tenant(id="member", name="Member", kind=TenantKind.LAB, token_ref=hash_token("member-token")))
    return await make_client(PUBLIC_SERVER_URL="https://baskr.example/")


# --- discovery -------------------------------------------------------------


async def test_server_info_with_auth_enabled(make_client):
    client = await make_client(
        SERVER_NAME="Example Lab", PUBLIC_SERVER_URL="https://baskr.example/", BUILD_COMMIT="abc1234",
        OPERATOR_NAME="Operator", OPERATOR_CONTACT="ops@baskr.example",
        PRIVACY_URL="https://baskr.example/privacy", TERMS_URL="https://baskr.example/terms",
        SOURCE_URL="https://code.example/baskr", CLASSIFY_MODEL="test-classifier")
    response = await client.get("/api/server/info")
    assert response.status_code == 200
    assert response.json() == {
        "service": "baskr",
        "protocol_version": 1,
        "server_name": "Example Lab",
        "public_server_url": "https://baskr.example",
        "version": "0.2.0",
        "commit": "abc1234",
        "auth_mode": "token_and_invite",
        "invites_enabled": True,
        "embedding_provider": "openai",
        "classification_provider": "anthropic",
        "classification_model": "test-classifier",
        "operator_name": "Operator",
        "operator_contact": "ops@baskr.example",
        "privacy_url": "https://baskr.example/privacy",
        "terms_url": "https://baskr.example/terms",
        "source_url": "https://code.example/baskr",
    }


async def test_server_info_with_auth_disabled(make_client):
    client = await make_client(AUTH_DISABLED="true")
    body = (await client.get("/api/server/info")).json()
    assert body["auth_mode"] == "local_open"
    assert body["invites_enabled"] is False
    assert body["server_name"] == "baskr Server"
    assert body["public_server_url"] == ""


async def test_server_info_falls_back_to_build_revision(make_client, monkeypatch):
    monkeypatch.setattr(main, "build_revision", lambda: "feedface")
    client = await make_client(BUILD_COMMIT="")
    assert (await client.get("/api/server/info")).json()["commit"] == "feedface"


@pytest.mark.parametrize("auth_disabled", ["true", "false"])
async def test_server_info_never_leaks_secrets(make_client, auth_disabled):
    secrets = {
        "API_AUTH_TOKEN": "leak-static-token",
        "OPENAI_API_KEY": "leak-openai",
        "ANTHROPIC_API_KEY": "leak-anthropic",
        "NCBI_API_KEY": "leak-ncbi",
        "DATABASE_URL": "postgresql://leak-user:leak-password@10.1.2.3:5432/leak",
        "REDIS_URL": "redis://:leak-redis@10.1.2.4:6379",
        "OLLAMA_URL": "http://127.0.0.1:11999",
        "CONTACT_EMAIL": "leak-contact@baskr.example",
    }
    client = await make_client(AUTH_DISABLED=auth_disabled, **secrets)
    response = await client.get("/api/server/info")
    assert set(response.json()) == INFO_KEYS
    for fragment in ("leak", "10.1.2.", "127.0.0.1", "11999"):
        assert fragment not in response.text


async def test_server_info_uses_default_rate_limit(make_client):
    client = await make_client()
    limiter.reset()
    limiter.enabled = True
    try:
        allowed = int(config.get_config().rate_limit_default.split("/")[0])
        codes = [(await client.get("/api/server/info")).status_code for _ in range(allowed + 1)]
    finally:
        limiter.enabled = False
        limiter.reset()
    assert codes == [200] * allowed + [429]


async def test_health_identifies_service(make_client):
    client = await make_client()
    body = (await client.get("/api/health")).json()
    assert body["service"] == "baskr"
    assert body["protocol_version"] == 1
    assert {"status", "postgres", "redis", "scheduler"} <= set(body)


async def test_workspace_instance_identifies_server(make_client):
    client = await make_client(SERVER_NAME="Example Lab")
    body = (await client.get("/api/workspace/instance")).json()
    assert body["server_name"] == "Example Lab"
    assert body["protocol_version"] == 1
    assert body["local_mode"] is False
    assert body["version"] == "0.2.0"


# --- configuration ---------------------------------------------------------


@pytest.mark.parametrize("value, expected", [
    ("http://ollama:11434", "http://ollama:11434"),
    ("http://ollama:11434/", "http://ollama:11434"),
    ("https://ollama", "https://ollama"),
    ("http://127.0.0.1:11434", "http://127.0.0.1:11434"),
    ("http://localhost:11434", "http://localhost:11434"),
    ("http://[::1]:11434", "http://[::1]:11434"),
])
def test_ollama_url_accepts_local_hosts(value, expected):
    assert Config(_env_file=None, ollama_url=value).ollama_url == expected


@pytest.mark.parametrize("value", [
    "http://outside.example:11434",
    "http://ollama.outside.example:11434",
    "http://notollama:11434",
    "http://ollama@outside.example",
    "http://user@ollama:11434",
    "http://user:password@ollama:11434",
    "http://:password@ollama:11434",
    "http://ollama:11434/api",
    "http://ollama:11434?x=1",
    "http://ollama:11434#fragment",
    "ftp://ollama:11434",
    "http://@ollama:11434",
    "http://:@ollama:11434",
    "http://ollama:bad",
    "http://ollama:99999",
    "http://ollama:-1",
    "http://ollama:0",
    "http://ollama:",
    "http://ollama:/",
    "http://ollama:11434?",
    "http://ollama:11434#",
    "http://ollama:11434//",
    "http://[::1]evil:11434",
    "http://[::1",
    "http:\\\\ollama:11434",
    "http://ollama\\@outside.example",
    " http://ollama:11434",
    "http://ollama:11434 ",
    "http://ollama:11434\n",
    "http://oll\tama:11434",
    "http://ollama\x00:11434",
    "http://ollama\x85:11434",
    "http://ollama\u2028:11434",
    "",
])
def test_ollama_url_rejects_everything_else(value):
    with pytest.raises(ValidationError):
        Config(_env_file=None, ollama_url=value)


@pytest.mark.parametrize("value, expected", [
    ("", ""),
    ("https://baskr.example", "https://baskr.example"),
    ("https://baskr.example/", "https://baskr.example"),
    ("http://192.0.2.10:8000/", "http://192.0.2.10:8000"),
    ("HTTPS://BASKR.Example:8443/", "https://baskr.example:8443"),
    ("http://[2001:DB8::1]:8000/", "http://[2001:db8::1]:8000"),
])
def test_public_server_url_is_normalized(value, expected):
    assert Config(_env_file=None, public_server_url=value).public_server_url == expected


@pytest.mark.parametrize("value", [
    "https://user:password@baskr.example",
    "https://user@baskr.example",
    "ftp://baskr.example",
    "javascript:alert(1)",
    "baskr.example",
    "https://",
    "https:baskr.example",
    "https:///baskr.example",
    "https://@baskr.example",
    "https://:@baskr.example",
    "https://:password@baskr.example",
    "https://baskr.example/lab",
    "https://baskr.example//",
    "https://baskr.example?x=1",
    "https://baskr.example?",
    "https://baskr.example#x",
    "https://baskr.example/#",
    "https://baskr.example:bad",
    "https://baskr.example:99999",
    "https://baskr.example:0",
    "https://baskr.example:",
    "https://baskr.example:/",
    "https://[::1",
    "https://[::1]evil",
    "https:\\\\baskr.example",
    "https://baskr.example\\@evil.example",
    " ",
    " https://baskr.example",
    "https://baskr.example ",
    "https://baskr .example",
    "https://baskr\t.example",
    "https://baskr.example\r\nAUTH_DISABLED=true",
    "https://baskr\x00.example",
    "https://baskr\x7f.example",
    "https://baskr\x85.example",
    "https://baskr\x9f.example",
    "https://baskr\u2028.example",
    "https://baskr\u2029.example",
])
def test_public_server_url_rejects_unsafe_values(value):
    with pytest.raises(ValidationError):
        Config(_env_file=None, public_server_url=value)


def test_cors_origin_regex_validation():
    assert Config(_env_file=None).cors_allowed_origin_regex == ""
    pattern = r"https://preview-[a-z0-9]+\.baskr\.example"
    assert Config(_env_file=None, auth_disabled=False,
                  cors_allowed_origin_regex=pattern).cors_allowed_origin_regex == pattern
    with pytest.raises(ValidationError, match="CORS_ALLOWED_ORIGIN_REGEX"):
        Config(_env_file=None, auth_disabled=False, cors_allowed_origin_regex="https://(unclosed")


@pytest.mark.parametrize("auth_disabled", [True, False])
@pytest.mark.parametrize("value", ["*", "https://app.baskr.example,*", "https://*.baskr.example", "http://localhost:*"])
def test_cors_origins_reject_wildcards(auth_disabled, value):
    with pytest.raises(ValidationError, match="not wildcards"):
        Config(_env_file=None, auth_disabled=auth_disabled, cors_allowed_origins=value)


def test_open_mode_accepts_loopback_origins():
    origins = ["http://localhost:5173", "http://127.0.0.1:4173", "https://[::1]:8443"]
    assert Config(_env_file=None, auth_disabled=True,
                  cors_allowed_origins=",".join(origins)).cors_allowed_origins == origins
    assert Config(_env_file=None, auth_disabled=True, cors_allowed_origins="").cors_allowed_origins == []


@pytest.mark.parametrize("origin", [
    "https://app.baskr.example", "http://192.0.2.10:5173", "http://0.0.0.0:5173", "http://localhost.evil.example",
])
def test_open_mode_rejects_other_origins(origin):
    with pytest.raises(ValidationError, match="only loopback origins"):
        Config(_env_file=None, auth_disabled=True, cors_allowed_origins=f"http://localhost:5173,{origin}")
    Config(_env_file=None, auth_disabled=False, cors_allowed_origins=origin)


@pytest.mark.parametrize("origin", [
    "http://localhost@evil.example", "http://localhost:bad", "null", "localhost:5173",
])
def test_cors_origins_reject_malformed_values(origin):
    with pytest.raises(ValidationError, match="CORS_ALLOWED_ORIGINS entries"):
        Config(_env_file=None, auth_disabled=False, cors_allowed_origins=origin)


def test_cors_origins_are_canonicalized_for_middleware_and_open_mode():
    cfg = Config(_env_file=None, auth_disabled=True,
                 cors_allowed_origins="http://localhost:5173/,HTTP://127.0.0.1:4173/,http://localhost:80/,https://[::1]:443/")
    assert cfg.cors_allowed_origins == [
        "http://localhost:5173", "http://127.0.0.1:4173", "http://localhost", "https://[::1]",
    ]


def test_open_mode_rejects_origin_regex():
    with pytest.raises(ValidationError, match="must be empty when AUTH_DISABLED"):
        Config(_env_file=None, auth_disabled=True, cors_allowed_origin_regex="http://localhost:[0-9]+")


def test_config_errors_do_not_echo_secrets():
    with pytest.raises(ValidationError) as caught:
        Config(_env_file=None, auth_disabled=True, cors_allowed_origins="https://app.baskr.example",
               database_url="leak-database", openai_api_key="leak-key")
    assert "leak" not in str(caught.value)


# --- CORS ------------------------------------------------------------------

_PREFLIGHT = """
import asyncio, json, sys
import httpx
from app import main

async def run():
    out = {}
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        for origin in sys.argv[1:]:
            response = await client.options("/api/server/info", headers={
                "Origin": origin,
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "authorization",
            })
            out[origin] = [response.status_code, dict(response.headers)]
    print(json.dumps(out))

asyncio.run(run())
"""


def _preflight(*origins, **env):
    result = subprocess.run(
        [sys.executable, "-c", _PREFLIGHT, *origins], capture_output=True, text=True, timeout=120,
        env={**os.environ, "AUTH_DISABLED": "false", **env})
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_cors_preflight_with_origin_list_and_regex():
    listed = "https://app.baskr.example"
    preview = "https://preview-42.baskr.example"
    # The regex must match the whole origin, not a prefix of it.
    blocked = ["https://evil.example", preview + ".evil.example"]
    results = _preflight(
        listed, preview, *blocked,
        CORS_ALLOWED_ORIGINS=listed,
        CORS_ALLOWED_ORIGIN_REGEX=r"https://preview-[0-9]+\.baskr\.example")
    for origin in (listed, preview):
        status, headers = results[origin]
        assert status == 200
        assert headers["access-control-allow-origin"] == origin
        assert "authorization" in headers["access-control-allow-headers"].lower()
    for origin in blocked:
        status, headers = results[origin]
        assert status == 400
        assert "access-control-allow-origin" not in headers
    for _, headers in results.values():
        assert "access-control-allow-credentials" not in headers


def test_empty_cors_regex_allows_only_listed_origins():
    listed = "https://app.baskr.example"
    results = _preflight(listed, "https://evil.example",
                         CORS_ALLOWED_ORIGINS=listed, CORS_ALLOWED_ORIGIN_REGEX="")
    assert results[listed][0] == 200
    assert results["https://evil.example"][0] == 400


async def test_cors_and_open_mode_agree_on_trailing_slash(make_client):
    client = await make_client(AUTH_DISABLED="true", CORS_ALLOWED_ORIGINS="http://localhost:5173/")
    response = await client.post("/api/context/text", json={"text": "note"}, headers={"Origin": "http://localhost:5173"})
    assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert response.status_code != 403


async def test_cors_exposes_response_headers(make_client):
    client = await make_client()
    response = await client.get("/api/server/info", headers={"Origin": "http://localhost:5173"})
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
    exposed = {name.strip() for name in response.headers["access-control-expose-headers"].split(",")}
    assert exposed == {"Retry-After", "Content-Disposition", "X-Request-ID"}


# --- open mode -------------------------------------------------------------

# An unknown path: 404 means the request got past the open-mode checks.
PROBE = "/api/open-mode-probe"
CROSS_ORIGIN = {"detail": "Cross-origin request blocked while authentication is disabled."}


@pytest.mark.parametrize("host", [
    "localhost", "localhost:8000", "LOCALHOST:8000", "127.0.0.1", "127.0.0.1:8000", "[::1]", "[::1]:8000",
])
async def test_open_mode_accepts_loopback_hosts(make_client, host):
    client = await make_client(AUTH_DISABLED="true")
    assert (await client.get("/api/server/info", headers={"Host": host})).status_code == 200


@pytest.mark.parametrize("host", [
    "evil.example", "evil.example:8000", "localhost.evil.example", "127.0.0.1.evil.example", "192.0.2.10:8000",
    "0.0.0.0:8000", "test", "testserver", "", " ", "::1", "[::1", "[::1]evil", "[::1]:bad", "[::2]:8000",
    "localhost:bad", "localhost:99999", "localhost:", "localhost/", "localhost@evil.example", "evil@localhost",
    "localhost?", "localhost#", "localhost\\evil", "localhost, evil.example",
])
@pytest.mark.parametrize("method", ["GET", "POST", "OPTIONS"])
async def test_open_mode_rejects_other_hosts(make_client, method, host):
    client = await make_client(AUTH_DISABLED="true")
    assert (await client.request(method, "/api/server/info", headers={"Host": host})).status_code == 403


async def test_open_mode_rejects_repeated_and_missing_hosts(make_client):
    await make_client(AUTH_DISABLED="true")

    async def status(*hosts):
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        await main.app({
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
            "path": "/api/server/info", "raw_path": b"/api/server/info", "query_string": b"", "root_path": "",
            "headers": [(b"host", host) for host in hosts], "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 8000),
        }, receive, send)
        return sent[0]["status"]

    assert await status(b"localhost") == 200
    assert await status(b"localhost", b"evil.example") == 403
    assert await status() == 403


@pytest.mark.parametrize("peer, expected", [
    (("testclient", 50000), 200), (None, 200), (("127.0.0.1", 50000), 403), (("192.0.2.10", 50000), 403),
])
async def test_testserver_host_is_only_for_in_process_clients(make_client, peer, expected):
    await make_client(AUTH_DISABLED="true")
    transport = httpx.ASGITransport(app=main.app, client=peer)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.get("/api/server/info")).status_code == expected


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize("headers, blocked", [
    ({}, False),
    ({"Origin": "http://localhost:5173"}, False),
    ({"Origin": "HTTP://LOCALHOST:5173"}, False),
    ({"Origin": "http://[::1]:4173"}, False),
    ({"Origin": "http://localhost:5173", "Sec-Fetch-Site": "cross-site"}, False),
    ({"Sec-Fetch-Site": "same-origin"}, False),
    ({"Sec-Fetch-Site": "None"}, False),
    ({"Origin": "https://evil.example"}, True),
    ({"Origin": "https://evil.example", "Sec-Fetch-Site": "same-origin"}, True),
    # Loopback, but not listed: another local app must not get access.
    ({"Origin": "http://localhost:9999"}, True),
    ({"Origin": "https://localhost:5173"}, True),
    ({"Origin": "http://127.0.0.1:5173"}, True),
    ({"Origin": "null"}, True),
    ({"Origin": ""}, True),
    ({"Origin": "http://localhost:bad"}, True),
    ({"Origin": "http://evil@localhost:5173"}, True),
    ({"Sec-Fetch-Site": "cross-site"}, True),
    ({"Sec-Fetch-Site": "Same-Site"}, True),
    ({"Sec-Fetch-Site": ""}, True),
])
async def test_open_mode_checks_origin_of_writes(make_client, method, headers, blocked):
    client = await make_client(AUTH_DISABLED="true", CORS_ALLOWED_ORIGINS="http://localhost:5173/,http://[::1]:4173")
    response = await client.request(method, PROBE, headers=headers)
    assert response.status_code == (403 if blocked else 404)
    if blocked:
        assert response.json() == CROSS_ORIGIN


async def test_open_mode_origin_must_be_loopback_even_if_listed(make_client, monkeypatch):
    client = await make_client(AUTH_DISABLED="true")
    monkeypatch.setattr(config.get_config(), "cors_allowed_origins", ["https://app.baskr.example"])
    response = await client.post(PROBE, headers={"Origin": "https://app.baskr.example"})
    assert response.status_code == 403


async def test_open_mode_blocks_write_before_it_runs(make_client, fake_db):
    client = await make_client(AUTH_DISABLED="true")
    # A "simple" request: browsers send it cross-site without a CORS preflight.
    response = await client.post("/api/context/text", content='{"text": "planted"}',
                                 headers={"Origin": "https://evil.example", "Content-Type": "text/plain"})
    assert response.status_code == 403
    assert await store.list_all_context() == []


async def test_open_mode_reads_are_not_origin_checked(make_client):
    client = await make_client(AUTH_DISABLED="true")
    response = await client.get("/api/server/info", headers={"Origin": "https://evil.example"})
    assert response.status_code == 200
    # Without this header the browser keeps the response from the page.
    assert "access-control-allow-origin" not in response.headers


async def test_host_and_origin_are_unrestricted_with_auth_enabled(make_client):
    client = await make_client()
    assert (await client.get("/api/server/info", headers={"Host": "baskr.example"})).status_code == 200
    response = await client.post(PROBE, headers={"Host": "baskr.example", "Origin": "https://evil.example"})
    assert response.status_code == 404


# --- connect links ---------------------------------------------------------


def test_connect_uri_encoding():
    assert build_connect_uri("https://baskr.example/") == "baskr://connect?server=https%3A%2F%2Fbaskr.example"
    uri = build_connect_uri("https://baskr.example:8443/lab", "a+b/c&d=e")
    assert uri == "baskr://connect?server=https%3A%2F%2Fbaskr.example%3A8443%2Flab&invite=a%2Bb%2Fc%26d%3De"
    assert parse_qs(urlsplit(uri).query) == {
        "server": ["https://baskr.example:8443/lab"], "invite": ["a+b/c&d=e"]}


@pytest.mark.parametrize("value", ["", "   "])
def test_connect_uri_needs_a_server(value):
    assert build_connect_uri(value, "code") == ""


# --- operator invites ------------------------------------------------------


@pytest.mark.parametrize("method, path", [
    ("GET", "/api/operator/invites"),
    ("POST", "/api/operator/invites"),
    ("POST", "/api/operator/invites/1/revoke"),
])
async def test_invite_routes_require_operator(client, fake_db, method, path):
    await store.create_invite("hash", "existing", datetime.now(timezone.utc) + timedelta(days=1), 1)
    body = {"json": {}} if method == "POST" else {}
    assert (await client.request(method, path, **body)).status_code == 401
    assert (await client.request(method, path, headers=MEMBER, **body)).status_code == 403
    # Rejected calls neither created nor revoked anything.
    assert [invite["revoked"] for invite in await store.list_invites()] == [False]
    assert (await client.request(method, path, headers=OPERATOR, **body)).status_code == 200


@pytest.mark.parametrize("method, path, body", [
    ("POST", "/api/invites/redeem", {"code": "open-code", "workspace_name": "New Lab"}),
    ("GET", "/api/operator/invites", None),
    ("POST", "/api/operator/invites", {}),
    ("POST", "/api/operator/invites/1/revoke", None),
])
@pytest.mark.parametrize("headers", [{}, OPERATOR])
async def test_open_mode_disables_invite_routes(make_client, fake_db, method, path, body, headers):
    client = await make_client(AUTH_DISABLED="true")
    await store.create_invite(hash_token("open-code"), "existing", datetime.now(timezone.utc) + timedelta(days=1), 1)
    response = await client.request(method, path, headers=headers, json=body)
    assert response.status_code == 409
    assert response.json() == {"detail": "Invites are disabled while authentication is disabled."}
    assert [(i["uses"], i["revoked"]) for i in await store.list_invites()] == [(0, False)]


async def test_operator_tenant_can_manage_invites(client, fake_db):
    fake_db.tenants["member"].is_operator = True
    assert (await client.get("/api/operator/invites", headers=MEMBER)).status_code == 200


async def test_create_invite(client, fake_db):
    before = datetime.now(timezone.utc)
    response = await client.post("/api/operator/invites", headers=OPERATOR,
                                 json={"note": "  Pilot lab  ", "expires_days": 7, "max_uses": 3})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {"id", "code", "note", "expires_at", "max_uses", "connect_uri"}
    assert body["note"] == "Pilot lab"
    assert body["max_uses"] == 3
    expires = datetime.fromisoformat(body["expires_at"])
    assert before + timedelta(days=7) <= expires <= datetime.now(timezone.utc) + timedelta(days=7)
    assert body["connect_uri"] == build_connect_uri("https://baskr.example", body["code"])
    # Only the hash is stored, and it is never returned.
    assert list(fake_db.invites) == [hash_token(body["code"])]
    assert hash_token(body["code"]) not in response.text


async def test_create_invite_defaults_without_public_url(make_client, fake_db):
    client = await make_client(PUBLIC_SERVER_URL="")
    body = (await client.post("/api/operator/invites", headers=OPERATOR, json={})).json()
    assert body["connect_uri"] == ""
    assert body["note"] == ""
    assert body["max_uses"] == 1
    remaining = datetime.fromisoformat(body["expires_at"]) - datetime.now(timezone.utc)
    assert timedelta(days=29) < remaining <= timedelta(days=30)


@pytest.mark.parametrize("body", [
    {"note": "x" * 201}, {"expires_days": 0}, {"expires_days": 366}, {"max_uses": 0}, {"max_uses": 101},
])
async def test_create_invite_bounds(client, fake_db, body):
    response = await client.post("/api/operator/invites", headers=OPERATOR, json=body)
    assert response.status_code == 422
    assert fake_db.invites == {}


async def test_list_invites_reports_active_state(client, fake_db):
    now = datetime.now(timezone.utc)
    later, earlier = now + timedelta(days=1), now - timedelta(days=1)
    for name, expires_at in [
        ("active", later), ("expired", earlier), ("exhausted", later), ("revoked", later),
        ("naive active", later.replace(tzinfo=None)), ("naive expired", earlier.replace(tzinfo=None)),
    ]:
        await store.create_invite(f"secret-hash-{name}", name, expires_at, 2)
    fake_db.invites["secret-hash-active"]["uses"] = 1
    fake_db.invites["secret-hash-exhausted"]["uses"] = 2
    fake_db.invites["secret-hash-revoked"]["revoked"] = True
    # The real query omits the hash; the route must not depend on that.
    for code_hash, invite in fake_db.invites.items():
        invite["code_hash"] = code_hash

    response = await client.get("/api/operator/invites", headers=OPERATOR)
    assert response.status_code == 200
    assert "code_hash" not in response.text and "secret-hash" not in response.text
    invites = response.json()["invites"]
    for invite in invites:
        assert set(invite) == {"id", "note", "expires_at", "max_uses", "uses", "revoked", "active"}
        assert datetime.fromisoformat(invite["expires_at"]).tzinfo is not None
    assert {invite["note"]: invite["active"] for invite in invites} == {
        "active": True, "expired": False, "exhausted": False, "revoked": False,
        "naive active": True, "naive expired": False,
    }


async def test_revoke_unknown_invite(client):
    response = await client.post("/api/operator/invites/999/revoke", headers=OPERATOR)
    assert response.status_code == 404


async def test_invite_to_session_flow(client):
    async def redeem(code):
        # No credentials: the invite code is all a new client has.
        return await client.post("/api/invites/redeem", json={"code": code, "workspace_name": "New Lab"})

    async def session(token):
        return await client.get("/api/auth/session", headers={"Authorization": f"Bearer {token}"})

    created = (await client.post("/api/operator/invites", headers=OPERATOR, json={"max_uses": 2})).json()
    code = parse_qs(urlsplit(created["connect_uri"]).query)["invite"][0]

    redeemed = await redeem(code)
    assert redeemed.status_code == 200
    old = redeemed.json()["token"]
    tenant = (await session(old)).json()["tenant"]
    assert tenant["name"] == "New Lab"
    assert tenant["is_operator"] is False

    rotated = await client.post("/api/auth/rotate", headers={"Authorization": f"Bearer {old}"})
    assert rotated.status_code == 200
    assert (await session(old)).status_code == 401
    current = await session(rotated.json()["token"])
    assert current.status_code == 200
    assert current.json()["tenant"]["id"] == tenant["id"]

    revoked = await client.post(f"/api/operator/invites/{created['id']}/revoke", headers=OPERATOR)
    assert revoked.status_code == 200
    assert revoked.json() == {"id": created["id"], "revoked": True}
    # One use was left, so only the revocation can be what blocks this.
    assert (await redeem(code)).status_code == 400
    listed = (await client.get("/api/operator/invites", headers=OPERATOR)).json()["invites"]
    assert [(i["uses"], i["revoked"], i["active"]) for i in listed] == [(1, True, False)]
    # Revoking an invite does not cut off workspaces that already redeemed it.
    assert (await session(rotated.json()["token"])).status_code == 200
