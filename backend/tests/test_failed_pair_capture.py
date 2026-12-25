from unittest.mock import AsyncMock

import pytest

from app import config
from app.models import Paper, Source, Tenant
from app.pipeline.screener import capture_failed_pair
from app.storage import db, store


@pytest.fixture(autouse=True)
def cleanup():
    config.get_config.cache_clear()
    yield
    config.get_config.cache_clear()


async def test_capture_is_opt_in_and_best_effort(monkeypatch):
    enqueue = AsyncMock(side_effect=ConnectionError("db down"))
    monkeypatch.setattr(store, "enqueue_failed_pair", enqueue)
    paper = Paper(title="T", source=Source.ARXIV)
    await capture_failed_pair(paper, "a", "finalization")
    enqueue.assert_not_awaited()
    monkeypatch.setenv("CAPTURE_FAILED_PAIRS", "true")
    config.get_config.cache_clear()
    await capture_failed_pair(paper, "a", "finalization")
    enqueue.assert_awaited_once()


@pytest.mark.integration
async def test_checkpoint_is_durable_deduplicated_and_tenant_scoped(durable_db):
    await db.create_tenant(Tenant(id="a", name="Lab A"))
    await db.create_tenant(Tenant(id="b", name="Lab B"))
    paper = Paper(title="T", source=Source.ARXIV)
    await db.enqueue_failed_pair(paper, "a", "classification")
    await db.enqueue_failed_pair(paper, "a", "finalization")
    await db.enqueue_failed_pair(paper, "b", "classification")
    await db.init_db()
    rows = await db.list_failed_pairs("a")
    assert len(rows) == 1 and rows[0]["occurrences"] == 2
    assert rows[0]["failure_stage"] == "finalization"
    assert len(await db.list_failed_pairs("b")) == 1
