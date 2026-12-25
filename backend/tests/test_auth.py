"""
API auth → tenant resolution tests (central processing model, Step 2).

The rest of the suite runs with AUTH_DISABLED=true (see conftest); this module
flips auth ON to exercise the fail-closed behavior, the static-token bridge, and
per-tenant token resolution / isolation. Runs against the in-memory fakes (no
Postgres/redis-stack needed).
"""

import httpx
import pytest
import pytest_asyncio

from app import config, main, vector_store
from app.auth import hash_token
from app.models import ContextItem, Tenant, TenantKind
from app.pipeline import backfill


@pytest_asyncio.fixture
async def auth_client(fake_redis, monkeypatch):
    """App client with auth ENABLED and a static token bound to the default tenant."""
    monkeypatch.setenv("AUTH_DISABLED", "false")
    monkeypatch.setenv("API_AUTH_TOKEN", "static-secret")
    config.get_config.cache_clear()

    async def noop_build(items):
        return None

    async def noop_backfill(item):
        return None

    monkeypatch.setattr(vector_store, "build_context_index", noop_build)
    monkeypatch.setattr(backfill, "run_safe", noop_backfill)
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c
    config.get_config.cache_clear()


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def test_missing_token_rejected(auth_client):
    r = await auth_client.get("/api/context")
    assert r.status_code == 401
    assert r.headers.get("WWW-Authenticate") == "Bearer"


async def test_invalid_token_rejected(auth_client):
    r = await auth_client.get("/api/context", headers=_auth("not-a-real-token"))
    assert r.status_code == 401


async def test_auth_session_returns_default_tenant_for_static_token(auth_client, fake_db):
    await fake_db.create_tenant(
        Tenant(id="default", name="Default", kind=TenantKind.LAB)
    )
    r = await auth_client.get(
        "/api/auth/session", headers=_auth("static-secret")
    )
    assert r.status_code == 200
    assert r.json() == {
        "tenant": {"id": "default", "name": "Default", "kind": "lab", "is_operator": True}
    }


async def test_auth_session_returns_token_tenant_without_token_hash(auth_client, fake_db):
    await fake_db.create_tenant(
        Tenant(id="lab-a", name="Lab A", kind=TenantKind.LAB, token_ref=hash_token("tokA"))
    )
    r = await auth_client.get("/api/auth/session", headers=_auth("tokA"))
    assert r.status_code == 200
    assert r.json() == {
        "tenant": {"id": "lab-a", "name": "Lab A", "kind": "lab", "is_operator": False}
    }
    assert "token" not in r.text


async def test_health_never_requires_auth(auth_client):
    # Load balancers hit /api/health without a token — it must stay open.
    r = await auth_client.get("/api/health")
    assert r.status_code == 200


async def test_dev_json_endpoints_require_auth(auth_client):
    # The dashboard's data endpoints are bearer-gated (authenticated status view).
    for path in ("/api/dev/status", "/api/dev/metrics"):
        r = await auth_client.get(path)
        assert r.status_code == 401, path


async def test_dev_metrics_accepts_valid_token(auth_client):
    # A valid token gets through to the handler (metrics read the fakes, no
    # network — unlike /api/dev/status, which runs real dependency probes).
    r = await auth_client.get("/api/dev/metrics", headers=_auth("static-secret"))
    assert r.status_code == 200


async def test_dev_page_stays_open(auth_client):
    # The /dev page is a data-less static shell loaded via browser navigation
    # (which can't carry a bearer header); it stays open even with auth enabled.
    r = await auth_client.get("/dev")
    assert r.status_code == 200


async def test_static_token_maps_to_default_tenant(auth_client, fake_db):
    await fake_db.add_context(ContextItem(text="default ctx"))  # tenant_id defaults
    r = await auth_client.get("/api/context", headers=_auth("static-secret"))
    assert r.status_code == 200
    assert [i["text"] for i in r.json()["items"]] == ["default ctx"]


async def test_tenant_token_scopes_to_its_own_data(auth_client, fake_db):
    await fake_db.create_tenant(
        Tenant(id="lab-a", name="Lab A", kind=TenantKind.LAB, token_ref=hash_token("tokA"))
    )
    await fake_db.add_context(ContextItem(text="default ctx"))
    await fake_db.add_context(ContextItem(text="lab-a ctx", tenant_id="lab-a"))

    r = await auth_client.get("/api/context", headers=_auth("tokA"))
    assert r.status_code == 200
    # Sees only its own context — the default tenant's item does not leak through.
    assert [i["text"] for i in r.json()["items"]] == ["lab-a ctx"]


async def test_add_context_stored_under_authenticated_tenant(auth_client, fake_db):
    await fake_db.create_tenant(
        Tenant(id="lab-a", name="Lab A", kind=TenantKind.LAB, token_ref=hash_token("tokA"))
    )
    assert (await auth_client.post("/api/context/text", json={"text": "hello"}, headers=_auth("tokA"))).status_code == 428
    assert (await auth_client.post("/api/workspace/disclosure", headers=_auth("tokA"))).status_code == 200
    r = await auth_client.post(
        "/api/context/text", json={"text": "hello"}, headers=_auth("tokA")
    )
    assert r.status_code == 200
    assert r.json()["tenant_id"] == "lab-a"
    # Persisted under lab-a, not the default tenant.
    assert [c.text for c in await fake_db.list_context("lab-a")] == ["hello"]
    assert await fake_db.list_context("default") == []


async def test_profile_lab_id_is_resolved_tenant(auth_client, fake_db):
    await fake_db.create_tenant(
        Tenant(id="lab-a", name="Lab A", kind=TenantKind.LAB, token_ref=hash_token("tokA"))
    )
    r = await auth_client.get("/api/profile", headers=_auth("tokA"))
    assert r.status_code == 200
    # The old hardcoded lab_id: "default" is gone — it's the authenticated tenant.
    assert r.json()["lab_id"] == "lab-a"


async def test_activity_requires_valid_token(auth_client):
    assert (await auth_client.get("/api/metrics/activity")).status_code == 401
    assert (await auth_client.get("/api/metrics/activity", headers=_auth("bad"))).status_code == 401


async def test_anonymous_session(auth_client, monkeypatch, fake_db):
    assert (await auth_client.get("/api/auth/session")).status_code == 401
    monkeypatch.setenv("AUTH_DISABLED", "true")
    config.get_config.cache_clear()
    await fake_db.create_tenant(Tenant(id="default", name="Default", kind=TenantKind.LAB))
    response = await auth_client.get("/api/auth/session")
    assert response.json() == {"tenant": {"id": "default", "name": "Default", "kind": "lab", "is_operator": True}}


async def test_production_rejects_disabled_auth(auth_client, monkeypatch, caplog):
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("AUTH_DISABLED", "true")
    config.get_config.cache_clear()
    with pytest.raises(RuntimeError, match="forbidden in production"):
        async with main.lifespan(main.app):
            pytest.fail("unsafe application started")
    assert "loopback" in caplog.text


@pytest.mark.parametrize("role", ["tenant", "operator", "local"])
async def test_operator_permissions(role, auth_client, fake_db, monkeypatch):
    from unittest.mock import AsyncMock
    from app.dev import checks
    from app import setup_status
    await fake_db.create_tenant(Tenant(id="research", name="Research", token_ref=hash_token("user"),
                                       is_operator=role == "operator"))
    if role == "local":
        monkeypatch.setenv("AUTH_DISABLED", "true")
        config.get_config.cache_clear()
    for check in ("check_source", "check_postgres", "check_redis", "check_openai", "check_anthropic"):
        monkeypatch.setattr(checks, check, AsyncMock(return_value={"status": "ok"}))
    monkeypatch.setattr(main.ingestion_loop, "run_once", AsyncMock(return_value={}))
    monkeypatch.setattr(main.monitoring, "readiness", AsyncMock(return_value={"ready": True}))
    monkeypatch.setattr(setup_status, "_test_classifier", AsyncMock())
    for method, path in [("GET", "settings"), ("PUT", "settings"), ("POST", "ingest/run"), ("GET", "metrics"),
                         ("GET", "dev/status"), ("GET", "dev/metrics"), ("GET", "health/ready"),
                         ("GET", "monitoring"), ("POST", "setup/test/classification")]:
        response = await auth_client.request(method, "/api/" + path, headers=_auth("user"), json={})
        assert response.status_code == (403 if role == "tenant" else 200), (path, response.text)
    if role == "tenant":
        checks = (await auth_client.get("/api/setup/status", headers=_auth("user"))).json()["checks"]
        assert {check["id"] for check in checks} == {"context", "counts"}


async def test_workspace_criteria_isolation(auth_client, fake_db):
    path = "/api/first-session/sources"
    for name in ("alice", "bob"):
        await fake_db.create_tenant(Tenant(id=name, name=name, token_ref=hash_token(name)))
        body = {"criteria": {"pubmed": [name]}}
        assert (await auth_client.put(path, headers=_auth(name), json=body)).json() == body
    for invalid in ({"arxiv": ["cs.AI&start=5"]}, {"pubmed": ["x"*241]}, {"jstage": ["q"]*13}):
        assert (await auth_client.put(path, headers=_auth("alice"), json={"criteria": invalid})).status_code == 422
    await auth_client.put(path, headers=_auth("alice"), json={"criteria": None})
    assert (await auth_client.get(path, headers=_auth("alice"))).json()["criteria"] is None
    assert (await auth_client.get(path, headers=_auth("bob"))).json()["criteria"] == {"pubmed": ["bob"]}
