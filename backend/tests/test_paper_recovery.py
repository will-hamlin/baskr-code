from unittest.mock import AsyncMock

import pytest

from app import vector_store as vs
from app.models import FlaggedPaper, Label, Source, Tenant
from app.storage import store


async def test_repair_reuses_completed_pages_and_preserves_owners(fake_redis, fake_db, monkeypatch):
    index = AsyncMock()
    monkeypatch.setattr(vs, "_get_papers_index", lambda: index)
    monkeypatch.setattr(vs, "_ensure_papers_index", AsyncMock())

    async def load(rows, id_field):
        for row in rows:
            await fake_redis.hset(f"{vs.PAPERS_PREFIX}:{row[id_field]}", mapping=row)

    index.load.side_effect = load
    for owner in ("lab-a", "lab-b"):
        await store.create_tenant(Tenant(id=owner, name=owner))
        paper = FlaggedPaper(id=owner, title=owner, abstract=owner, tenant_id=owner,
                             source=Source.ARXIV, label=Label.ANSWERS, reason="match")
        await store.save_flagged(paper)
        if owner == "lab-b":
            await store.save_to_archive(owner, paper.id)
            del fake_db.flagged[owner, paper.id]

    embed = AsyncMock(side_effect=[[[1.0]], RuntimeError("offline"), [[2.0]]])
    monkeypatch.setattr(vs, "embed_batch", embed)
    with pytest.raises(RuntimeError, match="offline"):
        await vs.recover_papers(batch_size=1)
    assert await store.get_archived("lab-b", "lab-b")
    await vs.recover_papers(batch_size=1)
    await vs.recover_papers(batch_size=1)
    assert embed.await_count == 3
    assert index.load.await_count == 2
    for owner in ("lab-a", "lab-b"):
        assert await fake_redis.hget(f"{vs.PAPERS_PREFIX}:{owner}:{owner}", "tenant_id") == owner
        assert not await fake_redis.exists(f"{vs.PAPERS_PREFIX}:lab-a:lab-b")


async def test_health_during_failed_background_recovery(fake_redis, monkeypatch):
    import asyncio
    import httpx
    from app import main
    from unittest.mock import Mock

    failed = asyncio.Event()

    async def fail():
        failed.set()
        raise RuntimeError("embedding service unavailable")

    monkeypatch.setattr(vs, "recover_papers", fail)
    monkeypatch.setattr(store, "startup", AsyncMock())
    monkeypatch.setattr(store, "shutdown", AsyncMock())
    monkeypatch.setattr(store, "search_indexes", AsyncMock())
    monkeypatch.setattr(main, "rebuild_context_index", AsyncMock())
    monkeypatch.setattr(main.digest_delivery, "register", Mock())
    monkeypatch.setattr(main.ingestion_loop.scheduler, "start", AsyncMock())
    monkeypatch.setattr(main.ingestion_loop.scheduler, "shutdown", Mock())
    async with main.lifespan(main.app):
        await asyncio.wait_for(failed.wait(), timeout=1)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://localhost") as client:
            assert (await client.get("/api/health")).status_code == 200
