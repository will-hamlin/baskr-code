"""API tests against the ASGI app (no live scheduler / redis-stack).

httpx's ASGITransport does not run lifespan events, so the scheduler never
starts. We stub the context-index rebuild (needs RediSearch) and the LLM.
"""

from datetime import datetime, timedelta, timezone

import httpx
import pytest
import pytest_asyncio

from app import llm, main, vector_store
from app.models import ContextItem, ContextType, FlaggedPaper, Label, Paper, Source
from app.pipeline import backfill, questions
from app.storage import redis_client as rc
from app.storage import store


@pytest_asyncio.fixture
async def client(fake_redis, monkeypatch):
    async def noop_build(items):
        return None

    async def noop_backfill(item):
        return None

    async def noop_questions(tenant_id):
        return None

    monkeypatch.setattr(vector_store, "build_context_index", noop_build)
    # Never fire real scholarly-API/screening/LLM calls from add-context routes.
    monkeypatch.setattr(backfill, "run_safe", noop_backfill)
    monkeypatch.setattr(questions, "run_safe", noop_questions)
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


def _flagged(doi="10.1/x", label=Label.ANSWERS, breakthrough_potential=None, age_minutes=None):
    p = Paper(title="T", source=Source.ARXIV, doi=doi, abstract="a")
    extra = {}
    if age_minutes is not None:
        extra["flagged_at"] = datetime.now(timezone.utc) - timedelta(minutes=age_minutes)
    return FlaggedPaper(**p.model_dump(), label=label, reason="r",
                        breakthrough_potential=breakthrough_potential, **extra)


async def test_health(client):
    r = await client.get("/api/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


async def test_flagged_feed_and_label_filter(client):
    await store.save_flagged(_flagged("10.1/a", Label.ANSWERS))
    await store.save_flagged(_flagged("10.1/b", Label.BACKGROUND))

    # Restrict the feed to ANSWERS only.
    s = await store.get_settings()
    s.label_filter = [Label.ANSWERS]
    await store.put_settings(s)

    r = await client.get("/api/papers/flagged")
    assert r.status_code == 200
    body = r.json()
    labels = {item["label"] for item in body["items"]}
    assert labels == {"ANSWERS"}
    assert body["total"] == 2  # total counts everything, feed is filtered


async def test_flagged_discovery_sort_orders_by_breakthrough_potential(client):
    # Saved oldest-first; recency and discovery orderings should differ.
    # Explicit times: a coarse clock can give three quick saves the same timestamp.
    await store.save_flagged(_flagged("10.1/lo", breakthrough_potential=20, age_minutes=3))
    await store.save_flagged(_flagged("10.1/hi", breakthrough_potential=95, age_minutes=2))
    await store.save_flagged(_flagged("10.1/none", breakthrough_potential=None, age_minutes=1))

    disc = (await client.get("/api/papers/flagged?sort=discovery")).json()["items"]
    scores = [it["breakthrough_potential"] for it in disc]
    # Highest first, None (unscored) last.
    assert scores[0] == 95
    assert scores[-1] is None

    recent = (await client.get("/api/papers/flagged?sort=recent")).json()["items"]
    # Recent order is newest-saved first, independent of score.
    assert recent[0]["breakthrough_potential"] is None


async def test_flagged_rejects_bad_sort(client):
    r = await client.get("/api/papers/flagged?sort=bogus")
    assert r.status_code == 422  # pattern-validated query param


async def test_save_to_archive_flow(client):
    fp = _flagged("10.1/save")
    await store.save_flagged(fp)
    r = await client.post(f"/api/papers/{fp.id}/save")
    assert r.status_code == 200
    arch = await client.get("/api/papers/archive")
    assert any(item["id"] == fp.id for item in arch.json()["items"])


async def test_save_missing_returns_404(client):
    r = await client.post("/api/papers/nope/save")
    assert r.status_code == 404


async def test_dismiss_hides_from_feed_and_records_feedback(client, fake_db):
    from app.models import DEFAULT_TENANT_ID

    fp = _flagged("10.1/dismiss")
    await store.save_flagged(fp)
    # Seed a training-log row (as the screener would have) so feedback attaches.
    await store.log_classification(
        fp, DEFAULT_TENANT_ID, fp.label, fp.reason,
        discarded=False, top_similarity=0.8, corpus_hash="h", model="m",
    )

    r = await client.post(f"/api/papers/{fp.id}/dismiss")
    assert r.status_code == 200
    assert r.json() == {"status": "dismissed", "id": fp.id}

    # Gone from the default feed (and from its total).
    feed = (await client.get("/api/papers/flagged")).json()
    assert all(item["id"] != fp.id for item in feed["items"])
    assert feed["total"] == 0
    # The negative-relevance signal reached the flywheel log.
    entry = fake_db.training_log[(fp.id, DEFAULT_TENANT_ID)]
    assert entry["feedback"] == "dismissed"


async def test_dismiss_missing_returns_404(client):
    r = await client.post("/api/papers/nope/dismiss")
    assert r.status_code == 404


async def test_save_records_saved_feedback(client, fake_db):
    from app.models import DEFAULT_TENANT_ID

    fp = _flagged("10.1/savefb")
    await store.save_flagged(fp)
    await store.log_classification(
        fp, DEFAULT_TENANT_ID, fp.label, fp.reason,
        discarded=False, top_similarity=0.8, corpus_hash="h", model="m",
    )
    r = await client.post(f"/api/papers/{fp.id}/save")
    assert r.status_code == 200
    entry = fake_db.training_log[(fp.id, DEFAULT_TENANT_ID)]
    assert entry["feedback"] == "saved"


async def test_pdf_missing_returns_404(client):
    fp = _flagged("10.1/nopdf")
    await store.save_flagged(fp)
    r = await client.get(f"/api/papers/{fp.id}/pdf")
    assert r.status_code == 404


async def test_context_text_crud(client):
    r = await client.post("/api/context/text", json={"text": "we ask Q", "type": "question"})
    assert r.status_code == 200
    item_id = r.json()["id"]

    r = await client.get("/api/context")
    assert len(r.json()["items"]) == 1

    r = await client.delete(f"/api/context/{item_id}")
    assert r.status_code == 200
    r = await client.get("/api/context")
    assert r.json()["items"] == []


async def test_get_context_splits_auto_questions(client):
    from app.models import ContextItem, ContextType, DEFAULT_TENANT_ID

    await store.add_context(
        ContextItem(tenant_id=DEFAULT_TENANT_ID, text="user note", type=ContextType.NOTE)
    )
    await store.add_context(
        ContextItem(
            tenant_id=DEFAULT_TENANT_ID, text="auto Q?", type=ContextType.QUESTION,
            auto_generated=True,
        )
    )
    body = (await client.get("/api/context")).json()
    # User-authored context is editable; auto-questions are surfaced separately
    # so they don't clutter (or get deleted from) the manage-context list.
    assert [i["text"] for i in body["items"]] == ["user note"]
    assert [i["text"] for i in body["auto_questions"]] == ["auto Q?"]


async def test_context_text_empty_rejected(client):
    r = await client.post("/api/context/text", json={"text": "   "})
    assert r.status_code == 400


async def test_context_pdf_extraction(client, monkeypatch):
    async def fake_extract(text):
        return [{"type": "finding", "text": "F1"}]

    monkeypatch.setattr(llm, "extract_context_from_pdf", fake_extract)
    from app import pdf_processing
    monkeypatch.setattr(pdf_processing, "extract_text", lambda raw, limit: "some text")

    files = {"file": ("doc.pdf", b"%PDF-fake", "application/pdf")}
    r = await client.post("/api/context/pdf", files=files)
    assert r.status_code == 200
    assert r.json()["items"] == [{"type": "finding", "text": "F1"}]


async def test_backfill_missing_context_returns_404(client):
    r = await client.post("/api/context/nope/backfill")
    assert r.status_code == 404


async def test_backfill_endpoint_returns_summary(client, monkeypatch):
    # Seed a context item, then stub the backfill machinery and trigger it.
    item = ContextItem(text="soft actor critic is most sample efficient", type=ContextType.FINDING)
    await store.add_context(item)

    async def fake_backfill(ctx_item, progress=None):
        s = backfill.BackfillSummary(context_id=ctx_item.id, queries=["q"])
        s.recalled = 3
        s.screened = 3
        s.flagged = 1
        s.flagged_ids = ["paper1"]
        s.by_label = {"CONTRADICTS": 1}
        return s

    monkeypatch.setattr(backfill, "backfill_context_item", fake_backfill)
    r = await client.post(f"/api/context/{item.id}/backfill")
    assert r.status_code == 200
    body = r.json()
    assert body["context_id"] == item.id
    assert body["flagged"] == 1
    assert body["by_label"] == {"CONTRADICTS": 1}


async def test_settings_get_put(client):
    r = await client.get("/api/settings")
    assert r.status_code == 200
    assert r.json()["vector_threshold"] == 0.35

    new = r.json()
    new["vector_threshold"] = 0.6
    r = await client.put("/api/settings", json=new)
    assert r.status_code == 200
    assert (await client.get("/api/settings")).json()["vector_threshold"] == 0.6


async def test_metrics_endpoint(client):
    await rc.incr_metric("papers_scanned", 5)
    r = await client.get("/api/metrics")
    assert r.status_code == 200
    assert r.json()["papers_scanned"] == 5


async def test_manual_ingest_trigger(client, monkeypatch):
    async def fake_run():
        return {"scanned": 3, "flagged": 1, "discarded": 2}

    monkeypatch.setattr(main.ingestion_loop, "run_once", fake_run)
    r = await client.post("/api/ingest/run")
    assert r.status_code == 200
    assert r.json() == {"scanned": 3, "flagged": 1, "discarded": 2}

@pytest.mark.parametrize("code,expected", [(429, "rate_limited"), (503, "source_unreachable")])
async def test_guided_run_reports_source_failure(client, monkeypatch, code, expected):
    async def unavailable(query, limit):
        req = httpx.Request("GET", "https://example.test")
        raise httpx.HTTPStatusError("unavailable", request=req, response=httpx.Response(code))
    monkeypatch.setattr(backfill, "_search_openalex", unavailable)
    item = ContextItem(text="kelp recruitment", type=ContextType.QUESTION)
    await store.add_context(item)
    result = await client.post(f"/api/first-session/runs/{item.id}")
    assert result.status_code == 202
    run_id = result.json()["id"]
    report = (await client.get(f"/api/first-session/runs/{run_id}")).json()
    assert report["failures"] == [{"step":expected, "query":item.text}]
    assert report["errors"] == 1 and report["recalled"] == 0
    assert await store.get_backfill_run("other", run_id) is None


async def test_runtime_source_criteria(client):
    from app.pipeline.sources import build_source
    settings = (await client.get("/api/settings")).json()
    settings["source_options"] = {"pubmed":["kelp"], "arxiv":["q-bio.PE"]}
    assert (await client.put("/api/settings", json=settings)).status_code == 200
    options = (await store.get_settings()).source_options
    assert build_source(Source.PUBMED, options).term == "kelp"
    assert build_source(Source.ARXIV, options).categories == ["q-bio.PE"]
