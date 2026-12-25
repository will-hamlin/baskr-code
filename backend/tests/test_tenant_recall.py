from unittest.mock import AsyncMock

import pytest

from app import config, vector_store
from app.models import ContextItem, Settings
from app.pipeline import screener
from app.vector_store import ContextMatch


@pytest.fixture(autouse=True)
def cleanup():
    config.get_config.cache_clear()
    yield
    config.get_config.cache_clear()


async def test_every_populated_tenant_gets_filtered_query(monkeypatch):
    monkeypatch.setenv("CONTEXT_SEARCH_MODE", "per_tenant")
    items = {t: [ContextItem(tenant_id=t, text=t)] for t in ("dominant", "small")}
    tick = screener.TickContext(Settings(), corpora={**items, "empty": []})
    calls = []
    async def query(embedding, k, tenant_id):
        calls.append((k, tenant_id))
        return [ContextMatch(item=items[tenant_id][0], similarity=.8 if tenant_id == "small" else .9)]
    monkeypatch.setattr(vector_store, "search_context", query)
    matches = await screener._context_matches([1], tick)
    assert set(calls) == {(3, "dominant"), (3, "small")}
    assert set(screener._top_per_tenant(matches)) == {"dominant", "small"}


async def test_backfill_remains_one_filtered_query(monkeypatch):
    monkeypatch.setenv("CONTEXT_SEARCH_MODE", "per_tenant")
    query = AsyncMock(return_value=[])
    monkeypatch.setattr(vector_store, "search_context", query)
    await screener._context_matches([1], screener.TickContext(Settings()), "lab")
    query.assert_awaited_once()
    assert query.await_args.kwargs["tenant_id"] == "lab"


async def test_shared_default_preserves_one_query(monkeypatch):
    query = AsyncMock(return_value=[])
    monkeypatch.setattr(vector_store, "search_context", query)
    await screener._context_matches([1], screener.TickContext(Settings()))
    query.assert_awaited_once()
    assert query.await_args.kwargs["tenant_id"] is None


@pytest.mark.integration
async def test_real_filtered_queries_find_small_tenant(redis_stack, monkeypatch):
    from app import embeddings
    monkeypatch.setenv("CONTEXT_SEARCH_MODE", "per_tenant")
    dims = config.get_config().embedding_dims
    vector = [1.0] + [0.0] * (dims - 1)
    items = [ContextItem(tenant_id="dominant", text=f"d{i}") for i in range(30)]
    small = ContextItem(tenant_id="small", text="s")
    monkeypatch.setattr(vector_store, "embed_batch", AsyncMock(return_value=[vector] * 31))
    await vector_store.build_context_index([*items, small])
    tick = screener.TickContext(Settings(), corpora={"dominant": items, "small": [small]})
    matches = await screener._context_matches(vector, tick)
    assert {m.item.tenant_id for m in matches} == {"dominant", "small"}
