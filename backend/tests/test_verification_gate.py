"""
Central processing model — Step 7 verification gate.

The plan's gate criteria, promoted from the 2026-07-11/12 ad-hoc e2e harness
into a permanent integration suite. This is the bar for onboarding a second
real tenant onto the central deployment:

  1. Two tenants with DISJOINT contexts show no cross-tenant leakage anywhere:
     feeds, search, archive, context, settings, and auth (wrong-tenant access
     404s; missing/invalid tokens 401).
  2. One paper relevant to both tenants is flagged INDEPENDENTLY for each —
     same fetched id, two rows, per-tenant labels.
  3. Per-tenant durable metrics reconcile against the tick's totals and feeds.
  4. Kill/restart — including a full Redis wipe — preserves every tenant's
     durable state, and the shared context index rebuilds from Postgres.

Runs against a REAL Postgres (``durable_db``) and redis-stack (``redis_stack``);
only the two external model calls are stubbed: OpenAI embeddings (keyword
vectorizer) and Stage-2 classification (scripted labels). Everything else —
auth, routes, screener fan-out, Batch expansion, vector KNN, housekeeping — is
the production code path.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

import httpx
import pytest
import pytest_asyncio

from app import config, embeddings, llm, main, vector_store
from app.auth import hash_token
from app.models import Label, Paper, Source, Tenant, TenantKind, TenantSettings
from app.pipeline import backfill, ingestion_loop, sources
from app.storage import db, store
from app.storage import redis_client as rc

pytestmark = pytest.mark.integration

DIMS = 1536


# ---------------------------------------------------------------------------
# Stubs: keyword embeddings + scripted Stage-2 labels
# ---------------------------------------------------------------------------


def _vec(text: str) -> list[float]:
    t = text.lower()
    v = [0.0] * DIMS
    v[0] = 5.0 if "protein" in t else 0.05
    v[1] = 5.0 if ("econom" in t or "market" in t) else 0.05
    v[2] = 1.0  # nonzero baseline so nothing is a zero vector
    return v


@dataclass
class _Datum:
    index: int
    embedding: list


@dataclass
class _Resp:
    data: list


class _StubEmbeddings:
    async def create(self, model, input, dimensions):
        return _Resp(data=[_Datum(i, _vec(t)) for i, t in enumerate(input)])


class _StubOpenAI:
    def __init__(self):
        self.embeddings = _StubEmbeddings()


class FakeSource:
    def __init__(self, papers):
        self._papers = papers

    async def fetch(self, since):
        return list(self._papers)


# (doi, tenant_id) -> (Label, reason); everything else resolves ANSWERS.
_LABELS: dict[tuple[str, str], tuple[Label, str]] = {}


async def _fake_classify_batch(items, **kwargs):
    out = {}
    for paper, tenant_id, _ctx, _matched in items:
        label, reason = _LABELS.get(
            (paper.doi, tenant_id), (Label.ANSWERS, "relevant")
        )
        out[(paper.id, tenant_id)] = (label, reason, "", None)
    return out


async def _fake_generate_questions(context_items, n=4):
    return []


# ---------------------------------------------------------------------------
# Fixture: real stores, auth ON, two tenants with disjoint contexts
# ---------------------------------------------------------------------------


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest_asyncio.fixture
async def gate(durable_db, redis_stack, monkeypatch):
    """Two-tenant world against real stores; yields an authed HTTP client."""
    monkeypatch.setenv("AUTH_DISABLED", "false")
    monkeypatch.setenv("API_AUTH_TOKEN", "")  # per-tenant tokens only
    monkeypatch.setenv("PDF_DOWNLOAD_ENABLED", "false")
    monkeypatch.setenv("BACKFILL_ENABLED", "false")  # gate isolates the forward loop
    config.get_config.cache_clear()

    embeddings.set_client(_StubOpenAI())
    monkeypatch.setattr(llm, "classify_batch", _fake_classify_batch)
    monkeypatch.setattr(llm, "generate_questions", _fake_generate_questions)
    _LABELS.clear()

    await db.create_tenant(
        Tenant(id="lab-a", kind=TenantKind.LAB, name="Protein Lab",
               token_ref=hash_token("tok-a"))
    )
    await db.create_tenant(
        Tenant(id="lab-b", kind=TenantKind.TOPIC, name="Econ Topic",
               token_ref=hash_token("tok-b"))
    )

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://gate") as client:
        for token in ("tok-a", "tok-b"):
            assert (await client.post("/api/workspace/disclosure", headers=_bearer(token))).status_code == 200
        # Disjoint contexts, added through the real authed API.
        r = await client.post(
            "/api/context/text",
            json={"text": "protein folding kinetics in yeast"},
            headers=_bearer("tok-a"),
        )
        assert r.status_code == 200
        r = await client.post(
            "/api/context/text",
            json={"text": "labor market economics of automation"},
            headers=_bearer("tok-b"),
        )
        assert r.status_code == 200
        yield client

    embeddings.set_client(None)
    config.get_config.cache_clear()


def _papers():
    return [
        Paper(title="A protein study", source=Source.ARXIV, doi="10/prot",
              abstract="deep protein folding analysis"),
        Paper(title="An economics study", source=Source.ARXIV, doi="10/econ",
              abstract="labor market economics of supply"),
        Paper(title="Protein economics", source=Source.ARXIV, doi="10/both",
              abstract="protein folding meets market economics"),
    ]


async def _run_tick(monkeypatch, papers) -> dict:
    monkeypatch.setattr(
        sources, "build_source",
        lambda name, source_options=None: FakeSource(
            papers if name is Source.ARXIV else []
        ),
    )
    settings = await store.get_settings()
    settings.sources_enabled = [Source.ARXIV]
    await store.put_settings(settings)
    return await ingestion_loop.run_once()


# ---------------------------------------------------------------------------
# Criterion 1 + 2 — isolation everywhere; shared paper flagged independently
# ---------------------------------------------------------------------------


async def test_gate_isolation_and_independent_flags(gate, monkeypatch):
    _LABELS[("10/both", "lab-b")] = (Label.CONTRADICTS, "challenges an assumption")
    summary = await _run_tick(monkeypatch, _papers())
    assert summary["errors"] == 0

    # --- auth is fail-closed and tenant-scoped ---
    assert (await gate.get("/api/papers/flagged")).status_code == 401
    assert (
        await gate.get("/api/papers/flagged", headers=_bearer("wrong"))
    ).status_code == 401
    assert (await gate.get("/api/health")).status_code == 200  # LB probe stays open
    session_a = (
        await gate.get("/api/auth/session", headers=_bearer("tok-a"))
    ).json()
    assert session_a == {
        "tenant": {"id": "lab-a", "name": "Protein Lab", "kind": "lab", "is_operator": False}
    }

    # --- feeds: each tenant sees exactly its own papers ---
    a = (await gate.get("/api/papers/flagged", headers=_bearer("tok-a"))).json()
    b = (await gate.get("/api/papers/flagged", headers=_bearer("tok-b"))).json()
    assert {i["doi"] for i in a["items"]} == {"10/prot", "10/both"}
    assert {i["doi"] for i in b["items"]} == {"10/econ", "10/both"}

    # --- the shared paper: same fetched id, independent labels ---
    a_both = next(i for i in a["items"] if i["doi"] == "10/both")
    b_both = next(i for i in b["items"] if i["doi"] == "10/both")
    assert a_both["id"] == b_both["id"]
    assert a_both["label"] == "ANSWERS"
    assert b_both["label"] == "CONTRADICTS"
    assert a_both["tenant_id"] == "lab-a" and b_both["tenant_id"] == "lab-b"

    # --- the dedup guard stays global: three papers, three rows ---
    assert await db.count_seen() == 3

    # --- context isolation through the API ---
    ctx_a = (await gate.get("/api/context", headers=_bearer("tok-a"))).json()["items"]
    assert [c["tenant_id"] for c in ctx_a] == ["lab-a"]

    # --- search: TAG-filtered per caller; a tenant-only paper never crosses ---
    ra = (
        await gate.post("/api/search", json={"question": "protein folding", "limit": 20},
                        headers=_bearer("tok-a"))
    ).json()
    rb = (
        await gate.post("/api/search", json={"question": "protein folding", "limit": 20},
                        headers=_bearer("tok-b"))
    ).json()
    assert {h["paper"]["doi"] for h in ra} <= {"10/prot", "10/both"}
    assert "10/prot" not in {h["paper"]["doi"] for h in rb}
    assert all(h["paper"]["tenant_id"] == "lab-a" for h in ra)

    # --- archive: saving is per (paper, tenant); the other tenant sees nothing ---
    r = await gate.post(f"/api/papers/{a_both['id']}/save", headers=_bearer("tok-a"))
    assert r.status_code == 200
    arch_a = (await gate.get("/api/papers/archive", headers=_bearer("tok-a"))).json()["items"]
    arch_b = (await gate.get("/api/papers/archive", headers=_bearer("tok-b"))).json()["items"]
    assert [i["id"] for i in arch_a] == [a_both["id"]]
    assert arch_b == []

    sources_path = "/api/first-session/sources"
    interests = {"criteria": {"pubmed": ["protein folding"]}}
    assert (await gate.put(sources_path, headers=_bearer("tok-a"), json=interests)).status_code == 200
    assert (await gate.get(sources_path, headers=_bearer("tok-a"))).json()["criteria"] == interests["criteria"]
    assert (await gate.get(sources_path, headers=_bearer("tok-b"))).json()["criteria"] is None

    # --- settings: one tenant's stored prefs never affect the other ---
    await store.put_tenant_settings("lab-b", TenantSettings(vector_threshold=0.99))
    assert await store.get_tenant_settings("lab-a") is None  # still inherits global
    stored = await store.get_tenant_settings("lab-b")
    assert stored is not None and stored.vector_threshold == 0.99


async def test_gate_cross_tenant_actions_404(gate, monkeypatch):
    await _run_tick(monkeypatch, _papers())
    b_items = (
        await gate.get("/api/papers/flagged", headers=_bearer("tok-b"))
    ).json()["items"]
    b_only = next(i for i in b_items if i["doi"] == "10/econ")
    # lab-a cannot dismiss, save, or fetch lab-b's paper.
    for verb, path in (
        ("post", f"/api/papers/{b_only['id']}/dismiss"),
        ("post", f"/api/papers/{b_only['id']}/save"),
        ("get", f"/api/papers/{b_only['id']}/pdf"),
    ):
        resp = await getattr(gate, verb)(path, headers=_bearer("tok-a"))
        assert resp.status_code == 404, (path, resp.status_code)


# ---------------------------------------------------------------------------
# Criterion 3 — per-tenant metrics reconcile against the tick totals
# ---------------------------------------------------------------------------


async def test_gate_metrics_reconcile(gate, monkeypatch):
    # lab-b discards the econ paper (BACKGROUND falls in the default rule).
    _LABELS[("10/econ", "lab-b")] = (Label.BACKGROUND, "just background")
    summary = await _run_tick(monkeypatch, _papers())

    # Paper-level tick totals: prot + both flagged; econ's only pair discarded.
    assert summary == {"scanned": 3, "flagged": 2, "discarded": 1, "errors": 0}

    ma = await db.get_tenant_metrics("lab-a")
    mb = await db.get_tenant_metrics("lab-b")
    # Per tenant: screened == flagged + discarded_llm (every Stage-2 pair is
    # accounted for), and flagged reconciles with the tenant's actual feed.
    assert ma.get("screened") == 2 and ma.get("flagged") == 2
    assert ma.get("discarded_llm") is None
    assert mb.get("screened") == 2
    assert mb.get("flagged") == 1 and mb.get("discarded_llm") == 1
    assert await db.count_flagged("lab-a", include_dismissed=True) == ma["flagged"]
    assert await db.count_flagged("lab-b", include_dismissed=True) == mb["flagged"]
    # Cross-check the durable view against the authed API.
    api_a = (
        await gate.get("/api/metrics/tenant", headers=_bearer("tok-a"))
    ).json()
    assert api_a["tenant_id"] == "lab-a" and api_a["counters"] == ma
    # The flywheel logged every Stage-2 pair (2 + 2), discards included.
    assert await db.count_training_log() == 4
    assert await db.count_training_log("lab-b") == 2


# ---------------------------------------------------------------------------
# Criterion 4 — kill/restart (and a full Redis wipe) preserves every tenant
# ---------------------------------------------------------------------------


async def test_gate_restart_and_redis_wipe_preserve_tenants(gate, monkeypatch):
    import asyncpg

    await _run_tick(monkeypatch, _papers())
    before_a = (await gate.get("/api/papers/flagged", headers=_bearer("tok-a"))).json()
    before_metrics = await db.get_tenant_metrics("lab-a")

    # --- simulate a process restart: new Postgres pool + wiped Redis ---
    old_pool = db._pool  # the fixture's pool; restored below for teardown
    dsn = os.environ["TEST_DATABASE_URL"]
    new_pool = await asyncpg.create_pool(dsn=dsn, min_size=1, max_size=4)
    db.set_pool(new_pool)
    await rc.get_redis().flushdb()  # the working layer is rebuildable — prove it
    vector_store.reset_indexes()
    try:
        await store.startup()  # idempotent schema pass, like boot
        items = await store.list_all_context()
        await vector_store.build_context_index(items)  # lifespan's rebuild

        # Durable state survived: tenants, feeds, metrics, auth resolution.
        tenants = {t.id for t in await store.list_tenants()}
        assert {"lab-a", "lab-b"} <= tenants
        after_a = (await gate.get("/api/papers/flagged", headers=_bearer("tok-a"))).json()
        assert after_a["total"] == before_a["total"] == 2
        assert await db.get_tenant_metrics("lab-a") == before_metrics

        # The shared context index rebuilt from Postgres with BOTH tenants.
        owners = {
            m.item.tenant_id
            for m in await vector_store.search_context(_vec("protein economics"), k=10)
        }
        assert {"lab-a", "lab-b"} <= owners
        only_a = await vector_store.search_context(_vec("protein"), k=10, tenant_id="lab-a")
        assert only_a and all(m.item.tenant_id == "lab-a" for m in only_a)
    finally:
        db.set_pool(old_pool)
        await new_pool.close()


async def test_gate_screening_evidence_survives_context_edit_and_archive(gate, monkeypatch):
    captured = []

    async def classify(items, **kwargs):
        captured.extend(items)
        return await _fake_classify_batch(items)

    monkeypatch.setattr(llm, "classify_batch", classify)
    summary = await _run_tick(monkeypatch, _papers())
    assert summary["errors"] == 0
    assert captured
    for paper, tenant, corpus, matched in captured:
        assert matched and len(matched) <= 3
        assert all(c.tenant_id == tenant for c in corpus + matched)

    snapshots = {}
    for tenant, token in [("lab-a", "tok-a"), ("lab-b", "tok-b")]:
        headers = _bearer(token)
        context = (await gate.get("/api/context", headers=headers)).json()["items"]
        known = {c["id"]: c for c in context}
        feed = (await gate.get("/api/papers/flagged", headers=headers)).json()["items"]
        shared = next(p for p in feed if p["doi"] == "10/both")
        snapshots[tenant] = shared
        assert shared["matched_context"]
        for evidence in shared["matched_context"]:
            assert evidence["id"] in known
            assert evidence["text"] == known[evidence["id"]]["text"]
            assert evidence["score"] >= .35
        saved = await gate.post(f"/api/papers/{shared['id']}/save", headers=headers)
        assert saved.status_code == 200

    before = snapshots["lab-a"]["matched_context"]
    context_id = before[0]["id"]
    edited = await gate.put(f"/api/context/{context_id}",
                            json={"text": "a revised protein question", "type": "question"},
                            headers=_bearer("tok-a"))
    assert edited.status_code == 200
    feed = (await gate.get("/api/papers/flagged", headers=_bearer("tok-a"))).json()["items"]
    assert next(p for p in feed if p["doi"] == "10/both")["matched_context"] == before
    archive = (await gate.get("/api/papers/archive", headers=_bearer("tok-a"))).json()["items"]
    assert archive[0]["matched_context"] == before
    other_archive = (await gate.get("/api/papers/archive", headers=_bearer("tok-b"))).json()["items"]
    assert other_archive[0]["matched_context"] == snapshots["lab-b"]["matched_context"]


async def test_gate_failed_tenant_write_does_not_abort_shared_paper(gate, monkeypatch):
    original = store.save_flagged

    async def fail_one(paper):
        if paper.tenant_id == "lab-a":
            raise RuntimeError("Injected tenant A persistence failure")
        await original(paper)

    monkeypatch.setattr(store, "save_flagged", fail_one)
    summary = await _run_tick(monkeypatch, [_papers()[2]])
    assert summary["flagged"] == 1
    assert await db.list_flagged("lab-a") == []
    assert len(await db.list_flagged("lab-b")) == 1
    assert (await db.get_tenant_metrics("lab-a"))["errors"] == 1
    assert (await db.get_tenant_metrics("lab-b"))["flagged"] == 1
    assert await db.count_seen() == 1


async def test_gate_counter_failure_after_write_does_not_rescreen(gate, monkeypatch):
    from unittest.mock import AsyncMock
    monkeypatch.setattr(rc, "incr_source", AsyncMock(side_effect=RuntimeError("Counter unavailable")))
    papers = [_papers()[0]]
    first = await _run_tick(monkeypatch, papers)
    assert first["flagged"] == 1 and first["errors"] == 0
    assert len(await db.list_flagged("lab-a")) == 1
    second = await _run_tick(monkeypatch, papers)
    assert second["scanned"] == 0 and second["errors"] == 0
    counters = await db.get_tenant_metrics("lab-a")
    assert counters["screened"] == 1 and counters["flagged"] == 1
