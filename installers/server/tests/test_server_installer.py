"""Tests for the baskr Server installer, its web wizard, and its launchers.

Nothing here needs Docker. Run from the repository root:

    python -m pytest -q installers/server/tests
"""
from __future__ import annotations

import asyncio
import contextlib
import http.client
import io
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

import server_installer as si  # noqa: E402
import wizard  # noqa: E402

KEY = "test-key-placeholder"
SECRETS = {"postgres_password": "pg-secret", "operator_token": "op-secret", "initial_invite_code": "inv-secret"}


def make(**changes) -> si.ServerConfig:
    base = si.ServerConfig(public_server_url="http://127.0.0.1:8000", anthropic_api_key=KEY)
    return replace(base, **changes)


def lan(**changes) -> si.ServerConfig:
    return make(**{"deploy_mode": "lan", "bind_host": "0.0.0.0", "public_server_url": "http://192.168.1.20:8000", **changes})


def public(**changes) -> si.ServerConfig:
    return make(**{"deploy_mode": "public_https", "public_server_url": "https://baskr.example.org", **changes})


def tls(**changes) -> si.ServerConfig:
    return public(**{"enable_caddy_tls": True, **changes})


def errors(cfg: si.ServerConfig) -> dict[str, str]:
    with pytest.raises(si.ConfigError) as caught:
        si.validate_config(cfg)
    return caught.value.errors


def env_values(text: str) -> dict[str, str]:
    """Parse with python-dotenv (the backend's parser) when it is available."""
    try:
        from dotenv import dotenv_values
    except ImportError:
        names = re.findall(r"^([A-Z_]+)=", text, re.M)
        return {name: si.read_env_value(text, name) for name in names}
    return dict(dotenv_values(stream=io.StringIO(text), interpolate=False))


# --- validate_config -------------------------------------------------------


@pytest.mark.parametrize("cfg", [
    make(),
    make(auth_mode="local_open"),
    make(auth_mode="local_open", public_server_url="http://localhost:8000"),
    make(embedding_provider="openai", openai_api_key="test-openai-placeholder"),
    make(port=1024, public_server_url="http://127.0.0.1:1024"), make(port=65535, public_server_url="http://localhost:65535"),
    make(bind_host="::1", public_server_url="http://[::1]:8000"), make(bind_host="::1", public_server_url="http://localhost:8000"),
    make(bind_host="0:0:0:0:0:0:0:1", public_server_url="http://[0:0:0:0:0:0:0:1]:8000"),
    make(bind_host="127.0.0.2", public_server_url="http://127.0.0.2:8000"),
    lan(), lan(bind_host="100.64.0.5"), lan(bind_host="::"), lan(public_server_url="http://lab-server:8000"),
    public(), public(public_server_url="https://example.org:8443"), public(bind_host="::1"),
    tls(bind_host="0.0.0.0"), lan(public_server_url="https://baskr.example.org"),
    make(auth_mode="local_open", cors_allowed_origins=["http://localhost:5173", "http://127.0.0.1:4173", "http://[::1]:4173"]),
    tls(), tls(cors_allowed_origins=["https://app.example.org", "http://localhost:5173"]),
    tls(contact_email="ops@example.org", operator_name="O'Brien Lab", operator_contact="https://example.org/help"),
])
def test_valid_configurations(cfg):
    si.validate_config(cfg)


def test_validation_normalizes_without_changing_the_input():
    cfg = public(public_server_url="https://BASKR.example.org:443/", server_name="  Lab  ",
                 cors_allowed_origins=["https://App.example.org", "https://app.example.org:443", " "])
    out = si.validate_config(cfg)
    assert out.public_server_url == "https://baskr.example.org"
    assert out.server_name == "Lab"
    assert out.cors_allowed_origins == ["https://app.example.org"]
    assert cfg.server_name == "  Lab  "


@pytest.mark.parametrize("cfg", [
    make(auth_mode="local_open", bind_host="0.0.0.0"),
    make(auth_mode="local_open", bind_host="::"),
    make(auth_mode="local_open", bind_host="::1"),
    make(auth_mode="local_open", bind_host="192.168.1.20"),
    make(auth_mode="local_open", public_server_url="https://baskr.example.org"),
    lan(auth_mode="local_open"),
    lan(auth_mode="local_open", bind_host="127.0.0.1"),
    public(auth_mode="local_open"),
    tls(auth_mode="local_open"),
    make(auth_mode="local_open", enable_caddy_tls=True),
])
def test_open_server_never_leaves_loopback(cfg):
    assert "auth_mode" in errors(cfg)


@pytest.mark.parametrize("name", [
    "server_name", "deploy_mode", "bind_host", "public_server_url", "embedding_provider", "anthropic_api_key",
    "openai_api_key", "contact_email", "auth_mode", "operator_name", "operator_contact",
])
@pytest.mark.parametrize("bad", ["\n", "\r", "\x00", "\x1b", "\x7f", "\x85", "\u2028"])
def test_control_characters_are_refused_everywhere(name, bad):
    value = f"{getattr(tls(openai_api_key=KEY), name)}{bad}AUTH_DISABLED=true"
    assert name in errors(tls(**{name: value}))
    # A trailing break must be refused too, not trimmed.
    assert name in errors(tls(**{name: getattr(tls(openai_api_key=KEY), name) + bad}))


@pytest.mark.parametrize("origin", ["https://app.example.org", "http://192.168.1.20:4173", "http://localhost.example.org",
                                    "http://app.localhost", "http://127.0.0.2:4173"])
def test_open_server_allows_loopback_origins_only(origin):
    # The wizard asks for origins and sign-in on different steps, so both fields say why.
    found = errors(make(auth_mode="local_open", cors_allowed_origins=["http://localhost:5173", origin]))
    assert set(found) == {"cors_allowed_origins", "auth_mode"}
    si.validate_config(make(cors_allowed_origins=[origin]))


def test_control_characters_are_refused_in_origins():
    assert "cors_allowed_origins" in errors(make(cors_allowed_origins=["https://a.example\nAUTH_DISABLED=true"]))


@pytest.mark.parametrize("origin", [
    "*", "https://*", "https://*.example.org", "https://app.example.org/", "https://app.example.org/path",
    "https://app.example.org?x=1", "https://app.example.org?", "https://app.example.org#top",
    "https://user:pass@app.example.org", "https://user@app.example.org", "ftp://app.example.org",
    "app.example.org", "null", "https://", "https://a.example,https://b.example", "https://a b.example",
    "https://app.example.org:99999", "javascript:alert(1)",
])
def test_unsafe_origins_are_refused(origin):
    assert "cors_allowed_origins" in errors(make(cors_allowed_origins=[origin]))


@pytest.mark.parametrize("cfg", [
    public(public_server_url="http://baskr.example.org"),
    public(public_server_url="https://user:pass@baskr.example.org"),
    public(public_server_url="https://baskr.example.org?x=1"),
    public(public_server_url="https://baskr.example.org#x"),
    public(public_server_url="ftp://baskr.example.org"),
    public(public_server_url="baskr.example.org"),
    public(public_server_url="https://"),
    public(public_server_url=""),
    public(public_server_url="https://999.1.1.1"),
    public(public_server_url="https://localhost"),
    lan(public_server_url="http://127.0.0.1:8000"),
    make(port=8010), make(public_server_url="http://127.0.0.1"), make(public_server_url="https://127.0.0.1:8000"),
    make(public_server_url="http://192.168.1.20:8000"), make(public_server_url="http://[::1]:8000"),
    make(bind_host="::1"), make(bind_host="127.0.0.2"), make(bind_host="127.0.0.2", public_server_url="http://localhost:8000"),
    lan(public_server_url="http://0.0.0.0:8000"),
    tls(public_server_url="https://203.0.113.7"),
    tls(public_server_url="https://[2001:db8::1]"),
    tls(public_server_url="https://localhost"),
    tls(public_server_url="https://server"),
    tls(public_server_url="https://baskr.local"),
    tls(public_server_url="https://baskr.example.org:8443"),
    tls(public_server_url="https://baskr.example.org/baskr"),
    tls(public_server_url="https://baskr.example.org{evil}"),
    public(public_server_url="https://baskr.example.org:"),
    public(public_server_url="https://baskr.example.org:0"),
    public(public_server_url="https://baskr.example.org:99999"),
    public(public_server_url="https://baskr.example.org:x"),
    public(public_server_url="https://baskr.example .org"),
    public(public_server_url="https://baskr.example.org\\api"),
    public(public_server_url="https://baskr.example.org\t"),
])
def test_bad_server_urls_are_refused(cfg):
    assert "public_server_url" in errors(cfg)


@pytest.mark.parametrize("path", ["/baskr", "/baskr/", "/api", "//", "/.", "/%2e", "/;x"])
def test_server_url_is_an_origin_in_every_mode(path):
    for cfg in (make(), lan(), public(), tls()):
        assert "public_server_url" in errors(replace(cfg, public_server_url=cfg.public_server_url + path))
        assert si.validate_config(replace(cfg, public_server_url=cfg.public_server_url + "/")) == si.validate_config(cfg)


@pytest.mark.parametrize("host", ["", "localhost", "example.org", "127.0.0.1:80", "300.1.1.1", "fe80::1%eth0", "0.0.0.0 "
                                  "SERVER_PORT=1"])
def test_bind_host_must_be_an_address(host):
    assert "bind_host" in errors(lan(bind_host=host))


def test_local_mode_stays_on_loopback():
    assert "bind_host" in errors(make(bind_host="0.0.0.0"))


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.20"])
def test_public_server_without_caddy_is_not_published_in_plain_text(host):
    assert "bind_host" in errors(public(bind_host=host))


@pytest.mark.parametrize("port", [0, 80, 1023, 65536, -1, True, "8000", 8000.0])
def test_bad_ports_are_refused(port):
    assert "port" in errors(make(port=port))


@pytest.mark.parametrize("changes, name", [
    ({"anthropic_api_key": ""}, "anthropic_api_key"),
    ({"anthropic_api_key": "two words"}, "anthropic_api_key"),
    ({"anthropic_api_key": " "}, "anthropic_api_key"),
    ({"embedding_provider": "openai"}, "openai_api_key"),
    ({"embedding_provider": "openai", "openai_api_key": "two words"}, "openai_api_key"),
    ({"embedding_provider": "other"}, "embedding_provider"),
    ({"deploy_mode": "cloud"}, "deploy_mode"),
    ({"auth_mode": "none"}, "auth_mode"),
    ({"contact_email": "not-an-email"}, "contact_email"),
    ({"server_name": "  "}, "server_name"),
    ({"operator_name": "back\\slash"}, "operator_name"),
    ({"enable_caddy_tls": True}, "enable_caddy_tls"),
])
def test_other_refusals(changes, name):
    assert name in errors(make(**changes))


def test_caddy_needs_public_mode():
    assert "enable_caddy_tls" in errors(lan(enable_caddy_tls=True))


def test_keys_stay_out_of_reprs_and_errors():
    cfg = make(anthropic_api_key="private placeholder", openai_api_key="other-private")
    assert "private" not in repr(cfg)
    with pytest.raises(si.ConfigError) as caught:
        si.validate_config(cfg)
    assert "private" not in str(caught.value)
    assert not set(si.SECRET_FIELDS) & set(si.public_config(cfg))


def test_mapping_fills_defaults_from_the_mode():
    local = si.config_from_mapping({"port": "9000", "anthropic_api_key": KEY, "public_server_url": "", "bind_host": ""})
    assert (local.bind_host, local.port, local.public_server_url) == ("127.0.0.1", 9000, "http://127.0.0.1:9000")
    ipv6 = si.validate_config(si.config_from_mapping({"bind_host": "0:0:0:0:0:0:0:1", "anthropic_api_key": KEY}))
    assert (ipv6.bind_host, ipv6.public_server_url) == ("::1", "http://[::1]:8000")
    assert si.config_from_mapping({"deploy_mode": "lan"}).bind_host == "0.0.0.0"
    assert si.config_from_mapping({"deploy_mode": "public_https"}).bind_host == "127.0.0.1"
    assert si.config_from_mapping({"cors_allowed_origins": "http://a.example, http://b.example,"}).cors_allowed_origins == [
        "http://a.example", "http://b.example"]
    with pytest.raises(si.ConfigError) as caught:
        si.config_from_mapping({"port": "x", "enable_caddy_tls": "yes", "server_name": 3, "cors_allowed_origins": 4})
    assert set(caught.value.errors) == {"port", "enable_caddy_tls", "server_name", "cors_allowed_origins"}


# --- rendering -------------------------------------------------------------


def test_generated_secrets_are_long_and_unique():
    first, second = si.generate_secrets(), si.generate_secrets()
    assert set(first) == {"postgres_password", "operator_token", "initial_invite_code"}
    values = [*first.values(), *second.values()]
    assert len(set(values)) == 6 and all(len(value) >= 43 for value in values)


def test_env_for_ollama():
    values = env_values(si.render_server_env(lan(server_name="Example Lab"), SECRETS))
    assert values == {
        "SERVER_NAME": "Example Lab", "SERVER_BIND_HOST": "0.0.0.0", "SERVER_PORT": "8000",
        "PUBLIC_SERVER_URL": "http://192.168.1.20:8000", "ENV": "development", "AUTH_DISABLED": "false",
        "CORS_ALLOWED_ORIGINS": "", "RATE_LIMIT_ENABLED": "true", "POSTGRES_PASSWORD": "pg-secret",
        "DATABASE_URL": "postgresql://postgres:pg-secret@postgres:5432/baskr", "DATABASE_SSL": "disable",
        "REDIS_URL": "redis://redis:6379", "EMBEDDING_PROVIDER": "ollama", "EMBEDDING_MODEL": "nomic-embed-text",
        "EMBEDDING_DIMS": "768", "OLLAMA_URL": "http://ollama:11434", "ANTHROPIC_API_KEY": KEY,
        "CONTACT_EMAIL": "", "OPERATOR_NAME": "", "OPERATOR_CONTACT": "",
    }


def test_env_for_openai():
    values = env_values(si.render_server_env(make(embedding_provider="openai", openai_api_key="test-openai"), SECRETS))
    assert (values["EMBEDDING_MODEL"], values["EMBEDDING_DIMS"]) == ("text-embedding-3-small", "1536")
    assert values["OPENAI_API_KEY"] == "test-openai"
    assert "OLLAMA_URL" not in values


def test_unused_openai_key_is_not_written():
    assert "test-openai" not in si.render_server_env(make(openai_api_key="test-openai"), SECRETS)


@pytest.mark.parametrize("cfg, env", [
    (make(), "development"), (lan(), "development"), (public(), "production"), (tls(), "production"),
    # A proxy on another computer: the port is on the LAN, but the service is public.
    (lan(bind_host="192.168.1.20", public_server_url="https://baskr.example.org"), "production"),
])
def test_https_servers_run_in_production(cfg, env):
    assert env_values(si.render_server_env(cfg, SECRETS))["ENV"] == env


def test_env_behind_caddy_keeps_the_server_port_private():
    cfg = tls(bind_host="0.0.0.0", cors_allowed_origins=["https://a.example", "https://b.example"])
    values = env_values(si.render_server_env(cfg, SECRETS))
    assert values["SERVER_BIND_HOST"] == "127.0.0.1"
    assert values["ENV"] == "production"
    assert values["FORWARDED_ALLOW_IPS"] == si.CADDY_PROXY_IP == "172.31.240.10"
    assert values["CORS_ALLOWED_ORIGINS"] == "https://a.example,https://b.example"
    # Without Caddy, nothing may speak for another client address.
    assert "FORWARDED_ALLOW_IPS" not in si.render_server_env(public(), SECRETS)


def test_auth_is_disabled_only_for_open_local_servers():
    assert env_values(si.render_server_env(make(auth_mode="local_open"), SECRETS))["AUTH_DISABLED"] == "true"
    for cfg in (make(), lan(), public(), tls()):
        assert env_values(si.render_server_env(cfg, SECRETS))["AUTH_DISABLED"] == "false"
    with pytest.raises(si.ConfigError):
        si.render_server_env(lan(auth_mode="local_open"), SECRETS)


def test_ipv6_listen_address_is_bracketed_for_compose():
    assert env_values(si.render_server_env(lan(bind_host="::"), SECRETS))["SERVER_BIND_HOST"] == "[::]"


def test_postgres_password_is_url_encoded():
    password = "p@ss:/w#rd?$x'%&"
    values = env_values(si.render_server_env(make(), {**SECRETS, "postgres_password": password}))
    assert values["POSTGRES_PASSWORD"] == password
    url = urlsplit(values["DATABASE_URL"])
    assert unquote(url.password) == password
    assert (url.username, url.hostname, url.port, url.path) == ("postgres", "postgres", 5432, "/baskr")


def test_awkward_text_round_trips_without_injection():
    name = "O'Brien \"Lab\" $HOME ${X} # notes = `id`"
    text = si.render_server_env(make(server_name=name, operator_name="'; AUTH_DISABLED=true #"), SECRETS)
    values = env_values(text)
    assert values["SERVER_NAME"] == name
    assert values["OPERATOR_NAME"] == "'; AUTH_DISABLED=true #"
    assert values["AUTH_DISABLED"] == "false"
    assert len(re.findall(r"^AUTH_DISABLED=", text, re.M)) == 1
    assert si.read_env_value(text, "SERVER_NAME") == name


@pytest.mark.parametrize("password", ["a\nAUTH_DISABLED=true", "a\\", "a\x00", ""])
def test_unquotable_secrets_are_refused(password):
    with pytest.raises(ValueError):
        si.render_server_env(make(), {**SECRETS, "postgres_password": password})


def test_write_server_env_is_atomic(tmp_path, monkeypatch):
    path = tmp_path / "nested" / ".env.server"
    si.write_server_env(path, "A=1\n")
    si.write_server_env(path, "A=2\n")
    assert path.read_bytes() == b"A=2\n"
    assert [p.name for p in path.parent.iterdir()] == [".env.server"]
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600

    def broken(*_):
        raise OSError("disk full")

    monkeypatch.setattr(si.os, "replace", broken)
    with pytest.raises(OSError):
        si.write_server_env(path, "A=3\n")
    assert path.read_bytes() == b"A=2\n"
    assert [p.name for p in path.parent.iterdir()] == [".env.server"]


def test_caddyfile():
    text = si.render_caddyfile("https://Baskr.example.org/")
    assert re.search(r"^baskr\.example\.org \{$", text, re.M)
    assert "<" not in text.replace("<-", "")
    assert "reverse_proxy server:8000" in text
    for header in ('X-Frame-Options "DENY"', 'X-Content-Type-Options "nosniff"', 'Referrer-Policy "no-referrer"',
                   "Content-Security-Policy \"frame-ancestors 'none'\""):
        assert header in text
    # The filter sits on the default logger, which also receives proxy errors.
    global_options = text[:text.index("baskr.example.org {")]
    assert 'request>uri regexp [?].*$ ""' in global_options
    assert "request>headers>Referer delete" in global_options


@pytest.mark.parametrize("url", ["https://a.example.org {\nrespond ok", "https://a.example.org{x}", "https://localhost",
                                 "https://203.0.113.7", "http://a.example.org", ""])
def test_caddyfile_refuses_anything_but_a_domain(url):
    with pytest.raises(si.ConfigError):
        si.render_caddyfile(url)


def test_connect_uri():
    assert si.build_connect_uri("https://baskr.example/") == "baskr://connect?server=https%3A%2F%2Fbaskr.example"
    uri = si.build_connect_uri("https://baskr.example:8443/lab", "a+b/c&d=e")
    assert uri == "baskr://connect?server=https%3A%2F%2Fbaskr.example%3A8443%2Flab&invite=a%2Bb%2Fc%26d%3De"
    assert parse_qs(urlsplit(uri).query) == {"server": ["https://baskr.example:8443/lab"], "invite": ["a+b/c&d=e"]}
    assert si.build_connect_uri("", "code") == si.build_connect_uri("   ", "code") == ""
    assert si.build_connect_uri("http://127.0.0.1:8000", "") == "baskr://connect?server=http%3A%2F%2F127.0.0.1%3A8000"


# --- commands --------------------------------------------------------------


def step_ids(cfg, **options):
    return [step["id"] for step in si.build_compose_commands(cfg, **options)]


def test_commands_for_ollama():
    steps = si.build_compose_commands(make(), repo_root="root", env_file=".env.server")
    base = ["docker", "compose", "-f", "compose.server.yml", "--env-file", ".env.server", "--profile", "ollama"]
    assert [step["argv"][len(base):] for step in steps[:2]] == [
        ["up", "-d", "--wait", "ollama"],
        ["exec", "-T", "ollama", "ollama", "pull", "nomic-embed-text"],
    ]
    assert steps[2]["argv"] == [*base[:6], "--profile", "tls", "rm", "-s", "-f", "caddy"]
    assert steps[3]["argv"] == [*base, "up", "-d", "--build", "--wait"]
    assert all(step["argv"][:len(base)] == base for step in steps if step["id"] != "caddy-remove")
    assert all(step["cwd"] == "root" for step in steps)
    assert step_ids(make())[3:] == ["services-start", "server-health", "credentials"]
    assert [step["stdin"] for step in steps[3:]] == [[], [], ["operator_token", "initial_invite_code"]]


def test_commands_for_openai_skip_ollama():
    cfg = make(embedding_provider="openai", openai_api_key=KEY)
    assert step_ids(cfg) == ["caddy-remove", "services-start", "server-health", "credentials"]
    assert all("ollama" not in step["argv"] for step in si.build_compose_commands(cfg))


def test_commands_for_caddy():
    steps = si.build_compose_commands(tls())
    assert all(" --profile tls" in " ".join(step["argv"]) for step in steps)
    ids = step_ids(tls())
    assert "caddy-remove" not in ids
    first = ids.index("services-start")
    assert ids[first:] == ["services-start", "caddy-restart", "caddy-health", "server-health", "credentials"]
    for cfg in (make(), make(auth_mode="local_open"), lan(), public()):
        steps = {step["id"]: step["argv"] for step in si.build_compose_commands(cfg)}
        # Only the removal selects Caddy's profile, and it keeps the volumes.
        remove = steps.pop("caddy-remove")
        assert remove[-6:] == ["--profile", "tls", "rm", "-s", "-f", "caddy"]
        assert not {"-v", "--volumes", "-fv", "-sfv"} & set(remove)
        assert all("tls" not in argv for argv in steps.values())
        ids = step_ids(cfg)
        assert ids.index("caddy-remove") < ids.index("services-start")


def test_open_server_creates_no_credentials():
    assert step_ids(make(auth_mode="local_open")) == [
        "ollama-start", "ollama-pull", "caddy-remove", "services-start", "server-health"]


def test_commands_and_plan_contain_no_secrets():
    cfg = tls(embedding_provider="openai", openai_api_key="test-openai-secret", anthropic_api_key="test-anthropic-secret")
    text = json.dumps(si.build_compose_commands(cfg)) + si.describe_plan(cfg)
    assert "-secret" not in text


def test_shell_variables_cannot_override_the_env_file(monkeypatch):
    for name in ("SERVER_BIND_HOST", "POSTGRES_PASSWORD", "BASKR_SERVER_ENV", "COMPOSE_PROFILES", "COMPOSE_PROJECT_NAME"):
        monkeypatch.setenv(name, "stray")
    assert "stray" not in si._docker_env().values()
    assert si._docker_env()["PATH"] == os.environ["PATH"]


@pytest.fixture
def backend(monkeypatch):
    """The real backend modules that the bootstrap script imports."""
    pytest.importorskip("pydantic_settings")
    monkeypatch.syspath_prepend(str(ROOT / "backend"))
    try:
        from app.auth import hash_token
        from app.storage import db, store
    except ImportError as exc:
        pytest.skip(f"backend dependencies are not installed: {exc}")
    yield SimpleNamespace(hash_token=hash_token, db=db, store=store)
    asyncio.set_event_loop(None)


def bootstrap(monkeypatch, name="Lab", token="op-secret", invite="inv-secret"):
    payload = {"name": name, "operator_token": token, "initial_invite_code": invite}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    exec(compile(si._BOOTSTRAP, "bootstrap", "exec"), {"__name__": "__main__"})


class FakePool:
    """One connection whose writes reach ``committed`` only if the transaction succeeds."""

    def __init__(self, active=None, fail=""):
        self.active, self.fail = active, fail
        self.pending, self.committed, self.outcome = None, [], ""

    @contextlib.asynccontextmanager
    async def acquire(self):
        yield self

    @contextlib.asynccontextmanager
    async def transaction(self):
        self.pending = []
        try:
            yield
        except BaseException:
            self.outcome = "rollback"
            raise
        else:
            self.committed, self.outcome = self.pending, "commit"
        finally:
            self.pending = None

    async def fetchval(self, sql, *args):
        assert self.pending is not None, "read outside the transaction"
        return self.active

    async def execute(self, sql, *args):
        assert self.pending is not None, "write outside the transaction"
        if self.fail and self.fail in sql:
            raise RuntimeError("write refused")
        self.pending.append((sql, args))


@pytest.fixture
def fake_pool(backend, monkeypatch):
    pool, closed = FakePool(), []

    async def get_pool():
        return pool

    async def shutdown():
        closed.append(True)

    monkeypatch.setattr(backend.db, "get_pool", get_pool)
    monkeypatch.setattr(backend.store, "shutdown", shutdown)
    yield pool
    assert closed == [True]


def test_bootstrap_commits_both_credentials_together(backend, fake_pool, monkeypatch, capsys):
    bootstrap(monkeypatch)
    assert fake_pool.outcome == "commit"
    (tenant_sql, tenant), (invite_sql, invite) = fake_pool.committed
    assert "INTO tenants" in tenant_sql and "INTO workspace_invites" in invite_sql
    assert tenant == (si.OPERATOR_TENANT_ID, "Lab", backend.hash_token("op-secret"))
    assert invite[0] == backend.hash_token("inv-secret") and invite[2].tzinfo is not None
    assert "secret" not in repr(fake_pool.committed) + capsys.readouterr().out


def test_bootstrap_rolls_back_the_token_when_the_invite_fails(fake_pool, monkeypatch):
    fake_pool.fail = "INTO workspace_invites"
    with pytest.raises(RuntimeError, match="write refused"):
        bootstrap(monkeypatch)
    assert fake_pool.outcome == "rollback" and fake_pool.committed == []


def test_bootstrap_refuses_a_deactivated_operator(fake_pool, monkeypatch):
    fake_pool.active = False
    with pytest.raises(SystemExit, match="deactivated"):
        bootstrap(monkeypatch)
    assert fake_pool.outcome == "rollback" and fake_pool.committed == []


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="needs a throwaway database in TEST_DATABASE_URL")
def test_bootstrap_against_postgres(backend, monkeypatch):
    """The real SQL, schema, and transaction. Deletes the operator and its invites."""
    import asyncpg
    from app.config import get_config
    url = os.environ["TEST_DATABASE_URL"]
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("DATABASE_SSL", "disable")
    get_config.cache_clear()

    async def prepare():
        await backend.db.init_db()
        await backend.db.close_pool()

    async def query(sql, *args):
        connection = await asyncpg.connect(url, ssl=False)
        try:
            return await connection.fetch(sql, *args)
        finally:
            await connection.close()

    def operator():
        return [dict(row) for row in asyncio.run(query("SELECT * FROM tenants WHERE id = $1", si.OPERATOR_TENANT_ID))]

    def invites():
        return asyncio.run(query("SELECT * FROM workspace_invites WHERE note = 'Server installer' ORDER BY id"))

    def clean():
        asyncio.run(query("DELETE FROM workspace_invites WHERE note = 'Server installer'"))
        asyncio.run(query("DELETE FROM tenants WHERE id = $1", si.OPERATOR_TENANT_ID))

    try:
        asyncio.run(prepare())
        clean()
        # A first run that fails leaves no operator behind.
        monkeypatch.setattr(si, "_BOOTSTRAP", (working := si._BOOTSTRAP).replace('"Server installer"', "None"))
        with pytest.raises(asyncpg.NotNullViolationError):
            bootstrap(monkeypatch)
        assert operator() == [] and len(invites()) == 0
        monkeypatch.setattr(si, "_BOOTSTRAP", working)

        bootstrap(monkeypatch)
        (first,) = operator()
        assert first["token_ref"] == backend.hash_token("op-secret")
        assert first["is_operator"] and first["active"] and first["kind"] == "lab"
        assert [(row["code_hash"], row["max_uses"], row["uses"]) for row in invites()] == [
            (backend.hash_token("inv-secret"), 1, 0)]

        # The invite code exists already, so the rotated token must not be kept.
        with pytest.raises(asyncpg.UniqueViolationError):
            bootstrap(monkeypatch, name="Changed", token="new-token")
        assert operator() == [first] and len(invites()) == 1

        bootstrap(monkeypatch, name="Renamed", token="new-token", invite="new-invite")
        (rotated,) = operator()
        assert rotated == {**first, "name": "Renamed", "token_ref": backend.hash_token("new-token")}
        assert len(invites()) == 2
    finally:
        clean()
        get_config.cache_clear()


# --- health check ----------------------------------------------------------

HEALTHY = {"service": "baskr", "status": "ok", "postgres": "up", "redis": "up", "scheduler": "running"}


def run_health_check(monkeypatch, body, script=si.HEALTH_CHECK):
    monkeypatch.setattr("urllib.request.urlopen", lambda url, timeout: io.BytesIO(json.dumps(body).encode()))
    exec(compile(script, "health", "exec"), {"__name__": "__main__"})


def test_health_check_accepts_a_ready_server(monkeypatch):
    run_health_check(monkeypatch, HEALTHY)


@pytest.mark.parametrize("changes", [
    {"status": "degraded"}, {"status": "down"}, {"postgres": "down"}, {"redis": "down"}, {"scheduler": "stopped"},
    {"scheduler": None}, {"status": "OK"},
])
def test_health_check_refuses_anything_less(monkeypatch, changes):
    # /api/health answers 200 in all of these cases.
    with pytest.raises(SystemExit, match="not ready"):
        run_health_check(monkeypatch, {**HEALTHY, **changes})


@pytest.mark.parametrize("missing", ["status", "postgres", "redis", "scheduler"])
def test_health_check_needs_every_field(monkeypatch, missing):
    with pytest.raises(SystemExit, match="not ready"):
        run_health_check(monkeypatch, {k: v for k, v in HEALTHY.items() if k != missing})


def test_installer_and_compose_run_the_same_health_check():
    yaml = pytest.importorskip("yaml")
    data = yaml.safe_load((ROOT / si.COMPOSE_FILE).read_text(encoding="utf-8"))
    assert data["services"]["server"]["healthcheck"]["test"] == ["CMD", "python", "-c", si.HEALTH_CHECK]
    assert "$" not in si.HEALTH_CHECK  # Compose would interpolate it.
    step = next(step for step in si.build_compose_commands(make()) if step["id"] == "server-health")
    assert step["argv"][-6:] == ["exec", "-T", "server", "python", "-c", si.HEALTH_CHECK]


# --- install ---------------------------------------------------------------


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A minimal project folder on a computer where every check passes."""
    root = tmp_path / "project"
    (root / "backend").mkdir(parents=True)
    (root / "backend" / "Dockerfile").touch()
    shutil.copy(ROOT / si.COMPOSE_FILE, root)
    shutil.copy(ROOT / si.CADDY_TEMPLATE, root)
    answers = {"compose": (True, "2.39.2"), "version": (True, "28.0.0"), "info": (True, "linux"),
               "inspect": (False, ""), "ps": (True, "")}
    monkeypatch.setattr(si.shutil, "which", lambda name: name)
    monkeypatch.setattr(si, "_probe", lambda *argv: next(v for k, v in answers.items() if k in argv))
    monkeypatch.setattr(si, "port_available", lambda *a: True)
    return SimpleNamespace(root=root, answers=answers, env=root / si.ENV_FILE)


class Recorder:
    def __init__(self, fail=""):
        self.calls, self.fail = [], fail

    def __call__(self, step, stdin, log):
        self.calls.append((step["id"], json.loads(stdin) if stdin else None))
        if stdin:
            log(f"echo {stdin}")
        return int(step["id"] == self.fail)


def test_install_writes_config_and_passes_secrets_on_stdin(project):
    run, seen = Recorder(), []
    result = si.run_install(tls(server_name="Lab"), repo_root=project.root, runner=run,
                            progress=lambda kind, value: seen.append((kind, value)))
    assert [step for step, _ in run.calls] == step_ids(tls())
    payloads = dict(run.calls)
    assert payloads["credentials"] == {"name": "Lab", "operator_token": result["operator_token"],
                                       "initial_invite_code": result["invite_code"]}
    assert [step for step, payload in run.calls if payload] == ["credentials"]
    assert result["connect_uri"] == si.build_connect_uri("https://baskr.example.org", result["invite_code"])
    values = env_values(project.env.read_text())
    assert result["operator_token"] not in values.values()
    assert "BASKR_SERVER_ENV" not in values
    assert "baskr.example.org {" in (project.root / si.CADDY_FILE).read_text()
    log = "\n".join(value for kind, value in seen if kind == "log")
    assert "[hidden]" in log
    assert result["operator_token"] not in log and result["invite_code"] not in log


def test_reinstall_keeps_the_database_password_and_operator_settings(project):
    si.run_install(tls(), repo_root=project.root, runner=Recorder())
    before = env_values(project.env.read_text())
    with project.env.open("a") as stream:
        stream.write("DIGEST_SMTP_HOST=mail.example.org\n")
    run = Recorder()
    si.run_install(tls(public_server_url="https://new.example.org"), repo_root=project.root, runner=run)
    after = env_values(project.env.read_text())
    assert after["POSTGRES_PASSWORD"] == before["POSTGRES_PASSWORD"]
    assert after["DIGEST_SMTP_HOST"] == "mail.example.org"
    assert after["PUBLIC_SERVER_URL"] == "https://new.example.org"
    # The bind-mounted Caddyfile changed, so Caddy has to read it again.
    assert "caddy-restart" in [step for step, _ in run.calls]


def test_retry_after_an_interrupted_domain_change_restarts_caddy(project):
    si.run_install(tls(), repo_root=project.root, runner=Recorder())
    moved = tls(public_server_url="https://new.example.org")
    with pytest.raises(si.InstallError):
        si.run_install(moved, repo_root=project.root, runner=Recorder(fail="services-start"))
    # The first attempt saved the new Caddyfile, but Caddy never read it.
    retry = Recorder()
    si.run_install(moved, repo_root=project.root, runner=retry)
    assert "caddy-restart" in [step for step, _ in retry.calls]


def test_no_credentials_while_caddy_is_down(project):
    run = Recorder(fail="caddy-health")
    with pytest.raises(si.InstallError, match="HTTPS proxy is ready"):
        si.run_install(tls(), repo_root=project.root, runner=run)
    assert run.calls[-1][0] == "caddy-health"


def test_install_stops_when_the_database_password_is_lost(project):
    project.answers["inspect"] = (True, "[]")
    run = Recorder()
    with pytest.raises(si.InstallError, match="docker volume rm baskr-server_baskr_pgdata"):
        si.run_install(make(), repo_root=project.root, runner=run)
    assert not run.calls and not project.env.exists()


def test_install_stops_on_failed_checks_before_writing(project):
    project.answers["info"] = (False, "")
    with pytest.raises(si.InstallError, match="Docker did not respond"):
        si.run_install(make(), repo_root=project.root, runner=Recorder())
    assert not project.env.exists()


def test_install_stops_at_the_first_failed_command(project):
    run, seen = Recorder(fail="services-start"), []
    with pytest.raises(si.InstallError, match="Build and start the server failed"):
        si.run_install(make(), repo_root=project.root, runner=run, progress=lambda k, v: seen.append(v))
    assert run.calls[-1][0] == "services-start"
    assert ("services-start", "failed", "Build and start the server") in seen


def test_failure_message_does_not_say_where_the_log_is(project):
    # The terminal prints the log above this message. The wizard shows it below.
    with pytest.raises(si.InstallError) as caught:
        si.run_install(make(), repo_root=project.root, runner=Recorder(fail="services-start"))
    assert "See the log," in str(caught.value) and "above" not in str(caught.value)


class FakeDocker(Recorder):
    """Follows whether Caddy runs, and answers the installer's own question about it."""

    def __init__(self, project, stuck=False):
        super().__init__()
        self.project, self.stuck, self.caddy, self.caddy_at_start = project, stuck, False, []

    def __call__(self, step, stdin, log):
        if step["id"] == "caddy-remove":
            self.caddy = self.caddy and self.stuck
        elif step["id"] == "services-start":
            self.caddy_at_start.append(self.caddy)
            self.caddy = self.caddy or "tls" in step["argv"]
        self.project.answers["ps"] = (True, "0123abcd" if self.caddy else "")
        return super().__call__(step, stdin, log)


def test_leaving_automatic_https_removes_caddy_before_the_server_starts(project):
    docker = FakeDocker(project)
    for cfg, auth, caddy in ((tls(), "false", True), (make(), "false", False),
                             (make(auth_mode="local_open"), "true", False)):
        si.run_install(cfg, repo_root=project.root, runner=docker)
        assert env_values(project.env.read_text())["AUTH_DISABLED"] == auth
        assert docker.caddy is caddy
    assert docker.caddy_at_start == [False, False, False]
    assert "FORWARDED_ALLOW_IPS" not in project.env.read_text()


@pytest.mark.parametrize("cfg", [make(auth_mode="local_open"), make(), public()])
def test_server_does_not_start_while_caddy_runs(project, cfg):
    docker = FakeDocker(project, stuck=True)
    si.run_install(tls(), repo_root=project.root, runner=docker)
    docker.calls.clear()
    with pytest.raises(si.InstallError, match="docker rm -f 0123abcd"):
        si.run_install(cfg, repo_root=project.root, runner=docker)
    assert docker.calls[-1][0] == "caddy-remove"


def test_server_does_not_start_when_docker_cannot_tell(project):
    project.answers["ps"] = (False, "")
    run = Recorder()
    with pytest.raises(si.InstallError, match="did not confirm"):
        si.run_install(make(auth_mode="local_open"), repo_root=project.root, runner=run)
    assert run.calls[-1][0] == "caddy-remove"


def test_failed_caddy_removal_stops_the_install(project):
    run = Recorder(fail="caddy-remove")
    with pytest.raises(si.InstallError, match="Remove any earlier HTTPS proxy failed"):
        si.run_install(make(), repo_root=project.root, runner=run)
    assert run.calls[-1][0] == "caddy-remove"


def test_kept_settings_cannot_select_compose_profiles(project):
    project.env.write_text("COMPOSE_PROFILES=tls\nCOMPOSE_PROJECT_NAME=other\nDIGEST_SMTP_HOST=mail.example.org\n")
    si.run_install(make(auth_mode="local_open"), repo_root=project.root, runner=Recorder())
    text = project.env.read_text()
    assert "COMPOSE_" not in text and "DIGEST_SMTP_HOST" in text


def test_unready_server_gets_no_credentials(project):
    run = Recorder(fail="server-health")
    with pytest.raises(si.InstallError, match="Check that the server is ready failed"):
        si.run_install(make(), repo_root=project.root, runner=run)
    assert run.calls[-1][0] == "server-health"


@pytest.mark.parametrize("version", [(True, "27.5.1"), (True, "20.10.24+dfsg1"), (True, "dev"), (True, ""), (False, ""),
                                     (False, "28.0.0")])
def test_open_server_needs_an_engine_that_isolates_loopback(project, version):
    project.answers["version"] = version
    run = Recorder()
    with pytest.raises(si.InstallError, match="token_and_invite, or upgrade Docker Engine to 28.0.0"):
        si.run_install(make(auth_mode="local_open"), repo_root=project.root, runner=run)
    assert not run.calls and not project.env.exists()
    # Tokens protect the server on any engine, and a demo needs no Docker.
    si.run_install(make(auth_mode="local_open"), repo_root=project.root, demo=True)
    si.run_install(make(), repo_root=project.root, runner=run)
    assert run.calls


def test_custom_folder_is_self_describing(project, tmp_path):
    target = tmp_path / "config"
    si.run_install(tls(), repo_root=project.root, output_dir=target, runner=Recorder())
    values = env_values((target / si.ENV_FILE).read_text())
    assert values["BASKR_SERVER_ENV"] == (target / si.ENV_FILE).resolve().as_posix()
    assert values["BASKR_CADDYFILE"] == (target / si.CADDY_FILE).resolve().as_posix()
    assert not project.env.exists()


def test_open_install_has_no_credentials(project):
    result = si.run_install(make(auth_mode="local_open"), repo_root=project.root, runner=Recorder())
    assert result["operator_token"] is None and result["invite_code"] is None
    assert result["connect_uri"] == "baskr://connect?server=http%3A%2F%2F127.0.0.1%3A8000"


def test_demo_writes_only_to_an_output_folder(project, tmp_path):
    def forbidden(*_):
        raise AssertionError("demo mode ran a command")

    result = si.run_install(tls(), repo_root=project.root, demo=True, runner=forbidden)
    assert result["demo"] and result["files"] == []
    assert not project.env.exists()
    si.run_install(tls(), repo_root=project.root, output_dir=tmp_path / "out", demo=True, runner=forbidden)
    assert {p.name for p in (tmp_path / "out").iterdir()} == {si.ENV_FILE, si.CADDY_FILE}
    # A demo must not replace the configuration of a real server.
    project.env.write_text("POSTGRES_PASSWORD=real\n")
    with pytest.raises(si.InstallError, match="existing installation"):
        si.run_install(make(), repo_root=project.root, output_dir=project.root, demo=True)
    assert project.env.read_text() == "POSTGRES_PASSWORD=real\n"


@pytest.mark.parametrize("url", ["http://lab.localhost:8000", "http://127.0.0.2:8000"])
def test_open_server_allows_exact_loopback_server_urls_only(url):
    assert "auth_mode" in errors(make(auth_mode="local_open", public_server_url=url))


def test_open_reinstall_rejects_existing_cors_regex(project):
    for key in ("CORS_ALLOWED_ORIGIN_REGEX", "cors_allowed_origin_regex"):
        project.env.write_text(f"POSTGRES_PASSWORD=real\n{key}=^https://.*\\.example\\.org$\n")
        original = project.env.read_text()
        with pytest.raises(si.InstallError, match="CORS_ALLOWED_ORIGIN_REGEX"):
            si.write_configuration(make(auth_mode="local_open"), SECRETS | {"postgres_password": "real"},
                                   project.root, project.root)
        assert project.env.read_text() == original


def test_reinstall_rejects_conflicting_mixed_case_postgres_passwords(project):
    content = "POSTGRES_PASSWORD=original\npostgres_password=other\n"
    project.env.write_text(content)
    with pytest.raises(si.InstallError, match="conflicting values for POSTGRES_PASSWORD"):
        si.write_configuration(make(), SECRETS | {"postgres_password": "original"},
                               project.root, project.root)
    assert project.env.read_text() == content
    run = Recorder()
    with pytest.raises(si.InstallError, match="conflicting values for POSTGRES_PASSWORD"):
        si.run_install(make(), repo_root=project.root, output_dir=project.root, runner=run)
    assert not run.calls
    assert project.env.read_text() == content
    # Matching or single lowercase values still work cleanly.
    project.env.write_text("POSTGRES_PASSWORD=original\npostgres_password=original\n")
    assert si.read_unique_env_value_ci(project.env.read_text(), "POSTGRES_PASSWORD") == "original"
    project.env.write_text("postgres_password=original\n")
    assert si.read_unique_env_value_ci(project.env.read_text(), "POSTGRES_PASSWORD") == "original"


def test_operator_lines_drop_lowercase_compose_and_managed_keys():
    kept = si._operator_lines("compose_profiles=tls\nCOMPOSE_FILE=evil.yml\nserver_name=Old\nCUSTOM_FLAG=keep\n")
    assert kept == ["CUSTOM_FLAG=keep"]


def test_demo_credentials_do_not_look_real():
    for value in si.DEMO_SECRETS.values():
        assert value.startswith("demo-") and not value.startswith("sk-")


def test_run_step_streams_clean_output(tmp_path):
    code = "import sys; d=sys.stdin.read(); print('\\x1b[32mgot', len(d), '\\x1b[0m'); print('same'); print('same'); sys.exit(3)"
    lines = []
    step = {"argv": [sys.executable, "-c", code], "cwd": str(tmp_path)}
    assert si.run_step(step, "12345", lines.append) == 3
    assert lines == ["got 5", "same"]
    assert si.run_step({"argv": ["baskr-no-such-program"], "cwd": str(tmp_path)}, None, lines.append) == 127


# --- preflight -------------------------------------------------------------


def test_preflight_shape_and_success(project):
    checks = si.check_preflight(8000, project.root)
    assert [check["id"] for check in checks] == [
        "docker_cli", "docker_compose", "docker_daemon", "docker_engine", "port", "files", "existing_env"]
    for check in checks:
        extra = {"docker_version", "engine_supports_loopback_isolation"} if check["id"] == "docker_engine" else set()
        assert set(check) == {"id", "label", "ok", "severity", "detail", "remedy"} | extra
    assert all(check["ok"] for check in checks) and not si.blocking(checks)


def test_preflight_failures(project, monkeypatch):
    def failed(**changes):
        project.answers.update(changes)
        return {check["id"] for check in si.blocking(si.check_preflight(8000, project.root))}

    assert failed(compose=(True, "1.29.2")) == {"docker_compose"}
    assert failed(compose=(True, "v2.20.0"), info=(True, "windows")) == {"docker_daemon"}
    assert failed(info=(True, "linux")) == set()
    (project.root / si.CADDY_TEMPLATE).unlink()
    assert failed() == {"files"}
    monkeypatch.setattr(si.shutil, "which", lambda name: None)
    assert failed() == {"docker_cli", "docker_compose", "docker_daemon", "files"}


@pytest.mark.parametrize("answer, version, supported", [
    ((True, "28.0.0"), "28.0.0", True), ((True, "29.1.3"), "29.1.3", True), ((True, "v28.3.2-ce"), "v28.3.2-ce", True),
    ((True, "100.0.1"), "100.0.1", True), ((True, "27.5.1"), "27.5.1", False), ((True, "2.80.0"), "2.80.0", False),
    ((True, "library-import"), "library-import", False), ((True, "28"), "28", False), ((False, "28.0.0"), "", False),
])
def test_preflight_reports_the_engine_version(project, answer, version, supported):
    project.answers["version"] = answer
    checks = si.check_preflight(8000, project.root)
    engine = next(check for check in checks if check["id"] == "docker_engine")
    assert (engine["docker_version"], engine["engine_supports_loopback_isolation"]) == (version, supported)
    # An older engine is fine with tokens, so it only gets a note.
    assert engine["severity"] == ("ok" if supported else "warning") and not si.blocking(checks)


def test_busy_port_blocks_only_a_first_install(project, monkeypatch):
    monkeypatch.setattr(si, "port_available", lambda *a: False)
    assert [check["id"] for check in si.blocking(si.check_preflight(8000, project.root))] == ["port"]
    project.env.write_text("A=1\n")
    checks = si.check_preflight(8000, project.root)
    assert not si.blocking(checks)
    assert {check["id"] for check in checks if check["severity"] == "warning"} == {"port", "existing_env"}


def test_port_probe_sees_a_listener():
    import socket
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        assert not si.port_available(busy.getsockname()[1])


def test_this_checkout_has_the_installer_files():
    checks = {check["id"]: check for check in si.check_preflight(8000, ROOT)}
    assert checks["files"]["ok"], checks["files"]["detail"]


# --- compose file ----------------------------------------------------------


def test_compose_file():
    yaml = pytest.importorskip("yaml")
    data = yaml.safe_load((ROOT / si.COMPOSE_FILE).read_text(encoding="utf-8"))
    services = data["services"]
    assert data["name"] == "baskr-server"
    assert set(services) == {"postgres", "redis", "ollama", "server", "caddy"}
    # Only the server and Caddy publish ports, and the server defaults to loopback.
    assert {name for name, service in services.items() if "ports" in service} == {"server", "caddy"}
    assert services["server"]["ports"] == ["${SERVER_BIND_HOST:-127.0.0.1}:${SERVER_PORT:-8000}:8000"]
    assert services["ollama"]["profiles"] == ["ollama"] and services["caddy"]["profiles"] == ["tls"]
    assert all(service["restart"] == "unless-stopped" for service in services.values())
    # Caddy can reach the server, but not the data stores.
    assert {name: service["networks"] for name, service in services.items()} == {
        "postgres": ["baskr-net"], "redis": ["baskr-net"], "ollama": ["baskr-net"],
        "server": ["baskr-net", "baskr-proxy"], "caddy": {"baskr-proxy": {"ipv4_address": si.CADDY_PROXY_IP}}}
    (pool,) = data["networks"]["baskr-proxy"]["ipam"]["config"]
    assert pool["subnet"] == "172.31.240.0/28"
    assert ipaddress.ip_address(si.CADDY_PROXY_IP) in ipaddress.ip_network(pool["subnet"]).hosts()
    assert set(data["volumes"]) == {"baskr_pgdata", "baskr_redisdata", "baskr_models", "caddy_data", "caddy_config"}
    assert set(data["networks"]) == {"baskr-net", "baskr-proxy"}
    assert {network["driver"] for network in data["networks"].values()} == {"bridge"}
    assert data["name"] == si.COMPOSE_PROJECT
    assert si.PGDATA_VOLUME == f"{data['name']}_baskr_pgdata"


# --- wizard ----------------------------------------------------------------


@pytest.fixture
def server(request):
    options = getattr(request, "param", {"demo": True})
    with wizard.WizardServer(0, **options) as instance:
        thread = threading.Thread(target=instance.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        instance.thread = thread
        yield instance
        instance.shutdown()
        thread.join(5)


def call(server, method, path, body=None, host=None, token=True, launch=True):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    headers = {"Host": host or f"127.0.0.1:{server.server_port}"}
    if token is True:
        headers["X-Wizard-Token"] = server.token
    elif token:
        headers["X-Wizard-Token"] = token
    if launch:
        headers["X-Wizard-Launch"] = server.launch_secret if launch is True else launch
    payload = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
    if method == "POST" and payload is None:
        payload = b"{}"
    try:
        connection.request(method, path, payload, headers)
        response = connection.getresponse()
        data = response.read()
        if response.headers["Content-Type"].startswith("application/json"):
            data = json.loads(data)
        return response.status, data, response.headers
    finally:
        connection.close()


FORM = {
    "server_name": "Example Lab", "deploy_mode": "public_https", "port": "8000", "bind_host": "",
    "public_server_url": "https://baskr.example.org", "cors_allowed_origins": "https://app.example.org",
    "enable_caddy_tls": True, "embedding_provider": "ollama", "anthropic_api_key": "demo-anthropic-key",
    "openai_api_key": "", "contact_email": "ops@example.org", "auth_mode": "token_and_invite",
    "operator_name": "", "operator_contact": "",
}


def test_page_has_token_style_and_security_headers(server):
    assert server.server_address[0] == "127.0.0.1"
    status, body, headers = call(server, "GET", "/", token=False, launch=False)
    page = body.decode()
    assert status == 200
    assert f'name="wizard-token" content="{server.token}"' in page
    for color in ("#faf9f6", "#203b55", "#f1f2f0", "#252723", "#5f6559", "#8b9083"):
        assert color in page
    assert "Georgia" in page and "Source Sans 3" in page and "Demo preview" in page
    assert not re.search(r"%[A-Z]+%", page)
    # The policy allows only this page's own script and style.
    nonce = re.search(r"script-src 'nonce-([^']+)'", headers["Content-Security-Policy"])[1]
    assert page.count(f'nonce="{nonce}"') == 2
    assert "unsafe" not in headers["Content-Security-Policy"]
    assert not re.search(r"\son\w+=|\sstyle=", re.sub(r"<script.*?</script>", "", page, flags=re.S))
    assert nonce not in call(server, "GET", "/")[1].decode()


@pytest.mark.parametrize("method, path", [
    ("GET", "/"), ("GET", "/api/wizard/preflight"), ("GET", "/api/wizard/status"), ("GET", "/missing"),
    ("POST", "/api/wizard/validate"),
])
def test_every_response_has_security_headers(server, method, path):
    headers = call(server, method, path)[2]
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]


def test_launch_secret_is_never_served(server):
    assert len(server.launch_secret) >= 43 and server.launch_secret != server.token
    assert server.launch_url == f"http://127.0.0.1:{server.server_port}/#launch={server.launch_secret}"
    for path in ("/", "/missing", "/api/wizard/preflight", "/api/wizard/status"):
        for launch in (False, True):
            _, body, headers = call(server, "GET", path, launch=launch)
            assert server.launch_secret not in str(body) + str(headers)


@pytest.mark.parametrize("method, path", [
    ("GET", "preflight"), ("GET", "status"), ("GET", "missing"),
    ("POST", "validate"), ("POST", "install"), ("POST", "shutdown"), ("POST", "missing"),
])
@pytest.mark.parametrize("launch", [False, "wrong", "\u00e9"])
def test_every_api_request_needs_the_launch_secret(server, method, path, launch):
    # The page token is public to anyone who can open the port, so it is not enough.
    for value in (launch, server.token):
        status, data, _ = call(server, method, f"/api/wizard/{path}", FORM if method == "POST" else None, launch=value)
        assert status == 403 and "launch code" in data["error"]
    assert server.job.state == "idle" and server.thread.is_alive()


def test_page_takes_the_launch_code_out_of_the_address(server):
    page = call(server, "GET", "/", launch=False)[1].decode()
    assert 'history.replaceState(null, "", location.pathname + location.search)' in page
    assert '"X-Wizard-Launch": launch' in page
    assert 'id="unlock"' in page and "Enter the launch code" in page
    assert "localStorage" not in page and "sessionStorage" not in page


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
def test_page_script_parses(server):
    page = call(server, "GET", "/")[1].decode()
    script = re.search(r"<script nonce=[^>]+>(.*)</script>", page, re.S)[1]
    done = subprocess.run(["node", "--check", "-"], input=script, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("path", ["validate", "install", "shutdown"])
@pytest.mark.parametrize("token", [False, "wrong", "\u00e9"])
def test_posts_need_the_page_token(server, path, token):
    status, data, _ = call(server, "POST", f"/api/wizard/{path}", FORM, token=token)
    assert status == 403 and data["ok"] is False
    assert server.job.state == "idle" and server.thread.is_alive()


@pytest.mark.parametrize("host", ["evil.example", "evil.example:80", "127.0.0.1.evil.example", "localhost.evil.example",
                                  "192.168.1.20", "127.0.0.1@evil.example", "0.0.0.0"])
def test_other_hosts_are_refused(server, host):
    status, body, _ = call(server, "GET", "/", host=host)
    assert status == 403 and server.token not in str(body)
    assert call(server, "POST", "/api/wizard/validate", FORM, host=host)[0] == 403


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "LOCALHOST:9000", "[::1]", "[::1]:9000"])
def test_loopback_hosts_are_accepted(server, host):
    assert call(server, "GET", "/api/wizard/status", host=host)[0] == 200


def test_full_demo_flow(server):
    status, data, _ = call(server, "GET", "/api/wizard/preflight?port=9000", token=False)
    assert status == 200 and data["ok"] and data["demo"]
    assert "Port 9000" in [check["label"] for check in data["checks"]]

    for step in (2, 3, 4):
        status, data, _ = call(server, "POST", "/api/wizard/validate", {**FORM, "step": step})
        assert status == 200, data
    assert data["summary"] and "demo-anthropic-key" not in json.dumps(data)

    assert call(server, "POST", "/api/wizard/install", FORM)[0] == 202
    started = time.monotonic()
    while (state := call(server, "GET", "/api/wizard/status")[1])["state"] == "running":
        assert time.monotonic() - started < 5
        time.sleep(0.02)
    assert state["state"] == "succeeded", state
    assert {step["status"] for step in state["steps"]} == {"done"}
    result = state["result"]
    assert result["server_name"] == "Example Lab"
    assert result["operator_token"] == "demo-operator-token"
    assert result["connect_uri"] == si.build_connect_uri("https://baskr.example.org", "demo-invite-code")
    assert "demo-anthropic-key" not in json.dumps(state)
    assert not (ROOT / si.ENV_FILE).exists() and not (ROOT / si.CADDY_FILE).exists()
    # The same page cannot install twice.
    assert call(server, "POST", "/api/wizard/install", FORM)[0] == 409


def test_invalid_config_returns_field_errors(server):
    bad = {**FORM, "public_server_url": "http://baskr.example.org", "anthropic_api_key": "", "auth_mode": "local_open",
           "cors_allowed_origins": ""}
    for path in ("validate", "install"):
        status, data, _ = call(server, "POST", f"/api/wizard/{path}", bad)
        assert status == 400
        assert {"public_server_url", "anthropic_api_key", "auth_mode"} <= set(data["errors"])
    assert server.job.state == "idle"
    # Each page of the form reports only its own fields.
    for step, name in ((2, "public_server_url"), (3, "anthropic_api_key"), (4, "auth_mode")):
        assert set(call(server, "POST", "/api/wizard/validate", {**bad, "step": step})[1]["errors"]) == {name}


@pytest.mark.parametrize("body", [b"not json", b"[]", b"[" * 5000, b'"text"'])
def test_malformed_bodies_are_refused(server, body):
    assert call(server, "POST", "/api/wizard/validate", body)[0] == 400


def test_oversized_and_unknown_requests(server):
    assert call(server, "POST", "/api/wizard/nothing")[0] == 404
    assert call(server, "GET", "/assets/../server_installer.py")[0] == 404
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    connection.request("POST", "/api/wizard/validate", headers={"Content-Length": "9999999"})
    assert connection.getresponse().status == 413
    connection.close()


@pytest.mark.parametrize("server", [{"demo": False, "output_dir": "no-such-folder"}], indirect=True)
def test_busy_port_is_reported_on_the_network_step(server, monkeypatch):
    monkeypatch.setattr(si, "port_available", lambda *a: False)
    assert set(call(server, "POST", "/api/wizard/validate", {**FORM, "step": 2})[1]["errors"]) == {"port"}
    # An out-of-range port next to another raw-character error must not crash.
    status, data, _ = call(server, "POST", "/api/wizard/validate", {**FORM, "port": 99999, "server_name": "a\nb"})
    assert status == 400 and "server_name" in data["errors"]


def install_and_wait(server):
    assert call(server, "POST", "/api/wizard/install", FORM)[0] == 202
    started = time.monotonic()
    while server.job.state == "running":
        assert time.monotonic() - started < 5
        time.sleep(0.01)


@pytest.mark.parametrize("server", [{"demo": True, "result_ttl_seconds": 0.5}], indirect=True)
def test_credentials_expire_and_the_wizard_closes(server):
    install_and_wait(server)
    state = call(server, "GET", "/api/wizard/status")[1]
    assert state["result"]["operator_token"] == "demo-operator-token" and 0 < state["expires_in"] <= 0.5
    server.thread.join(5)
    assert not server.thread.is_alive() and server.job.expired
    assert server.job.snapshot() == {"state": "closed", "steps": [], "log": [], "error": None, "result": None,
                                     "expires_in": None}
    assert "demo-" not in repr(vars(server.job))


def test_credentials_last_ten_minutes_by_default(server):
    install_and_wait(server)
    assert 590 < call(server, "GET", "/api/wizard/status")[1]["expires_in"] <= 600


def test_shutdown_clears_the_credentials(server):
    install_and_wait(server)
    assert server.job.snapshot()["result"]["invite_code"] == "demo-invite-code"
    assert call(server, "POST", "/api/wizard/shutdown")[0] == 200
    assert server.job.snapshot()["result"] is None and not server.job.expired
    server.thread.join(5)
    assert not server.thread.is_alive()


def test_a_stopped_wizard_keeps_no_late_result(monkeypatch):
    release, finished = threading.Event(), threading.Event()

    def slow(cfg, **_):
        release.wait(5)
        finished.set()
        return {"operator_token": "late"}

    monkeypatch.setattr(si, "run_install", slow)
    job = wizard.Job()
    assert job.start(make())
    assert job.close() is False and job.close(force=True) is True
    release.set()
    finished.wait(5)
    time.sleep(0.05)
    assert job.snapshot()["result"] is None and job.start(make()) is False


@pytest.mark.parametrize("server", [{"demo": False, "output_dir": "no-such-folder"}], indirect=True)
def test_open_server_on_an_old_engine_is_reported_on_the_security_step(server, project):
    form = {**FORM, "deploy_mode": "local", "public_server_url": "", "cors_allowed_origins": "", "enable_caddy_tls": False,
            "auth_mode": "local_open"}
    assert call(server, "POST", "/api/wizard/validate", {**form, "step": 4})[0] == 200
    project.answers["version"] = (True, "27.5.1")
    status, data, _ = call(server, "POST", "/api/wizard/validate", {**form, "step": 4})
    assert status == 400 and "Docker Engine 27.5.1" in data["errors"]["auth_mode"]
    assert call(server, "POST", "/api/wizard/validate", {**form, "step": 2})[0] == 200


def test_failed_install_can_be_retried(server, monkeypatch):
    outcome = [si.InstallError("Docker stopped."), RuntimeError("private detail")]

    def fail(cfg, progress, **_):
        progress("step", ("check", "failed", "Check this computer"))
        raise outcome.pop(0)

    monkeypatch.setattr(si, "run_install", fail)
    for expected in ("Docker stopped.", "Unexpected error (RuntimeError)"):
        assert call(server, "POST", "/api/wizard/install", FORM)[0] == 202
        while (state := call(server, "GET", "/api/wizard/status")[1])["state"] == "running":
            time.sleep(0.01)
        assert state["state"] == "failed" and expected in state["error"]
        assert "private detail" not in json.dumps(state)


def test_shutdown_waits_for_a_running_install(server, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(si, "run_install", lambda cfg, **_: release.wait(5) and {})
    assert call(server, "POST", "/api/wizard/install", FORM)[0] == 202
    assert call(server, "POST", "/api/wizard/install", FORM)[0] == 409
    assert call(server, "POST", "/api/wizard/shutdown")[0] == 409
    release.set()
    while server.job.state == "running":
        time.sleep(0.01)
    assert call(server, "POST", "/api/wizard/shutdown")[0] == 200
    server.thread.join(5)
    assert not server.thread.is_alive()


# --- command line and launchers --------------------------------------------


def run_cli(*args, launcher=None, **env):
    clean = {key: value for key, value in os.environ.items() if key not in si._ENV_FALLBACK.values()}
    return subprocess.run([*(launcher or [sys.executable, str(HERE / "server_installer.py")]), *args],
                          capture_output=True, text=True, timeout=30, env={**clean, **env}, stdin=subprocess.DEVNULL)


def test_dry_run_prints_the_plan_and_writes_nothing(tmp_path):
    done = run_cli("--non-interactive", "--dry-run", "--server-name", "Lab", ANTHROPIC_API_KEY="placeholder-in-env")
    assert done.returncode == 0, done.stderr
    assert "docker compose -f compose.server.yml --env-file .env.server --profile ollama up -d --build --wait" in done.stdout
    assert "Docker was not started" in done.stdout
    assert "placeholder-in-env" not in done.stdout + done.stderr
    assert not (ROOT / si.ENV_FILE).exists()


def test_dry_run_output_dir_without_caddy(tmp_path):
    done = run_cli("--non-interactive", "--dry-run", "--output-dir", str(tmp_path / "out"), ANTHROPIC_API_KEY=KEY)
    assert done.returncode == 0, done.stderr
    assert [p.name for p in (tmp_path / "out").iterdir()] == [si.ENV_FILE]
    assert saved_paths(done.stdout) == [str((tmp_path / "out" / si.ENV_FILE).resolve())]


def saved_paths(output):
    block = re.search(r"^Saved\n((?:  .+\n)+)", output, re.M)[1]
    return [line.strip() for line in block.splitlines()]


def test_dry_run_output_dir(tmp_path):
    args = ("--non-interactive", "--dry-run", "--deploy-mode", "public_https", "--enable-caddy-tls",
            "--public-server-url", "https://baskr.example.org", "--output-dir", str(tmp_path))
    done = run_cli(*args, ANTHROPIC_API_KEY=KEY)
    assert done.returncode == 0, done.stderr
    env = (tmp_path / si.ENV_FILE).read_text()
    assert si.read_env_value(env, "ANTHROPIC_API_KEY") == KEY
    assert (tmp_path / si.CADDY_FILE).is_file()
    assert saved_paths(done.stdout) == [str((tmp_path / name).resolve()) for name in (si.CADDY_FILE, si.ENV_FILE)]
    again = run_cli(*args, ANTHROPIC_API_KEY=KEY)
    assert again.returncode == 1 and "existing installation" in again.stderr
    assert (tmp_path / si.ENV_FILE).read_text() == env


@pytest.mark.parametrize("args, message", [
    (["--non-interactive", "--dry-run"], "anthropic_api_key: Enter an Anthropic API key."),
    (["--non-interactive", "--demo-mode", "--deploy-mode", "lan", "--public-server-url", "http://192.168.1.20:8000",
      "--auth-mode", "local_open"], "auth_mode: Running without tokens"),
    (["--wizard", "--dry-run"], "--dry-run works with"),
    (["--no-browser"], "no terminal found"),
])
def test_cli_refusals(args, message):
    done = run_cli(*args)
    assert done.returncode == 2 and message in done.stderr


def test_non_interactive_demo():
    done = run_cli("--non-interactive", "--demo-mode")
    assert done.returncode == 0, done.stderr
    assert "demo-operator-token" in done.stdout and "Nothing was installed" in done.stdout
    assert not (ROOT / si.ENV_FILE).exists()


def test_prompts_repeat_until_valid(capsys):
    answers = iter(["", "2", "80", "9000", "", "http://127.0.0.1:9000", "http://192.168.1.20:9000", "*", "", "1", "",
                    "", ""])
    keys = iter(["", KEY])
    data = si.prompt_config({}, ask=lambda _: next(answers), ask_secret=lambda _: next(keys))
    cfg = si.validate_config(si.config_from_mapping(data))
    assert (cfg.deploy_mode, cfg.port, cfg.bind_host) == ("lan", 9000, "0.0.0.0")
    assert cfg.auth_mode == "token_and_invite" and cfg.anthropic_api_key == KEY
    printed = capsys.readouterr().out
    assert "between 1024 and 65535" in printed and "Wildcards" in printed and KEY not in printed


def test_open_server_prompt_repeats_until_it_is_allowed(capsys):
    answers = iter(["", "1", "", "", "https://app.example.org", "1", "", "2", "1", "", ""])
    data = si.prompt_config({}, ask=lambda _: next(answers), ask_secret=lambda _: KEY)
    assert data["auth_mode"] == "token_and_invite"
    assert "web clients on this computer only" in capsys.readouterr().out


def test_wizard_opens_the_browser_with_the_launch_code(monkeypatch, capsys):
    opened = []
    monkeypatch.setattr(wizard.webbrowser, "open", opened.append)
    monkeypatch.setattr(wizard.WizardServer, "serve_forever", lambda self, **_: None)
    assert wizard.serve(demo=True) == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+/#launch=[\w-]{43,}", opened[0]) and first.endswith(opened[0])


def test_wizard_process_prints_its_address_and_closes():
    process = subprocess.Popen(
        [sys.executable, str(HERE / "server_installer.py"), "--wizard", "--demo-mode", "--port", "0", "--no-browser"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True)
    try:
        port, secret = re.search(r"http://127\.0\.0\.1:(\d+)/#launch=([\w-]+)$", process.stdout.readline().strip()).groups()
        target = SimpleNamespace(server_port=int(port), token="", launch_secret=secret)
        page = call(target, "GET", "/")[1].decode()
        target.token = re.search(r'name="wizard-token" content="([^"]+)"', page)[1]
        assert call(target, "POST", "/api/wizard/shutdown")[0] == 200
        assert process.wait(10) == 0
    finally:
        process.kill()
        process.stdout.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell only")
def test_powershell_launcher_parses_and_forwards_arguments(tmp_path):
    script = HERE / "install-server.ps1"
    check = ("$e = $null; [Management.Automation.Language.Parser]::ParseFile($env:BASKR_SCRIPT, [ref]$null, [ref]$e) | Out-Null; "
             "if ($e) { $e | ForEach-Object { $_.Message }; exit 1 }; $PSVersionTable.PSVersion.Major")
    done = subprocess.run(["powershell", "-NoProfile", "-Command", check], capture_output=True, text=True, timeout=60,
                          env={**os.environ, "BASKR_SCRIPT": str(script)})
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.strip() == "5"
    script.read_bytes().decode("ascii")  # PowerShell 5.1 misreads UTF-8 without a BOM.

    done = run_cli("--non-interactive", "--dry-run", "--server-name", "Two Words", ANTHROPIC_API_KEY=KEY,
                   launcher=["cmd", "/c", str(HERE / "install-server.cmd")])
    assert done.returncode == 0, done.stdout + done.stderr
    assert "server_name: Two Words" in done.stdout
    assert run_cli("--non-interactive", "--dry-run", launcher=["cmd", "/c", str(HERE / "install-server.cmd")]).returncode == 2


def _bash() -> str | None:
    found = shutil.which("bash")
    if os.name == "nt":
        # System32\bash.exe starts WSL, which may not be set up.
        git = Path(os.environ.get("ProgramFiles", "")) / "Git" / "bin" / "bash.exe"
        return str(git) if git.is_file() else None
    return found


@pytest.mark.skipif(_bash() is None, reason="bash is not installed")
def test_bash_launcher():
    script = HERE / "install-server.sh"
    source = script.read_bytes()
    parsed = subprocess.run([_bash(), "-n"], input=source.replace(b"\r\n", b"\n"), capture_output=True, timeout=60)
    assert parsed.returncode == 0, parsed.stderr
    if b"\r" in source:
        assert os.name == "nt", "the launcher must have LF line endings"
        return  # Git converted this checkout. Windows uses install-server.cmd.
    done = run_cli("--non-interactive", "--dry-run", "--server-name", "Two Words", ANTHROPIC_API_KEY=KEY,
                   launcher=[_bash(), script.as_posix()])
    assert done.returncode == 0, done.stdout + done.stderr
    assert "server_name: Two Words" in done.stdout


def test_files_pass_the_public_snapshot_scan():
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        from make_public_snapshot import CONTENT_CHECKS
    except ImportError:
        pytest.skip("the snapshot script is not part of this copy")
    finally:
        sys.path.pop(0)
    paths = [ROOT / si.COMPOSE_FILE, ROOT / si.CADDY_TEMPLATE, *HERE.glob("*.*"), Path(__file__)]
    for path in paths:
        text = path.read_text(encoding="utf-8")
        for name, pattern in CONTENT_CHECKS:
            assert not pattern.search(text), f"{name} in {path.name}"
