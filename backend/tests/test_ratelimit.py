"""Deploy-hardening tests: rate limiting (1c), CORS (1b), production trim (1d).

The suite defaults to RATE_LIMIT_ENABLED=false (see conftest) so other API tests
can hammer endpoints freely; here we flip the limiter on explicitly and drive it
to a 429. CORS is asserted against the import-time default origin allowlist. The
production surface trim is checked in a subprocess (ENV=production must be read
at app-construction time, which has already happened for the in-process app).
"""

import subprocess
import sys

import httpx
import pytest
import pytest_asyncio

from app import main, vector_store
from app.config import get_config
from app.pipeline import backfill
from app.ratelimit import limiter

# asyncio_mode=auto (pytest.ini) runs the async tests; the one sync test below
# must stay unmarked, so there's no module-level asyncio mark.


@pytest_asyncio.fixture
async def client(fake_redis, monkeypatch):
    async def noop_build(items):
        return None

    async def noop_backfill(item):
        return None

    async def fake_embed(text):
        return [0.0] * get_config().embedding_dims

    async def fake_search(vector, k, tenant_id=None):
        return []

    monkeypatch.setattr(vector_store, "build_context_index", noop_build)
    monkeypatch.setattr(backfill, "run_safe", noop_backfill)
    # /api/search is our stand-in expensive endpoint; stub its OpenAI embed +
    # vector lookup so the only thing that can reject a request is the limiter.
    monkeypatch.setattr(main, "embed", fake_embed)
    monkeypatch.setattr(vector_store, "search_papers", fake_search)
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


@pytest.fixture
def rate_limited(monkeypatch):
    """Enable the limiter with a tiny expensive-endpoint budget, fresh counters."""
    cfg = get_config()
    monkeypatch.setattr(cfg, "rate_limit_expensive", "2/minute")
    limiter.reset()
    limiter.enabled = True
    try:
        yield
    finally:
        limiter.enabled = False
        limiter.reset()


async def test_rate_limit_trips_429(client, rate_limited):
    # Budget is 2/minute; the third call in the window is rejected.
    r1 = await client.post("/api/search", json={"question": "q", "limit": 1})
    r2 = await client.post("/api/search", json={"question": "q", "limit": 1})
    r3 = await client.post("/api/search", json={"question": "q", "limit": 1})
    # The first two clear the limiter (they may 4xx/5xx downstream without a real
    # vector index, but they are NOT rate-limited); the third is the 429.
    assert r1.status_code != 429
    assert r2.status_code != 429
    assert r3.status_code == 429
    assert "Retry-After" in r3.headers


async def test_rate_limit_survives_rotation(client, rate_limited, monkeypatch):
    from app.auth import hash_token
    from app.models import Tenant
    from app.storage import store

    async def lookup(ref):
        return Tenant(id="b" if ref == hash_token("token-b") else "a", name="Workspace")
    monkeypatch.setattr(get_config(), "auth_disabled", False)
    monkeypatch.setattr(store, "get_tenant_by_token", lookup)
    a = {"Authorization": "Bearer token-a"}
    b = {"Authorization": "Bearer token-b"}
    for _ in range(3):
        last_a = await client.post("/api/search", json={"question": "q"}, headers=a)
    assert last_a.status_code == 429
    rotated = await client.post("/api/search", json={"question": "q"}, headers={"Authorization": "Bearer rotated"})
    assert rotated.status_code == 429
    # B still has its full budget.
    first_b = await client.post("/api/search", json={"question": "q"}, headers=b)
    assert first_b.status_code != 429


async def test_cors_allowed_origin(client):
    r = await client.options(
        "/api/search",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert r.headers.get("access-control-allow-origin") == "http://localhost:5173"


async def test_cors_disallowed_origin(client):
    r = await client.options(
        "/api/search",
        headers={
            "Origin": "http://evil.example.com",
            "Access-Control-Request-Method": "POST",
        },
    )
    # Starlette omits the allow-origin header entirely for a foreign origin.
    assert "access-control-allow-origin" not in r.headers


def test_production_surface_trimmed():
    """ENV=production: auto-docs 404, GET / is a banner (not a /dev redirect),
    and the dev JSON endpoints are mounted-but-bearer-gated (401 without a token,
    the authenticated status view) — not removed.

    Checked by actually driving the app over ASGI in a subprocess (ENV must be
    read at construction time), rather than introspecting app.routes.
    """
    script = (
        "import os, asyncio, httpx\n"
        "os.environ['ENV']='production'\n"
        "os.environ['AUTH_DISABLED']='false'\n"
        "os.environ.setdefault('OPENAI_API_KEY','x')\n"
        "os.environ.setdefault('ANTHROPIC_API_KEY','x')\n"
        "import app.main as m\n"
        "async def go():\n"
        "    t=httpx.ASGITransport(app=m.app)\n"
        "    async with httpx.AsyncClient(transport=t, base_url='http://t') as c:\n"
        "        assert (await c.get('/docs')).status_code == 404\n"
        "        assert (await c.get('/openapi.json')).status_code == 404\n"
        "        assert (await c.get('/api/dev/status')).status_code == 401\n"
        "        assert (await c.get('/api/dev/metrics')).status_code == 401\n"
        "        r = await c.get('/', follow_redirects=False)\n"
        "        assert r.status_code == 200 and 'location' not in r.headers\n"
        "    print('OK')\n"
        "asyncio.run(go())\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert "OK" in proc.stdout


async def test_invite_bucket_ignores_bearer_token(client, rate_limited, monkeypatch):
    monkeypatch.setattr(get_config(), "auth_disabled", False)
    for index in range(6):
        result = await client.post("/api/invites/redeem", json={"code": "missing", "workspace_name": "Test"},
                                   headers={"Authorization": f"Bearer unused-{index}"})
        assert result.status_code == (429 if index == 5 else 400)

async def test_failed_auth_budget_precedes_lookup(client, rate_limited, monkeypatch):
    from unittest.mock import AsyncMock
    from app.storage import store

    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(store, "get_tenant_by_token", lookup)
    monkeypatch.setattr(get_config(), "auth_disabled", False)
    monkeypatch.setattr(get_config(), "rate_limit_failed_auth", "2/5 minutes")
    for expected in (401, 401, 429):
        response = await client.get("/api/profile", headers={"Authorization": "Bearer invalid"})
        assert response.status_code == expected
    assert lookup.await_count == 2
