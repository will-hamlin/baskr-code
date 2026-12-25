"""Postgres snapshots and erasure transactions for workspace portability."""
import asyncio
import json
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar

from ..config import get_config
from .db import get_pool, _build_pool

WORKSPACE_EXPORT_TABLES = (
    "context_items", "context_evidence", "tenant_source_criteria", "tenant_settings",
    "flagged_papers", "archive_papers", "paper_notes", "relevance_feedback",
    "training_log", "training_corpora", "screening_retry_queue", "backfill_seen",
    "backfill_runs", "digest_settings", "digest_windows", "tenant_metrics", "workspace_usage", "quota_deferred",
)


async def workspace_export_rows(tenant_id: str):
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
        tenant = await conn.fetchval(
            "SELECT json_build_object('id',id,'name',name,'kind',kind,'created_at',created_at,'quota_overrides',quota_overrides,'disclosure_acknowledged_at',disclosure_acknowledged_at)::text "
            "FROM tenants WHERE id=$1", tenant_id)
        if tenant:
            yield "workspace", tenant
        for table in WORKSPACE_EXPORT_TABLES:
            yield table, None
            if table == "training_corpora":
                async for row in conn.cursor(
                    "SELECT json_build_object('corpus_hash',c.corpus_hash,'content',c.content)::text AS data "
                    "FROM training_corpora c WHERE tenant_id=$1 OR EXISTS "
                    "(SELECT FROM training_log l WHERE l.tenant_id=$1 AND l.corpus_hash=c.corpus_hash)",
                    tenant_id, prefetch=1):
                    yield table, row["data"]
                continue
            if table == "digest_settings":
                async for row in conn.cursor(
                    "SELECT jsonb_build_object('revision',revision,'data',data - 'secret' - 'token_hash' - 'expires')::text AS data "
                    "FROM digest_settings WHERE tenant_id=$1", tenant_id, prefetch=1):
                    yield table, row["data"]
                continue
            query = (f"SELECT (to_jsonb(t) - 'pdf_local_path' - 'thumbnail_local_path')::text AS data "
                     f"FROM {table} t WHERE tenant_id=$1")
            async for row in conn.cursor(query, tenant_id, prefetch=1):
                yield table, row["data"]
        for name in ("references", "library"):
            yield name, None
            async for row in conn.cursor(
                "SELECT (to_jsonb(p) - 'pdf_local_path' - 'thumbnail_local_path')::text AS data "
                "FROM archive_papers p WHERE tenant_id=$1", tenant_id, prefetch=1):
                yield name, row["data"]
        yield "classification_batches", None
        async for row in conn.cursor(
            "SELECT submitted_at,model,payload FROM classification_batches WHERE payload IS NOT NULL "
            "AND ((payload->'tick'->'corpora') ? $1 OR EXISTS "
            "(SELECT FROM jsonb_each(payload->'mapping') m WHERE m.value->>1=$1))", tenant_id, prefetch=1):
            data = json.loads(row["payload"])
            ids = {v[0] for v in data["mapping"].values() if v[1] == tenant_id}
            yield "classification_batches", json.dumps({
                "submitted_at": row["submitted_at"].isoformat(), "model": row["model"],
                "corpus": data["tick"]["corpora"].get(tenant_id, []),
                "papers": [{"paper": p["paper"], "similarity": dict(p["interested"]).get(tenant_id),
                            "matches": [m for m in p["matched_context"] if m["tenant_id"] == tenant_id]}
                           for p in data["papers"] if p["paper"]["id"] in ids],
            })


async def disclosure_acknowledged(tenant_id: str) -> bool:
    pool = await get_pool()
    return bool(await pool.fetchval(
        "SELECT disclosure_acknowledged_at IS NOT NULL FROM tenants WHERE id=$1", tenant_id))


async def acknowledge_disclosure(tenant_id: str) -> None:
    pool = await get_pool()
    await pool.execute(
        "UPDATE tenants SET disclosure_acknowledged_at=COALESCE(disclosure_acknowledged_at,now()) "
        "WHERE id=$1", tenant_id)


async def begin_erasure(tenant_id, name):
    pool = await get_pool()
    return await pool.fetchval(
        "UPDATE tenants SET active=false,token_ref=NULL,erasure_pending=true "
        "WHERE id=$1 AND name=$2 RETURNING true", tenant_id, name)


async def workspace_writable(tenant_id):
    return bool(await (await get_pool()).fetchval(
        "SELECT active AND NOT erasure_pending FROM tenants WHERE id=$1", tenant_id))


async def pending_erasures():
    return await (await get_pool()).fetch("SELECT id FROM tenants WHERE erasure_pending")


def scrub_batch(payload, tenant):
    tick = payload["tick"]
    for key in ("corpora", "tenant_settings", "_corpus_fingerprints"):
        tick.get(key, {}).pop(tenant, None)
    if "_corpus_snapshotted" in tick:
        tick["_corpus_snapshotted"] = [x for x in tick["_corpus_snapshotted"] if x != tenant]
    payload["mapping"] = {k: v for k, v in payload["mapping"].items() if v[1] != tenant}
    papers = []
    for paper in payload["papers"]:
        paper["interested"] = [x for x in paper["interested"] if x[0] != tenant]
        if not paper["interested"]:
            continue
        paper["top_similarity"] = max(x[1] for x in paper["interested"])
        paper["matched_context"] = [x for x in paper["matched_context"] if x["tenant_id"] != tenant]
        paper["context_evidence"] = [x for x in paper.get("context_evidence", []) if x["item"]["tenant_id"] != tenant]
        papers.append(paper)
    payload["papers"] = papers


async def purge_durable_workspace(tenant_id):
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        if not await conn.fetchval("SELECT erasure_pending FROM tenants WHERE id=$1 FOR UPDATE", tenant_id):
            return
        async for batch in conn.cursor("SELECT id,payload FROM classification_batches WHERE payload IS NOT NULL FOR UPDATE", prefetch=1):
            payload = json.loads(batch["payload"])
            scrub_batch(payload, tenant_id)
            if payload["mapping"]:
                await conn.execute("UPDATE classification_batches SET payload=$2 WHERE id=$1", batch["id"], json.dumps(payload))
            else:
                await conn.execute("DELETE FROM classification_batches WHERE id=$1", batch["id"])
        if not get_config().erase_training_data_on_delete:
            await conn.execute("INSERT INTO anonymous_training_outcomes SELECT label,top_similarity,model "
                               "FROM training_log WHERE tenant_id=$1", tenant_id)
        # Preserve an identical snapshot still referenced by a surviving workspace.
        await conn.execute("UPDATE training_corpora c SET tenant_id=(SELECT min(l.tenant_id) FROM training_log l "
                           "WHERE l.corpus_hash=c.corpus_hash AND l.tenant_id<>$1) WHERE c.tenant_id=$1 AND EXISTS "
                           "(SELECT FROM training_log l WHERE l.corpus_hash=c.corpus_hash AND l.tenant_id<>$1)", tenant_id)
        for table in WORKSPACE_EXPORT_TABLES:
            await conn.execute(f"DELETE FROM {table} WHERE tenant_id=$1", tenant_id)
        if tenant_id == "default":
            await conn.execute("UPDATE tenants SET name='Deleted workspace',is_operator=false,"
                               "quota_overrides='{}',disclosure_acknowledged_at=NULL,erasure_pending=false WHERE id=$1", tenant_id)
        else:
            await conn.execute("DELETE FROM tenants WHERE id=$1", tenant_id)


# Use a separate pool so workers waiting for a fence never exhaust the data pool.
_fence_pool = None
_pool_init_lock = asyncio.Lock()
_fence_held = ContextVar("workspace_fence_held", default=False)


class FenceTimeout(TimeoutError):
    pass


@asynccontextmanager
async def work_fence(exclusive=False):
    global _fence_pool
    if _fence_held.get():
        if exclusive:
            raise RuntimeError("Cannot upgrade workspace fence")
        yield
        return
    async with AsyncExitStack() as stack:
        try:
            async with asyncio.timeout(5):
                if _fence_pool is None:
                    async with _pool_init_lock:
                        if _fence_pool is None:
                            _fence_pool = await _build_pool()
                conn = await stack.enter_async_context(_fence_pool.acquire())
                await stack.enter_async_context(conn.transaction())
                lock = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
                await conn.execute(f"SELECT {lock}(836704191)")
        except TimeoutError as exc:
            raise FenceTimeout("Workspace maintenance lock timed out") from exc
        token = _fence_held.set(True)
        try:
            yield
        finally:
            _fence_held.reset(token)


async def erasure_counts(tenant_id):
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
        return {table: await conn.fetchval(f"SELECT count(*) FROM {table} WHERE tenant_id=$1", tenant_id)
                for table in WORKSPACE_EXPORT_TABLES}


async def erasure_requested(tenant_id):
    return bool(await (await get_pool()).fetchval(
        "SELECT erasure_pending FROM tenants WHERE id=$1", tenant_id))


async def close_fence_pool():
    global _fence_pool
    if _fence_pool is not None:
        await _fence_pool.close()
        _fence_pool = None
