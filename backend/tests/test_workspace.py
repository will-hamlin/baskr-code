import asyncio
import io
import json
from zipfile import ZipFile

import httpx
import pytest

from app.auth import resolve_tenant
from app.config import get_config
from app.main import app
from app.models import ContextItem, FlaggedPaper, Source, Label
from app.storage import db, store, redis_client, workspace_db
from app.workspace_data import instance


def test_instance_public_field_allowlist(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "must-never-appear")
    monkeypatch.setenv("EMBEDDING_PROVIDER", "ollama")
    get_config.cache_clear()
    try:
        data = instance()
        assert data["embedding_provider"] == "ollama"
        assert set(data) == {"privacy_url", "terms_url", "operator_name", "operator_contact",
                             "source_url", "version", "commit", "embedding_provider",
                             "classification_provider", "classification_model", "local_mode",
                             "server_name", "protocol_version"}
        assert "must-never-appear" not in json.dumps(data)
    finally:
        get_config.cache_clear()


def batch_payload():
    owners = ["lab-a", "lab-b"]
    contexts = {t: [{"tenant_id": t, "text": t + " private"}] for t in owners}
    return {"tick": {"corpora": contexts, "tenant_settings": {t: {} for t in owners}},
            "papers": [{"paper": {"id": "same"}, "interested": [[t, 0.5] for t in owners],
                        "matched_context": [contexts[t][0] for t in owners],
                        "context_evidence": [{"item": contexts[t][0]} for t in owners]}],
            "mapping": {"p0": ["same", owners[0]], "p1": ["same", owners[1]]}}


def test_scrub_nested_snapshot_is_idempotent():
    payload = batch_payload()
    workspace_db.scrub_batch(payload, "lab-a")
    assert "lab-a" not in json.dumps(payload)
    assert "lab-b private" in json.dumps(payload)
    kept = json.dumps(payload)
    workspace_db.scrub_batch(payload, "lab-a")
    assert json.dumps(payload) == kept


@pytest.mark.integration
@pytest.mark.parametrize("erase", [True, False])
async def test_export_and_erase_real_stores(durable_db, redis_stack, monkeypatch, erase):
    monkeypatch.setattr(get_config(), "erase_training_data_on_delete", erase)
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock
    from app import vector_store
    from app.models import TenantSettings
    from app.pipeline import ingestion_loop

    vector = [1.0] + [0.0] * (get_config().embedding_dims - 1)
    monkeypatch.setattr(vector_store, "embed", AsyncMock(return_value=vector))
    monkeypatch.setattr(vector_store, "embed_batch", AsyncMock(side_effect=lambda texts: [vector] * len(texts)))
    for t in ("lab-a", "lab-b"):
        item = ContextItem(tenant_id=t, text=t + " private")
        await db.add_context(item)
        paper = FlaggedPaper(id="same", title="paper", abstract="shared abstract", label=Label.ANSWERS, reason=t + " private",
                             tenant_id=t, source=Source.ARXIV)
        await db.save_flagged(paper)
        await db.save_to_archive(t, paper.id)
        await db.ensure_corpus_snapshot(t, t, t + " private")
        await db.log_classification(paper, t, paper.label, paper.reason, discarded=False,
                                    top_similarity=0.5, corpus_hash=t, model="model")
        await db.save_digest_state(t, 0, {"address": t, "secret": "secret-test", "token_hash": "hash-test"})
        await db.put_context_evidence(t, item.id, paper.id, "supports", t, None)
        await db.put_relevance_feedback(t, paper.id, "relevant", t)
        await db.put_paper_note(t, paper.id, t)
        await db.put_source_criteria(t, {"pubmed": [t]})
        await db.put_tenant_settings(t, TenantSettings())
        await db.enqueue_failed_pair(paper, t, "classification")
        await db.mark_backfill_seen(paper.id, t)
        await db.put_backfill_run(t, "run", {"status": "complete"})
        await db.incr_tenant_metric(t, "classified")
        await db.workspace_quota(t, "searches", 1)
        await db.defer_workspace_paper(t, paper)
        assert await db.claim_digest(t, datetime.now(UTC), 1)
        await vector_store.upsert_paper(paper)
    await vector_store.build_context_index(await db.list_all_context())
    await db.mark_seen("shared")
    await db.record_batch("job", "model", batch_payload())
    monkeypatch.setitem(app.dependency_overrides, resolve_tenant, lambda: "lab-a")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
        response = await c.get("/api/workspace/export")
        assert response.status_code == 200
        with ZipFile(io.BytesIO(response.content)) as archive:
            assert {t + ".json" for t in workspace_db.WORKSPACE_EXPORT_TABLES} <= set(archive.namelist())
            for table in workspace_db.WORKSPACE_EXPORT_TABLES:
                assert json.loads(archive.read(table + ".json")), table
            body = b"".join(archive.read(name) for name in archive.namelist())
            assert b"lab-a private" in body
            for excluded in (b"lab-b", b"secret-test", b"hash-test"):
                assert excluded not in body
    started, release = asyncio.Event(), asyncio.Event()
    async def paused_tick():
        started.set()
        await release.wait()
        assert await store.erasure_requested("lab-a")
        return {}
    monkeypatch.setattr(ingestion_loop, "_run_tick", paused_tick)
    tick = asyncio.create_task(ingestion_loop.run_once())
    await asyncio.wait_for(started.wait(), 5)
    try:
        assert await store.begin_erasure("lab-a", "lab-a")
        assert not (await store.get_tenant("lab-a")).active
        purge = asyncio.create_task(store.finish_erasure("lab-a"))
        await asyncio.sleep(0.05)
        assert not purge.done()
    finally:
        release.set()
        await tick
    await asyncio.wait_for(purge, 10)
    await store.finish_erasure("lab-a")
    for table in workspace_db.WORKSPACE_EXPORT_TABLES:
        assert not await durable_db.fetchval(f"SELECT count(*) FROM {table} WHERE tenant_id='lab-a'")
        assert await durable_db.fetchval(f"SELECT count(*) FROM {table} WHERE tenant_id='lab-b'")
    assert await db.get_flagged("lab-b", "same")
    assert (await db.list_context("lab-b"))[0].text == "lab-b private"
    assert await db.is_seen("shared")
    for search in (vector_store.search_context, vector_store.search_papers):
        assert not await search(vector, tenant_id="lab-a")
        assert await search(vector, tenant_id="lab-b")
    payload = (await db.pending_batches())[0]["payload"]
    assert "lab-a" not in json.dumps(payload)
    assert "lab-b private" in json.dumps(payload)
    outcomes = [dict(x) for x in await durable_db.fetch("SELECT * FROM anonymous_training_outcomes")]
    assert outcomes == ([] if erase else [{"label": "ANSWERS", "similarity": 0.5, "model": "model"}])

@pytest.mark.parametrize("erase", [True, False])
async def test_workspace_account_isolation(fake_db, fake_redis, monkeypatch, erase):
    from app.auth import hash_token
    from app.models import Tenant
    monkeypatch.setattr(get_config(), "erase_training_data_on_delete", erase)
    monkeypatch.setattr(get_config(), "auth_disabled", False)
    for t in ("lab-a", "lab-b"):
        await fake_db.create_tenant(Tenant(id=t, name=t, token_ref=hash_token(t)))
        await fake_db.add_context(ContextItem(tenant_id=t, text=t + " private"))
        paper = FlaggedPaper(id="same", title="Same paper", source=Source.ARXIV, label=Label.ANSWERS,
                             reason=t + " private", tenant_id=t)
        await fake_db.save_flagged(paper)
        await fake_db.save_to_archive(t, paper.id)
        await fake_db.ensure_corpus_snapshot(t, t, t + " private")
        await fake_db.log_classification(paper, t, paper.label, paper.reason, discarded=False,
                                         top_similarity=0.5, corpus_hash=t, model="example")
        for prefix in ("ctxvec", "papervec"):
            await fake_redis.hset(f"baskr:{prefix}:{t}", mapping={"tenant_id": t})
    await fake_db.record_batch("job", "model", batch_payload())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost",
                                 headers={"Authorization": "Bearer lab-a"}) as client:
        response = await client.get("/api/workspace/export?tenant_id=lab-b")
        with ZipFile(io.BytesIO(response.content)) as archive:
            assert json.loads(archive.read("references.json"))[0]["title"] == "Same paper"
            assert set(workspace_db.WORKSPACE_EXPORT_TABLES) <= {p.split(".")[0] for p in archive.namelist()}
            assert b"lab-b" not in b"".join(archive.read(p) for p in archive.namelist())
        assert (await client.post("/api/workspace/delete", json={"name": "lab-b"})).status_code == 409
        assert (await client.post("/api/workspace/delete", json={"name": "lab-a"})).status_code == 200
        assert (await client.get("/api/workspace/export")).status_code == 401
    await store.finish_erasure("lab-a")
    assert fake_db.anonymous == ([] if erase else [("ANSWERS", 0.5, "example")])
    assert fake_db.corpora_snapshots == {"lab-b": ("lab-b", "lab-b private")}
    assert "lab-a" not in json.dumps((await fake_db.pending_batches())[0]["payload"])
    assert (await fake_db.list_context("lab-b"))[0].text == "lab-b private"
    assert await fake_db.get_flagged("lab-b", "same")
    for prefix in ("ctxvec", "papervec"):
        assert not await fake_redis.exists(f"baskr:{prefix}:lab-a")
        assert await fake_redis.exists(f"baskr:{prefix}:lab-b")

async def test_request_parsing_auth_and_reads_never_enter_fence(fake_db, monkeypatch):
    def unexpected(**kwargs):
        pytest.fail("request acquired a workspace fence")

    monkeypatch.setattr(store, "work_fence", unexpected)
    monkeypatch.setattr(get_config(), "auth_disabled", False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        assert (await client.post("/api/workspace/disclosure")).status_code == 401
        entered, release = asyncio.Event(), asyncio.Event()

        async def body():
            yield b'{"text":'
            entered.set()
            await release.wait()
            yield b'"test"}'

        request = asyncio.create_task(client.post("/api/context/text", content=body(),
                                                  headers={"Content-Type": "application/json"}))
        try:
            await asyncio.wait_for(entered.wait(), 2)
        finally:
            release.set()
        assert (await request).status_code == 401
        monkeypatch.setitem(app.dependency_overrides, resolve_tenant, lambda: "default")
        assert (await client.get("/api/context")).status_code == 200
        assert (await client.post("/api/unknown")).status_code == 404


async def test_stale_auth_cannot_write_or_start_tick(fake_db, monkeypatch):
    from app.models import Tenant
    from app.pipeline import ingestion_loop

    await store.create_tenant(Tenant(id="lab-a", name="lab-a"))
    monkeypatch.setitem(app.dependency_overrides, resolve_tenant, lambda: "lab-a")
    assert await store.begin_erasure("lab-a", "lab-a")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        assert (await client.post("/api/workspace/disclosure")).status_code == 401
    assert not await store.disclosure_acknowledged("lab-a")
    assert await asyncio.wait_for(ingestion_loop.run_once(), 2) == {}

@pytest.mark.integration
async def test_purge_drains_inflight_http_write(durable_db, redis_stack, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    acknowledge = store.acknowledge_disclosure

    async def paused_acknowledge(tenant_id):
        entered.set()
        await release.wait()
        await acknowledge(tenant_id)

    monkeypatch.setattr(store, "acknowledge_disclosure", paused_acknowledge)
    monkeypatch.setitem(app.dependency_overrides, resolve_tenant, lambda: "lab-a")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        write = asyncio.create_task(client.post("/api/workspace/disclosure"))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            assert await store.begin_erasure("lab-a", "lab-a")
            purge = asyncio.create_task(store.finish_erasure("lab-a"))
            done, _ = await asyncio.wait({purge}, timeout=0.1)
            assert not done
        finally:
            release.set()
            response = await write
        assert response.status_code == 200
        await asyncio.wait_for(purge, 5)
        assert (await client.post("/api/workspace/disclosure")).status_code == 401
        assert await store.get_tenant("lab-a") is None
