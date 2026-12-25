"""Tests for the dev dashboard endpoints (status, metrics, page, redirect)."""

import httpx
import pytest
import pytest_asyncio

from app import main, vector_store
from app.dev import checks
from app.models import DEFAULT_TENANT_ID, FlaggedPaper, Label, Paper, Source
from app.storage import redis_client as rc
from app.storage import store


@pytest_asyncio.fixture
async def client(fake_redis, monkeypatch):
    async def noop_build(items):
        return None

    monkeypatch.setattr(vector_store, "build_context_index", noop_build)
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


def _flagged(doi):
    p = Paper(title="T", source=Source.ARXIV, doi=doi, abstract="a")
    return FlaggedPaper(**p.model_dump(), label=Label.ANSWERS, reason="r")


async def test_root_redirects_to_dev(client):
    r = await client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/dev"


async def test_dev_page_served(client):
    r = await client.get("/dev")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "baskr · dev dashboard" in r.text


async def test_dev_metrics_reads_real_data(client):
    await rc.incr_metric("papers_scanned", 10)
    await rc.incr_metric("papers_flagged", 4)
    await rc.incr_metric("discarded_prefilter", 5)
    await rc.incr_metric("discarded_llm", 1)
    await rc.incr_metric("abstracts_resolved_real", 4)
    await rc.incr_metric("abstracts_resolved_synthetic", 3)
    await rc.incr_label("ANSWERS")
    await rc.incr_label("ANSWERS")
    await rc.incr_label("EXTENDS")
    await store.save_flagged(_flagged("10.1/a"))
    await store.save_flagged(_flagged("10.1/b"))
    await store.save_to_archive(
        DEFAULT_TENANT_ID, (await store.list_flagged(DEFAULT_TENANT_ID))[0].id
    )
    await store.mark_seen("10.1/a")
    await store.mark_seen("10.1/b")

    r = await client.get("/api/dev/metrics")
    assert r.status_code == 200
    d = r.json()
    assert d["redis_ok"] is True
    # Field-name remap: my discarded_prefilter → dashboard papers_discarded_prefilter.
    assert d["counters"]["papers_discarded_prefilter"] == 5
    assert d["counters"]["papers_discarded_llm"] == 1
    assert d["counters"]["abstracts_resolved_synthetic"] == 3
    assert d["labels"] == {"ANSWERS": 2, "EXTENDS": 1, "CONTRADICTS": 0, "BACKGROUND": 0}
    assert d["queues"]["flagged_pending"] == 2
    assert d["queues"]["archived"] == 1
    assert d["queues"]["seen_dois"] == 2
    assert d["flag_rate"] == 0.4
    assert "pdf_success_rate" not in d


async def test_dev_metrics_degrades_when_redis_errors(client, fake_redis, monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("redis exploded")

    monkeypatch.setattr(fake_redis, "hgetall", boom)
    r = await client.get("/api/dev/metrics")
    assert r.status_code == 200
    d = r.json()
    assert d["redis_ok"] is False
    assert d["counters"]["papers_scanned"] == 0  # zeros, not a crash


async def test_dev_status_combines_checks(client, monkeypatch):
    async def ok_postgres(cfg):
        return {"name": "Postgres", "status": "ok", "detail": "up", "latency_ms": 1.0}

    async def ok_redis():
        return {"name": "Redis", "status": "ok", "detail": "up", "latency_ms": 1.0}

    async def down_openai(cfg):
        return {"name": "OpenAI", "status": "down", "detail": "x", "latency_ms": None}

    async def unconf_anthropic(cfg):
        return {"name": "Anthropic", "status": "unconfigured", "detail": "x", "latency_ms": None}

    async def ok_source(name, enabled):
        return {"name": name, "status": "ok", "detail": "x", "latency_ms": 2.0}

    monkeypatch.setattr(checks, "check_postgres", ok_postgres)
    monkeypatch.setattr(checks, "check_redis", ok_redis)
    monkeypatch.setattr(checks, "check_openai", down_openai)
    monkeypatch.setattr(checks, "check_anthropic", unconf_anthropic)
    monkeypatch.setattr(checks, "check_source", ok_source)

    r = await client.get("/api/dev/status")
    assert r.status_code == 200
    d = r.json()
    assert d["overall"] == "down"  # OpenAI down dominates
    assert len(d["infrastructure"]) == 4
    assert len(d["sources"]) == len(checks.SOURCE_PROBES)
    assert "redis_url" in d["config"]


async def test_redis_url_redaction():
    from app.dev.router import _redact_redis

    assert _redact_redis("redis://user:secret@host:6379") == "redis://user:***@host:6379"
    assert _redact_redis("redis://localhost:6379") == "redis://localhost:6379"
