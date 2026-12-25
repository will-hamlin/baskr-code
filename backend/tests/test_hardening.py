"""End-to-end resilience behaviors: corrupt-data tolerance, concurrency-safe
metrics, self-healing ingestion, graceful API degradation."""

import asyncio

import asyncpg
import httpx
import pytest
import pytest_asyncio
from redis.exceptions import ConnectionError as RedisConnectionError

from app import embeddings, llm, main, resilience, vector_store
from app.models import FlaggedPaper, Label, Paper, Source
from app.pipeline import ingestion_loop, screener, sources
from app.pipeline.screener import ScreenResult, ScreenStatus
from app.storage import redis_client as rc
from app.storage import store


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def _instant(_):
        return None

    monkeypatch.setattr(resilience.asyncio, "sleep", _instant)


def _flagged(doi="10.1/x", label=Label.ANSWERS):
    p = Paper(title="T", source=Source.ARXIV, doi=doi, abstract="a")
    return FlaggedPaper(**p.model_dump(), label=label, reason="r")


# --- corrupt-data tolerance ----------------------------------------------


async def test_corrupt_flagged_record_is_skipped(fake_redis):
    good = _flagged("10.1/good")
    bad = _flagged("10.1/bad")
    await rc.save_flagged(good)
    await rc.save_flagged(bad)
    # Corrupt the bad record's label so it fails model validation.
    await fake_redis.hset(rc.K_FLAGGED.format(id=bad.id), "label", "NOT_A_LABEL")

    feed = await rc.list_flagged()
    ids = {p.id for p in feed}
    assert good.id in ids and bad.id not in ids  # corrupt one skipped, feed survives


async def test_corrupt_settings_fall_back_to_defaults(fake_redis):
    s = await rc.get_settings()
    await rc.put_settings(s)
    await fake_redis.hset(rc.K_SETTINGS, "vector_threshold", "not-a-number")
    recovered = await rc.get_settings()
    assert recovered.vector_threshold == 0.35  # default, not a crash


# --- concurrency-safe metrics (the lost-update fix) -----------------------


async def test_concurrent_label_increments_are_atomic(fake_redis):
    # 100 concurrent bumps; the old JSON read-modify-write would lose updates.
    await asyncio.gather(*[rc.incr_label("ANSWERS") for _ in range(100)])
    m = await rc.get_metrics()
    assert m.by_label == {"ANSWERS": 100}


async def test_metric_incr_swallows_redis_error(fake_redis, monkeypatch):
    async def boom(*a, **k):
        raise RedisConnectionError("down")

    monkeypatch.setattr(fake_redis, "hincrby", boom)
    # Must not raise — metrics are best-effort.
    await rc.incr_metric("papers_scanned")
    await rc.incr_label("ANSWERS")


# --- screener never cascades ---------------------------------------------


async def test_screen_returns_error_on_stage_failure(fake_redis, monkeypatch):
    async def boom(_text):
        raise RuntimeError("embedding service exploded")

    monkeypatch.setattr(embeddings, "embed", boom)
    result = await screener.screen(_flagged_paper())
    assert result.status is ScreenStatus.ERROR  # contained, not raised


def _flagged_paper():
    return Paper(title="T", source=Source.ARXIV, doi="10.1/z", abstract="abstract")


# --- ingestion loop self-heals errored papers -----------------------------


async def test_errored_paper_is_unmarked_and_retried(fake_redis, monkeypatch):
    from app.models import ContextItem
    await store.add_context(ContextItem(text="Research"))
    paper = _flagged_paper()
    state = {"status": ScreenStatus.ERROR}

    def fake_build(name, source_options=None):
        class S:
            async def fetch(self, since):
                return [paper] if name is Source.ARXIV else []

        return S()

    # Phase A returns a terminal ScreenResult (ERROR first, then FLAGGED). The
    # loop unmarks ERROR papers so they retry — no batch/finalize needed here.
    async def fake_prefilter(p, tick, only_tenant=None):
        return ScreenResult(status=state["status"])

    monkeypatch.setattr(sources, "build_source", fake_build)
    monkeypatch.setattr(screener, "screen_prefilter", fake_prefilter)

    s = await store.get_settings()
    s.sources_enabled = [Source.ARXIV]
    await store.put_settings(s)

    first = await ingestion_loop.run_once()
    assert first["errors"] == 1 and first["scanned"] == 0
    # The dedup key was removed, so the paper is eligible again.
    assert await store.is_seen(paper.dedup_key()) is False

    # Next tick the stage recovers → paper is processed.
    state["status"] = ScreenStatus.FLAGGED
    second = await ingestion_loop.run_once()
    assert second["flagged"] == 1


# --- source per-record parse isolation ------------------------------------


def test_one_bad_record_does_not_drop_batch():
    payload = {
        "results": [
            {
                "title": "Good",
                "abstract_inverted_index": {"x": [0]},
                "authorships": [{"author": {"display_name": "A"}}],
                "publication_date": "2026-06-01",
            },
            {"title": "Bad", "authorships": "this-should-be-a-list"},
        ]
    }
    papers = sources.OpenAlexSource.parse(payload)
    assert [p.title for p in papers] == ["Good"]  # bad one skipped, good kept


def test_safe_parse_handles_invalid_payload():
    assert sources._safe_parse(sources.ArxivSource.parse, "<not-xml", Source.ARXIV) == []


# --- external client retry ------------------------------------------------


async def test_embeddings_retry_on_transient(fake_redis, monkeypatch):
    monkeypatch.setenv("EMBEDDING_DIMS", "2")
    embeddings.get_config.cache_clear()
    calls = {"n": 0}

    class Emb:
        async def create(self, model, input, dimensions):
            calls["n"] += 1
            if calls["n"] == 1:
                raise type("APITimeoutError", (Exception,), {})()

            class D:
                index = 0
                embedding = [1.0, 2.0]

            return type("R", (), {"data": [D()]})()

    class Client:
        embeddings = Emb()

    embeddings.set_client(Client())
    try:
        vec = await embeddings.embed("hello")
        assert vec == [1.0, 2.0]
        assert calls["n"] == 2  # retried once
    finally:
        embeddings.set_client(None)
        embeddings.get_config.cache_clear()


# --- API graceful degradation --------------------------------------------


@pytest_asyncio.fixture
async def client(fake_redis, monkeypatch):
    async def noop_build(items):
        return None

    monkeypatch.setattr(vector_store, "build_context_index", noop_build)
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


async def test_redis_error_returns_503(client, monkeypatch):
    """A working-layer (Redis) outage on a Redis-backed endpoint -> 503."""
    async def boom(*a, **k):
        raise RedisConnectionError("redis down")

    monkeypatch.setattr(rc, "get_metrics", boom)
    r = await client.get("/api/metrics")
    assert r.status_code == 503
    assert r.headers.get("Retry-After") == "5"


async def test_postgres_error_returns_503(client, monkeypatch):
    """A durable-store (Postgres) outage on a Postgres-backed endpoint -> 503."""
    async def boom(*a, **k):
        raise asyncpg.PostgresError("durable store down")

    monkeypatch.setattr(store, "list_flagged", boom)
    r = await client.get("/api/papers/flagged")
    assert r.status_code == 503
    assert r.headers.get("Retry-After") == "5"


async def test_health_reports_degraded_when_redis_down(client, monkeypatch):
    async def down():
        return False

    monkeypatch.setattr(rc, "ping", down)
    r = await client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "degraded"
    assert r.json()["redis"] == "down"


async def test_health_ok_when_redis_up(client):
    r = await client.get("/api/health")
    assert r.json()["redis"] == "up"
