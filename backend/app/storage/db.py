"""
Postgres (Supabase) durable storage layer — the system of record.

Owns everything the user would be upset to lose: settings, research context,
the flagged review feed, the saved archive, and the dedup guard. Redis
(``redis_client``) is now a rebuildable working layer (vector indexes, embedding
cache, metrics) and may be wiped without data loss — the context vector index is
reconstructed from this store at boot.

Connection:
  - asyncpg pool pointed at DATABASE_URL (Supabase connection string)
  - TLS is required for any non-local host (Supabase mandates it)

Column sets mirror the pydantic models in ``app.models``; callers use the same
function names they used against Redis, so the pipeline and API stay agnostic to
which store backs a given entity.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from contextvars import ContextVar
import json
import logging
import ssl
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import asyncpg

from ..config import get_config
from ..models import (
    DEFAULT_TENANT_ID,
    ContextItem,
    ContextType,
    FlaggedPaper,
    Label,
    Paper,
    Settings,
    Tenant,
    TenantSettings,
    paper_key,
)

logger = logging.getLogger("baskr.db")

_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "db" / "schema.sql"

# Paper columns in a fixed order, so the INSERT column list and the parameter
# tuple can't drift apart. Mirrors FlaggedPaper (Paper + classification fields);
# keep in sync with app.models.Paper / FlaggedPaper. tenant_id is part of the
# composite key (id, tenant_id) — the same paper flagged for N tenants is N rows.
_PAPER_COLUMNS = (
    "id",
    "tenant_id",
    "title",
    "abstract",
    "language",
    "abstract_synthetic",
    "authors",
    "source",
    "doi",
    "published_at",
    "url",
    "pdf_url",
    "pdf_local_path",
    "thumbnail_local_path",
    "label",
    "reason",
    "keyword",
    "top_similarity",
    "breakthrough_potential",
    "flagged_at",
    "reviewed",
    "dismissed",
    "matched_context",
)


async def enqueue_failed_pair(paper: Paper, tenant_id: str, stage: str) -> None:
    if stage not in ("classification", "finalization"):
        raise ValueError("Unknown failure stage")
    pool = await get_pool()
    await pool.execute(
        "INSERT INTO screening_retry_queue (paper_id, tenant_id, paper, failure_stage) "
        "VALUES ($1, $2, $3::jsonb, $4) ON CONFLICT (paper_id, tenant_id) DO UPDATE SET "
        "paper = EXCLUDED.paper, failure_stage = EXCLUDED.failure_stage, "
        "occurrences = screening_retry_queue.occurrences + 1, updated_at = now()",
        paper.id, tenant_id, paper.model_dump_json(), stage,
    )


async def list_failed_pairs(tenant_id: str, limit: int = 100) -> list[dict]:
    pool = await get_pool()
    rows = await pool.fetch("SELECT * FROM screening_retry_queue WHERE tenant_id = $1 "
                            "ORDER BY created_at, paper_id LIMIT $2", tenant_id, max(1, min(limit, 1000)))
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Connection pool singleton
# ---------------------------------------------------------------------------

_pool: asyncpg.Pool | None = None


def _is_local(dsn: str) -> bool:
    return any(host in dsn for host in ("localhost", "127.0.0.1", "::1"))


def _ssl_param(dsn: str) -> ssl.SSLContext | None:
    """Build the asyncpg ``ssl`` argument from ``config.database_ssl``.

    Local Postgres never uses TLS. For remote hosts the default is ``require``
    (encrypt but skip certificate verification) because Supabase's connection
    pooler presents a self-signed cert that full verification rejects. Harden to
    ``verify-full``/``verify-ca`` — optionally pinning ``database_ca_cert`` — when
    the endpoint has a verifiable chain.
    """
    cfg = get_config()
    mode = (cfg.database_ssl or "require").strip().lower()
    if mode == "disable" or _is_local(dsn):
        return None
    if mode in ("verify-full", "verify-ca"):
        ctx = ssl.create_default_context(cafile=cfg.database_ca_cert or None)
        if mode == "verify-ca":
            ctx.check_hostname = False
        return ctx
    # "require" (default): encrypt, but don't verify the server cert.
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


async def _build_pool() -> asyncpg.Pool:
    # Strip whitespace: a value pasted into a host's env-var UI often picks up a
    # trailing newline or surrounding spaces, which would otherwise reach asyncpg
    # as a malformed DSN ("scheme ... got ''"). Also strip a single layer of
    # wrapping quotes from the same paste hazard.
    dsn = (get_config().database_url or "").strip()
    if (dsn.startswith('"') and dsn.endswith('"')) or (
        dsn.startswith("'") and dsn.endswith("'")
    ):
        dsn = dsn[1:-1].strip()

    if not dsn:
        raise RuntimeError(
            "DATABASE_URL is not set (or is blank/whitespace) — the durable "
            "Postgres store is required. Set it to a postgresql:// connection "
            "string in the deployment environment. See .env.example."
        )
    if not dsn.startswith(("postgresql://", "postgres://")):
        raise RuntimeError("DATABASE_URL is malformed: expected a postgresql:// URL")
    # min_size 0 so the app still boots if Postgres is briefly unreachable; the
    # pool fills lazily. max_size is modest — this is a single-user workload.
    return await asyncpg.create_pool(
        dsn=dsn,
        ssl=_ssl_param(dsn),
        min_size=0,
        max_size=10,
        command_timeout=30,
    )


_batch_connection = ContextVar('batch_connection', default=None)


async def get_pool() -> asyncpg.Pool:
    """Return the process-wide asyncpg pool (lazily created)."""
    global _pool
    if (connection := _batch_connection.get()) is not None:
        return connection
    if _pool is None:
        _pool = await _build_pool()
    return _pool


def set_pool(pool: asyncpg.Pool | None) -> None:
    """Override the singleton (used by tests to inject a pool)."""
    global _pool
    _pool = pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        try:
            await _pool.close()
        except Exception:  # noqa: BLE001 — closing must never raise
            pass
        _pool = None


async def ping() -> bool:
    """Liveness probe for the durable store."""
    try:
        pool = await get_pool()
        return bool(await pool.fetchval("SELECT 1"))
    except Exception:  # noqa: BLE001
        logger.warning("postgres ping failed")
        return False


async def init_db() -> None:
    """Create tables if absent. Idempotent — safe to run on every boot."""
    schema = _SCHEMA_PATH.read_text(encoding="utf-8")
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(schema)
        # Walk the primary key once. Commit each page so an interrupted boot
        # retains its progress, and pipeline writes to avoid per-row latency.
        after = None
        while True:
            query = "SELECT tenant_id, paper_id, title, doi FROM training_log WHERE dedup_key IS NULL"
            if after is not None:
                query += " AND (paper_id, tenant_id) > ($1, $2)"
            rows = await conn.fetch(query + " ORDER BY paper_id, tenant_id LIMIT 1000", *(after or ()))
            if not rows:
                break
            await conn.executemany(
                "UPDATE training_log SET dedup_key=$3 WHERE tenant_id=$1 AND paper_id=$2 AND dedup_key IS NULL",
                [(r["tenant_id"], r["paper_id"], paper_key(r["title"], r["doi"])) for r in rows],
            )
            after = (rows[-1]["paper_id"], rows[-1]["tenant_id"])
    logger.info("durable schema ensured")


# ---------------------------------------------------------------------------
# Row <-> model helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _paper_values(paper: FlaggedPaper) -> list[Any]:
    """Ordered parameter tuple matching ``_PAPER_COLUMNS``."""
    return [
        paper.id,
        paper.tenant_id,
        paper.title,
        paper.abstract,
        paper.language,
        paper.abstract_synthetic,
        json.dumps(paper.authors),
        paper.source.value,
        paper.doi,
        paper.published_at,
        paper.url,
        paper.pdf_url,
        paper.pdf_local_path,
        paper.thumbnail_local_path,
        paper.label.value,
        paper.reason,
        paper.keyword,
        paper.top_similarity,
        paper.breakthrough_potential,
        paper.flagged_at,
        paper.reviewed,
        paper.dismissed,
        json.dumps([m.model_dump(mode="json") for m in paper.matched_context]),
    ]


def _row_to_paper(row: asyncpg.Record) -> FlaggedPaper:
    authors = row["authors"]
    if isinstance(authors, str):  # jsonb comes back as text unless a codec is set
        authors = json.loads(authors)
    return FlaggedPaper(
        id=row["id"],
        tenant_id=row["tenant_id"],
        title=row["title"],
        abstract=row["abstract"],
        language=row["language"],
        abstract_synthetic=row["abstract_synthetic"],
        authors=authors or [],
        source=row["source"],
        doi=row["doi"],
        published_at=row["published_at"],
        url=row["url"],
        pdf_url=row["pdf_url"],
        pdf_local_path=row["pdf_local_path"],
        thumbnail_local_path=row["thumbnail_local_path"],
        label=row["label"],
        reason=row["reason"],
        keyword=row["keyword"],
        top_similarity=row["top_similarity"],
        breakthrough_potential=row["breakthrough_potential"],
        flagged_at=row["flagged_at"],
        reviewed=row["reviewed"],
        dismissed=row["dismissed"],
        saved_at=row.get("archived_at"),
        matched_context=json.loads(row["matched_context"]) if isinstance(row["matched_context"], str) else row["matched_context"],
    )


def _row_to_context(row: asyncpg.Record) -> ContextItem:
    return ContextItem(
        id=row["id"],
        tenant_id=row["tenant_id"],
        type=row["type"],
        text=row["text"],
        embedding_key=row["embedding_key"],
        auto_generated=row["auto_generated"],
        created_at=row["created_at"],
    )


def _insert_paper_sql(table: str, extra_cols: tuple[str, ...] = ()) -> str:
    cols = list(_PAPER_COLUMNS) + list(extra_cols)
    placeholders = ", ".join(f"${i + 1}" for i in range(len(cols)))
    # The row is keyed by (id, tenant_id); never overwrite the key columns.
    key_cols = {"id", "tenant_id"}
    if table == "flagged_papers":
        key_cols.update(("dismissed", "reviewed"))
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols if c not in key_cols)
    return (
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders}) "
        f"ON CONFLICT (id, tenant_id) DO UPDATE SET {updates}"
    )


def _row_to_tenant(row: asyncpg.Record) -> Tenant:
    return Tenant(
        id=row["id"],
        active=row["active"],
        is_operator=row["is_operator"],
        kind=row["kind"],
        name=row["name"],
        token_ref=row["token_ref"],
        created_at=row["created_at"],
    )


# ---------------------------------------------------------------------------
# Dedup guard (mirrors the Redis Set: membership only)
# ---------------------------------------------------------------------------


async def is_seen(dedup_key: str) -> bool:
    """True if this paper identity was already ingested in a prior tick."""
    pool = await get_pool()
    row = await pool.fetchval("SELECT 1 FROM seen_dois WHERE dedup_key = $1", dedup_key)
    return row is not None


async def mark_seen(dedup_key: str) -> bool:
    """Record a paper identity. Returns True if newly added, False if duplicate."""
    pool = await get_pool()
    result = await pool.fetchval(
        "INSERT INTO seen_dois (dedup_key) VALUES ($1) "
        "ON CONFLICT (dedup_key) DO NOTHING RETURNING dedup_key",
        dedup_key,
    )
    return result is not None


async def unmark_seen(dedup_key: str) -> None:
    """Remove a paper identity so a transiently-failed paper retries next tick."""
    try:
        pool = await get_pool()
        await pool.execute("DELETE FROM seen_dois WHERE dedup_key = $1", dedup_key)
    except Exception:  # noqa: BLE001 — best-effort; staying marked is safe
        logger.warning("failed to unmark dedup key %s", dedup_key, exc_info=True)


async def count_seen() -> int:
    """Number of distinct paper identities in the dedup guard (dashboard stat)."""
    pool = await get_pool()
    return int(await pool.fetchval("SELECT count(*) FROM seen_dois"))


async def prune_seen(retention_days: int) -> int:
    """Age out dedup-guard rows older than ``retention_days``. Returns count.

    A paper re-served by a source after the window would re-screen; the window
    should comfortably exceed any source's realistic re-serve horizon.
    """
    if retention_days <= 0:
        return 0
    cutoff = _now() - timedelta(days=retention_days)
    pool = await get_pool()
    result = await pool.execute("DELETE FROM seen_dois WHERE first_seen < $1", cutoff)
    return int(result.split()[-1]) if result else 0


# ---------------------------------------------------------------------------
# Backfill guard — PER-TENANT claims (Step 5). Backfill screens against one
# tenant's context, so its dedup must be per (identity, tenant); the global
# seen_dois guard stays untouched by backfill.
# ---------------------------------------------------------------------------


async def mark_backfill_seen(dedup_key: str, tenant_id: str) -> bool:
    """Claim a paper identity for one tenant's backfill. False if already claimed."""
    pool = await get_pool()
    result = await pool.fetchval(
        "INSERT INTO backfill_seen (dedup_key, tenant_id) VALUES ($1, $2) "
        "ON CONFLICT (dedup_key, tenant_id) DO NOTHING RETURNING dedup_key",
        dedup_key,
        tenant_id,
    )
    return result is not None


async def unmark_backfill_seen(dedup_key: str, tenant_id: str) -> None:
    """Release a claim so a transiently-failed candidate can retry later."""
    try:
        pool = await get_pool()
        await pool.execute(
            "DELETE FROM backfill_seen WHERE dedup_key = $1 AND tenant_id = $2",
            dedup_key,
            tenant_id,
        )
    except Exception:  # noqa: BLE001 — best-effort; staying claimed is safe
        logger.warning(
            "failed to unmark backfill key %s for %s", dedup_key, tenant_id,
            exc_info=True,
        )


async def prune_backfill_seen(retention_days: int) -> int:
    """Age out backfill claims older than ``retention_days``. Returns count."""
    if retention_days <= 0:
        return 0
    cutoff = _now() - timedelta(days=retention_days)
    pool = await get_pool()
    result = await pool.execute(
        "DELETE FROM backfill_seen WHERE first_seen < $1", cutoff
    )
    return int(result.split()[-1]) if result else 0


# ---------------------------------------------------------------------------
# Flagged papers (dashboard feed)
# ---------------------------------------------------------------------------


async def save_flagged(paper: FlaggedPaper) -> None:
    pool = await get_pool()
    await pool.execute(_insert_paper_sql("flagged_papers"), *_paper_values(paper))


async def get_flagged(tenant_id: str, paper_id: str) -> FlaggedPaper | None:
    pool = await get_pool()
    row = await pool.fetchrow(
        "SELECT * FROM flagged_papers WHERE id = $1 AND tenant_id = $2",
        paper_id,
        tenant_id,
    )
    return _row_to_paper(row) if row else None


_FLAGGED_ORDER = {
    # Newest first — the default feed.
    "recent": "flagged_at DESC",
    # Discovery feed: highest breakthrough_potential first, recency as tiebreak.
    # NULLS LAST so pre-scoring rows never crowd out scored ones.
    "discovery": "breakthrough_potential DESC NULLS LAST, flagged_at DESC",
}


async def list_flagged(
    tenant_id: str, offset: int = 0, limit: int = 20,
    include_dismissed: bool = False, sort: str = "recent",
) -> list[FlaggedPaper]:
    """A page of one tenant's flagged feed (dismissed rows hidden by default —
    the user already rejected them). ``sort`` is 'recent' (newest first) or
    'discovery' (highest breakthrough_potential first)."""
    order = _FLAGGED_ORDER.get(sort, _FLAGGED_ORDER["recent"])
    pool = await get_pool()
    rows = await pool.fetch(
        "SELECT * FROM flagged_papers WHERE tenant_id = $1 "
        "AND (NOT dismissed OR $4) "
        f"ORDER BY {order} OFFSET $2 LIMIT $3",
        tenant_id,
        offset,
        limit,
        include_dismissed,
    )
    return [_row_to_paper(r) for r in rows]


async def count_flagged(tenant_id: str, include_dismissed: bool = False) -> int:
    pool = await get_pool()
    return int(
        await pool.fetchval(
            "SELECT count(*) FROM flagged_papers "
            "WHERE tenant_id = $1 AND (NOT dismissed OR $2)",
            tenant_id,
            include_dismissed,
        )
    )


async def dismiss_flagged(tenant_id: str, paper_id: str) -> bool:
    """Mark a tenant's flagged paper dismissed. False if the row doesn't exist."""
    pool = await get_pool()
    result = await pool.fetchval(
        "UPDATE flagged_papers SET dismissed = true, dismissed_at = $3 "
        "WHERE id = $1 AND tenant_id = $2 RETURNING id",
        paper_id,
        tenant_id,
        _now(),
    )
    return result is not None


async def mark_reviewed(tenant_id: str, paper_id: str, reviewed: bool = True) -> None:
    pool = await get_pool()
    await pool.execute(
        "UPDATE flagged_papers SET reviewed = $3 WHERE id = $1 AND tenant_id = $2",
        paper_id,
        tenant_id,
        reviewed,
    )


async def delete_flagged(tenant_id: str, paper_ids: list[str]) -> list[str]:
    """Delete these feed rows. Returns the ids that are not archived, whose
    papers-index entries the caller can drop; archived papers stay searchable."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "DELETE FROM flagged_papers WHERE tenant_id = $1 AND id = ANY($2::text[])",
                tenant_id, paper_ids)
            archived = await conn.fetch(
                "SELECT id FROM archive_papers WHERE tenant_id = $1 AND id = ANY($2::text[])",
                tenant_id, paper_ids)
    kept = {row["id"] for row in archived}
    return [paper_id for paper_id in paper_ids if paper_id not in kept]


async def prune_flagged(max_per_tenant: int) -> list[tuple[str, str, bool]]:
    """Ring-buffer the flagged feed: keep each tenant's newest ``max_per_tenant``
    rows, delete the rest (reviewed or not — the feed is a working queue; the
    archive, which is never pruned, holds anything worth keeping).

    Returns the deleted ``(paper_id, tenant_id, archived)`` triples so the caller
    can drop the matching papers-index vector entries — skipping the archived
    pairs, which must stay searchable via POST /api/search.
    """
    if max_per_tenant <= 0:
        return []
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            rows = await conn.fetch(
                "DELETE FROM flagged_papers WHERE (id, tenant_id) IN ("
                "  SELECT id, tenant_id FROM ("
                "    SELECT id, tenant_id, row_number() OVER ("
                "      PARTITION BY tenant_id ORDER BY flagged_at DESC, id"
                "    ) AS rn FROM flagged_papers"
                "  ) ranked WHERE rn > $1"
                ") RETURNING id, tenant_id",
                max_per_tenant,
            )
            if not rows:
                return []
            pairs = [(r["id"], r["tenant_id"]) for r in rows]
            archived = await conn.fetch(
                "SELECT id, tenant_id FROM archive_papers "
                "WHERE (id, tenant_id) IN (SELECT * FROM unnest($1::text[], $2::text[]))",
                [p for p, _t in pairs],
                [t for _p, t in pairs],
            )
    archived_set = {(r["id"], r["tenant_id"]) for r in archived}
    return [(p, t, (p, t) in archived_set) for p, t in pairs]


# ---------------------------------------------------------------------------
# Archive (saved papers) — a snapshot copy, kept separate from the feed
# ---------------------------------------------------------------------------


async def save_to_archive(tenant_id: str, paper_id: str) -> bool:
    """Snapshot a tenant's flagged paper into its archive. False if absent."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            # The lock makes a concurrent delete of this row wait, so that it
            # sees the archive copy and keeps the paper searchable.
            row = await conn.fetchrow(
                "SELECT * FROM flagged_papers WHERE id = $1 AND tenant_id = $2 FOR UPDATE",
                paper_id,
                tenant_id,
            )
            if not row:
                return False
            paper = _row_to_paper(row)
            await conn.execute(
                _insert_paper_sql("archive_papers", extra_cols=("archived_at",)),
                *_paper_values(paper),
                _now(),
            )
    return True


async def get_archived(tenant_id: str, paper_id: str) -> FlaggedPaper | None:
    pool = await get_pool()
    row = await pool.fetchrow(
        "SELECT * FROM archive_papers WHERE id = $1 AND tenant_id = $2",
        paper_id,
        tenant_id,
    )
    return _row_to_paper(row) if row else None


async def search_paper_ids(tenant_id: str, after: str, limit: int) -> list[str]:
    """Page just the durable keys when checking the working index for gaps."""
    pool = await get_pool()
    rows = await pool.fetch(
        """(SELECT id FROM flagged_papers WHERE tenant_id=$1 AND id>$2 ORDER BY id LIMIT $3)
           UNION
           (SELECT id FROM archive_papers WHERE tenant_id=$1 AND id>$2 ORDER BY id LIMIT $3)
           ORDER BY id LIMIT $3""",
        tenant_id, after, limit,
    )
    return [row["id"] for row in rows]


async def list_archive(tenant_id: str) -> list[FlaggedPaper]:
    pool = await get_pool()
    rows = await pool.fetch(
        "SELECT * FROM archive_papers WHERE tenant_id = $1 ORDER BY flagged_at DESC",
        tenant_id,
    )
    return [_row_to_paper(r) for r in rows]


# ---------------------------------------------------------------------------
# Context items
# ---------------------------------------------------------------------------


async def add_context(item: ContextItem) -> None:
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        await lock_context_capacity(conn, item.tenant_id)
        await _write_context(conn, item)
        await check_context_capacity(conn, item.tenant_id)


async def replace_auto_context(tenant_id, items):
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        await lock_context_capacity(conn, tenant_id)
        await conn.execute("DELETE FROM context_items WHERE tenant_id=$1 AND auto_generated", tenant_id)
        for item in items:
            await _write_context(conn, item)
        await check_context_capacity(conn, tenant_id)


async def _write_context(conn, item):
    await conn.execute(
        "INSERT INTO context_items "
        "(id, tenant_id, type, text, embedding_key, auto_generated, created_at) "
        "VALUES ($1, $2, $3, $4, $5, $6, $7) "
        "ON CONFLICT (id) DO UPDATE SET "
        "tenant_id = EXCLUDED.tenant_id, type = EXCLUDED.type, text = EXCLUDED.text, "
        "embedding_key = EXCLUDED.embedding_key, "
        "auto_generated = EXCLUDED.auto_generated",
        item.id,
        item.tenant_id,
        item.type.value,
        item.text,
        item.embedding_key,
        item.auto_generated,
        item.created_at,
    )


async def list_context(tenant_id: str) -> list[ContextItem]:
    """One tenant's context items, in insertion order."""
    pool = await get_pool()
    rows = await pool.fetch(
        "SELECT * FROM context_items WHERE tenant_id = $1 ORDER BY seq", tenant_id
    )
    return [_row_to_context(r) for r in rows]


async def list_all_context() -> list[ContextItem]:
    """EVERY tenant's context items, in insertion order.

    Feeds the shared context vector index rebuild (each item carries its
    tenant_id, which becomes the entry's TAG). API reads stay tenant-scoped via
    :func:`list_context` — this cross-tenant read exists only for the index.
    """
    pool = await get_pool()
    rows = await pool.fetch("SELECT c.* FROM context_items c JOIN tenants t ON t.id = c.tenant_id WHERE t.active ORDER BY c.seq")
    return [_row_to_context(r) for r in rows]


async def get_context(tenant_id: str, item_id: str) -> ContextItem | None:
    pool = await get_pool()
    row = await pool.fetchrow(
        "SELECT * FROM context_items WHERE id = $1 AND tenant_id = $2",
        item_id,
        tenant_id,
    )
    return _row_to_context(row) if row else None


async def delete_context(tenant_id: str, item_id: str) -> bool:
    pool = await get_pool()
    result = await pool.execute(
        "DELETE FROM context_items WHERE id = $1 AND tenant_id = $2",
        item_id,
        tenant_id,
    )
    return result.split()[-1] != "0" if result else False


async def delete_auto_context(tenant_id: str) -> int:
    """Delete a tenant's auto-generated context items (the question surface).

    Returns the number removed. Used before writing a fresh set so the
    machine-made items stay bounded, never touching user-authored context.
    """
    pool = await get_pool()
    result = await pool.execute(
        "DELETE FROM context_items WHERE tenant_id = $1 AND auto_generated = true",
        tenant_id,
    )
    return int(result.split()[-1]) if result else 0


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def _default_settings() -> Settings:
    cfg = get_config()
    return Settings(
        sources_enabled=cfg.sources_enabled,
        source_options={"arxiv": cfg.arxiv_categories, "pubmed": [cfg.pubmed_query]},
        vector_threshold=cfg.vector_threshold,
        title_gate_threshold=cfg.title_gate_threshold,
        poll_interval_seconds=cfg.poll_interval_seconds,
    )


async def get_settings() -> Settings:
    """Load user settings, seeding from env config on first access."""
    pool = await get_pool()
    raw = await pool.fetchval("SELECT data FROM settings WHERE id = true")
    if raw is None:
        settings = _default_settings()
        await put_settings(settings)
        return settings
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        return Settings.model_validate(data)
    except Exception:  # noqa: BLE001 — corrupt settings shouldn't break the pipeline
        logger.warning("corrupt stored settings; using defaults", exc_info=True)
        return _default_settings()


async def put_settings(settings: Settings) -> None:
    pool = await get_pool()
    await pool.execute(
        "INSERT INTO settings (id, data) VALUES (true, $1) "
        "ON CONFLICT (id) DO UPDATE SET data = EXCLUDED.data",
        json.dumps(settings.model_dump(mode="json")),
    )


# ---------------------------------------------------------------------------
# Tenants — one row per lab or subscription topic (central processing model)
# ---------------------------------------------------------------------------


async def create_tenant(tenant: Tenant) -> None:
    """Create or update a tenant row (upsert by id)."""
    pool = await get_pool()
    await pool.execute(
        "INSERT INTO tenants (id, kind, name, token_ref, created_at, active, is_operator) "
        "VALUES ($1, $2, $3, $4, $5, $6, $7) "
        "ON CONFLICT (id) DO UPDATE SET "
        "is_operator = EXCLUDED.is_operator, kind = EXCLUDED.kind, name = EXCLUDED.name, token_ref = EXCLUDED.token_ref",
        tenant.id,
        tenant.kind.value,
        tenant.name,
        tenant.token_ref,
        tenant.created_at,
        tenant.active,
        tenant.is_operator,
    )


async def get_tenant(tenant_id: str) -> Tenant | None:
    pool = await get_pool()
    row = await pool.fetchrow("SELECT * FROM tenants WHERE id = $1", tenant_id)
    return _row_to_tenant(row) if row else None


async def get_tenant_by_token(token_ref: str) -> Tenant | None:
    """Resolve a bearer-token hash to its tenant (Step 2 auth). ``token_ref`` is
    the hash stored in tenants.token_ref, never the raw token."""
    pool = await get_pool()
    row = await pool.fetchrow("SELECT * FROM tenants WHERE token_ref = $1 AND active", token_ref)
    return _row_to_tenant(row) if row else None


async def list_tenants() -> list[Tenant]:
    """All tenants, oldest first."""
    pool = await get_pool()
    rows = await pool.fetch("SELECT * FROM tenants ORDER BY created_at")
    return [_row_to_tenant(r) for r in rows]


async def deactivate_tenant(tenant_id: str) -> bool:
    """Revoke access and stop future screening; preserve all durable records."""
    if tenant_id == DEFAULT_TENANT_ID:
        raise ValueError("The default migration/bridge tenant cannot be offboarded")
    pool = await get_pool()
    result = await pool.fetchval("UPDATE tenants SET active = false, token_ref = NULL "
                                 "WHERE id = $1 RETURNING id", tenant_id)
    return result is not None


# ---------------------------------------------------------------------------
# Per-tenant settings — screening preferences, one row per tenant
# ---------------------------------------------------------------------------


def _parse_tenant_settings(raw, tenant_id: str) -> TenantSettings | None:
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        return TenantSettings.model_validate(data)
    except Exception:  # noqa: BLE001 — corrupt settings shouldn't break screening
        logger.warning(
            "corrupt tenant settings for %s; treating as unconfigured",
            tenant_id,
            exc_info=True,
        )
        return None


async def get_tenant_settings(tenant_id: str) -> TenantSettings | None:
    """Load a tenant's stored screening preferences, or None when unconfigured.

    None is meaningful: an unconfigured tenant INHERITS the global Settings
    values (vector_threshold, discard_labels) — see screener.TickContext — so
    the runtime-editable global knobs keep working until a tenant is explicitly
    tuned. Returning defaults here would silently pin such tenants to the
    hardcoded baselines and disconnect them from PUT /api/settings.
    """
    pool = await get_pool()
    raw = await pool.fetchval(
        "SELECT data FROM tenant_settings WHERE tenant_id = $1", tenant_id
    )
    if raw is None:
        return None
    return _parse_tenant_settings(raw, tenant_id)


async def list_tenant_settings() -> dict[str, TenantSettings]:
    """All STORED per-tenant screening preferences in one query.

    Only explicitly-configured tenants appear; everyone else inherits the
    global Settings (see get_tenant_settings). Used by the per-tick snapshot so
    the ingestion loop doesn't issue one query per tenant.
    """
    pool = await get_pool()
    rows = await pool.fetch("SELECT tenant_id, data FROM tenant_settings")
    out: dict[str, TenantSettings] = {}
    for r in rows:
        parsed = _parse_tenant_settings(r["data"], r["tenant_id"])
        if parsed is not None:
            out[r["tenant_id"]] = parsed
    return out


async def put_tenant_settings(tenant_id: str, settings: TenantSettings) -> None:
    pool = await get_pool()
    await pool.execute(
        "INSERT INTO tenant_settings (tenant_id, data) VALUES ($1, $2) "
        "ON CONFLICT (tenant_id) DO UPDATE SET data = EXCLUDED.data",
        tenant_id,
        json.dumps(settings.model_dump(mode="json")),
    )


# ---------------------------------------------------------------------------
# Per-tenant pipeline counters — durable (unlike the global Redis metrics), so
# per-tenant COGS visibility survives restarts and Redis wipes.
# ---------------------------------------------------------------------------


async def incr_tenant_metric(tenant_id: str, metric: str, amount: int = 1) -> None:
    """Atomically add ``amount`` to one tenant counter (creating it at 0)."""
    pool = await get_pool()
    await pool.execute(
        "INSERT INTO tenant_metrics (tenant_id, metric, value) VALUES ($1, $2, $3) "
        "ON CONFLICT (tenant_id, metric) "
        "DO UPDATE SET value = tenant_metrics.value + EXCLUDED.value",
        tenant_id,
        metric,
        amount,
    )


async def get_tenant_metrics(tenant_id: str) -> dict[str, int]:
    """All counters for one tenant as ``{metric: value}``."""
    pool = await get_pool()
    rows = await pool.fetch(
        "SELECT metric, value FROM tenant_metrics WHERE tenant_id = $1", tenant_id
    )
    return {r["metric"]: int(r["value"]) for r in rows}


async def get_tenant_activity(tenant_id: str) -> dict[str, Any]:
    """Read activity without modifying counters or historical records.

    Screening counts distinct papers first recorded by Stage 2 in [now-24h, now).
    Training-log upserts preserve created_at, so retries do not inflate counts.
    Saved counts the current saved collection across all dates, including old
    saves; removing a paper from that collection decreases the count.
    """
    pool = await get_pool()
    row = await pool.fetchrow(
        "SELECT "
        "(SELECT count(*) FROM training_log WHERE tenant_id = $1 "
        "AND created_at >= now() - interval '24 hours' "
        "AND created_at < now()) AS screened_24h, "
        "(SELECT count(*) FROM archive_papers WHERE tenant_id = $1) AS saved_total, "
        "now() AS as_of",
        tenant_id,
    )
    return {"screened_24h": int(row["screened_24h"]),
            "saved_total": int(row["saved_total"]), "as_of": row["as_of"]}


# ---------------------------------------------------------------------------
# Flywheel training data (Step 6) — every Stage-2 classification, plus user
# feedback. NEVER pruned: this is the accumulating dataset for the local
# fine-tuned classifier.
# ---------------------------------------------------------------------------


async def ensure_corpus_snapshot(corpus_hash: str, tenant_id: str, content: str) -> None:
    """Store one content-hashed snapshot of a tenant's rendered corpus.

    Write-once: the same hash never rewrites (the corpus only changes when the
    tenant edits context), so log rows can reference the exact Stage-2 input
    without duplicating the corpus per classification.
    """
    pool = await get_pool()
    await pool.execute(
        "INSERT INTO training_corpora (corpus_hash, tenant_id, content) "
        "VALUES ($1, $2, $3) ON CONFLICT (corpus_hash) DO NOTHING",
        corpus_hash,
        tenant_id,
        content,
    )


async def prior_classification(tenant_id: str, key: str):
    pool = await get_pool()
    return await pool.fetchrow(
        "SELECT paper_id, feedback FROM training_log WHERE tenant_id=$1 AND dedup_key=$2 "
        "ORDER BY (feedback IS NOT NULL OR relevance IS NOT NULL) DESC, created_at, paper_id LIMIT 1",
        tenant_id, key,
    )


async def log_classification(
    paper: Paper,
    tenant_id: str,
    label: Label,
    reason: str,
    *,
    discarded: bool,
    top_similarity: float,
    corpus_hash: str | None,
    model: str | None,
    breakthrough_potential: int | None = None,
) -> None:
    """Record one (paper, tenant) Stage-2 outcome — flag or rule-discard.

    Upserts by (paper_id, tenant_id): a re-screen (retry after a partial
    failure, forward re-encounter of a backfilled paper) updates to the latest
    opinion. Feedback fields are preserved on conflict — a later re-screen must
    not erase a user's dismissed/saved signal.
    """
    pool = await get_pool()
    await pool.execute(
        "INSERT INTO training_log (paper_id, tenant_id, title, abstract, "
        "abstract_synthetic, source, doi, retrospective, corpus_hash, model, "
        "label, reason, discarded, top_similarity, breakthrough_potential, language, dedup_key) "
        "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17) "
        "ON CONFLICT (paper_id, tenant_id) DO UPDATE SET "
        "title = EXCLUDED.title, abstract = EXCLUDED.abstract, "
        "abstract_synthetic = EXCLUDED.abstract_synthetic, "
        "corpus_hash = EXCLUDED.corpus_hash, model = EXCLUDED.model, "
        "label = EXCLUDED.label, reason = EXCLUDED.reason, "
        "discarded = EXCLUDED.discarded, top_similarity = EXCLUDED.top_similarity, "
        "breakthrough_potential = EXCLUDED.breakthrough_potential, language = EXCLUDED.language",
        paper.id,
        tenant_id,
        paper.title,
        paper.abstract,
        paper.abstract_synthetic,
        paper.source.value,
        paper.doi,
        paper.retrospective,
        corpus_hash,
        model,
        label.value,
        reason,
        discarded,
        top_similarity,
        breakthrough_potential,
        paper.language,
        paper.dedup_key(),
    )


async def set_training_feedback(tenant_id: str, paper_id: str, feedback: str) -> bool:
    """Attach a user relevance signal ('dismissed' | 'saved') to a log row.

    False when no log row exists for the pair (e.g. flagged before Step 6
    landed) — the caller treats that as non-fatal.
    """
    pool = await get_pool()
    result = await pool.fetchval(
        "UPDATE training_log SET feedback = $3, feedback_at = $4 "
        "WHERE paper_id = $1 AND tenant_id = $2 RETURNING paper_id",
        paper_id,
        tenant_id,
        feedback,
        _now(),
    )
    return result is not None


async def count_training_log(tenant_id: str | None = None) -> int:
    """Dataset size, optionally per tenant (dashboard / sanity checks)."""
    pool = await get_pool()
    if tenant_id is None:
        return int(await pool.fetchval("SELECT count(*) FROM training_log"))
    return int(
        await pool.fetchval(
            "SELECT count(*) FROM training_log WHERE tenant_id = $1", tenant_id
        )
    )


async def remove_from_archive(tenant_id: str, paper_id: str) -> None:
    pool = await get_pool()
    await pool.execute(
        "DELETE FROM archive_papers WHERE tenant_id = $1 AND id = $2",
        tenant_id, paper_id,
    )


async def get_paper_note(tenant_id: str, paper_id: str) -> str:
    pool = await get_pool()
    return await pool.fetchval(
        "SELECT note FROM paper_notes WHERE tenant_id = $1 AND paper_id = $2",
        tenant_id, paper_id,
    ) or ""


async def put_paper_note(tenant_id: str, paper_id: str, note: str) -> None:
    pool = await get_pool()
    await pool.execute(
        "INSERT INTO paper_notes (tenant_id, paper_id, note) VALUES ($1, $2, $3) "
        "ON CONFLICT (tenant_id, paper_id) DO UPDATE SET note = EXCLUDED.note",
        tenant_id, paper_id, note,
    )


async def update_context(tenant_id: str, item_id: str, text: str, kind: ContextType) -> ContextItem | None:
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        await lock_context_capacity(conn, tenant_id)
        row = await conn.fetchrow(
            "UPDATE context_items SET text = $3, type = $4, embedding_key = NULL "
            "WHERE tenant_id = $1 AND id = $2 AND NOT auto_generated RETURNING *",
            tenant_id, item_id, text, kind.value,
        )
        await check_context_capacity(conn, tenant_id)
    return _row_to_context(row) if row else None


async def list_digest_papers(tenant_id: str, start: datetime, end: datetime, limit: int = 51, labels=None) -> list[FlaggedPaper]:
    pool = await get_pool()
    rows = await pool.fetch(
        "SELECT * FROM flagged_papers WHERE tenant_id = $1 AND NOT dismissed "
        "AND flagged_at >= $2 AND flagged_at < $3 AND ($5::text[] IS NULL OR label=ANY($5)) ORDER BY flagged_at DESC, id LIMIT $4",
        tenant_id, start, end, min(max(limit, 1), 51), labels,
    )
    return [_row_to_paper(row) for row in rows]


async def import_library_context(items: list[ContextItem]) -> int:
    """Atomic insert-only batch; deterministic tenant-scoped ids make retries safe."""
    pool = await get_pool()
    added = 0
    async with pool.acquire() as conn:
        async with conn.transaction():
            if items:
                await lock_context_capacity(conn, items[0].tenant_id)
            for item in items:
                result = await conn.fetchval(
                    "INSERT INTO context_items (id, tenant_id, type, text, auto_generated, created_at) "
                    "VALUES ($1, $2, $3, $4, false, $5) ON CONFLICT (id) DO NOTHING RETURNING id",
                    item.id, item.tenant_id, item.type.value, item.text, item.created_at,
                )
                added += result is not None
            if added:
                await check_context_capacity(conn, items[0].tenant_id)
    return added


async def export_archive(tenant_id: str, paper_ids: list[str]) -> list[FlaggedPaper]:
    pool = await get_pool()
    rows = await pool.fetch(
        "SELECT * FROM archive_papers WHERE tenant_id = $1 AND id = ANY($2::text[]) ORDER BY flagged_at DESC, id",
        tenant_id, paper_ids,
    )
    return [_row_to_paper(row) for row in rows]


async def put_context_evidence(tenant_id: str, context_id: str, paper_id: str,
                               relation: str, explanation: str, excerpt: str | None) -> bool:
    pool = await get_pool()
    result = await pool.fetchval(
        "INSERT INTO context_evidence (context_id, tenant_id, paper_id, relation, explanation, excerpt, paper_title, paper_doi) "
        "SELECT c.id, c.tenant_id, p.id, $4, $5, $6, p.title, p.doi FROM context_items c "
        "JOIN (SELECT id, tenant_id, title, doi FROM archive_papers UNION "
        "SELECT id, tenant_id, title, doi FROM flagged_papers) p ON p.tenant_id = c.tenant_id "
        "WHERE c.id = $2 AND c.tenant_id = $1 AND p.id = $3 LIMIT 1 "
        "ON CONFLICT (tenant_id, context_id, paper_id) DO UPDATE SET relation = EXCLUDED.relation, "
        "explanation = EXCLUDED.explanation, excerpt = EXCLUDED.excerpt, updated_at = now() RETURNING paper_id",
        tenant_id, context_id, paper_id, relation, explanation, excerpt,
    )
    return result is not None


async def list_context_evidence(tenant_id: str, context_id: str) -> list[dict]:
    pool = await get_pool()
    return [dict(row) for row in await pool.fetch(
        "SELECT * FROM context_evidence WHERE tenant_id = $1 AND context_id = $2 ORDER BY created_at, paper_id",
        tenant_id, context_id,
    )]


async def delete_context_evidence(tenant_id: str, context_id: str, paper_id: str) -> bool:
    pool = await get_pool()
    return (await pool.fetchval(
        "DELETE FROM context_evidence WHERE tenant_id = $1 AND context_id = $2 AND paper_id = $3 RETURNING paper_id",
        tenant_id, context_id, paper_id,
    )) is not None


async def put_relevance_feedback(tenant_id: str, paper_id: str, relevance: str, reason: str) -> bool:
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        result = await conn.fetchrow(
            """
            WITH candidate AS (
                SELECT id, tenant_id, title, doi, abstract, source, label, reason, flagged_at
                FROM flagged_papers WHERE tenant_id = $1 AND id = $2
                UNION ALL
                SELECT id, tenant_id, title, doi, abstract, source, label, reason, flagged_at
                FROM archive_papers WHERE tenant_id = $1 AND id = $2
                LIMIT 1
            ), logged AS (
                INSERT INTO training_log (paper_id, tenant_id, title, doi, abstract, source,
                                          label, reason, created_at, relevance, relevance_reason)
                SELECT id, tenant_id, title, doi, abstract, source, label, reason, flagged_at, $3, $4
                FROM candidate
                ON CONFLICT (paper_id, tenant_id) DO UPDATE
                SET relevance = EXCLUDED.relevance, relevance_reason = EXCLUDED.relevance_reason
                RETURNING tenant_id, paper_id, title, doi
            )
            INSERT INTO relevance_feedback (tenant_id, paper_id, relevance, reason, paper_title, paper_doi)
            SELECT tenant_id, paper_id, $3, $4, title, doi FROM logged
            ON CONFLICT (tenant_id, paper_id) DO UPDATE
            SET relevance = EXCLUDED.relevance, reason = EXCLUDED.reason, updated_at = now()
            RETURNING paper_title, paper_doi
            """,
            tenant_id, paper_id, relevance, reason,
        )
        if result is None:
            return False
        await conn.execute(
            "UPDATE training_log SET dedup_key=$3 WHERE tenant_id=$1 AND paper_id=$2 AND dedup_key IS NULL",
            tenant_id, paper_id, paper_key(result["paper_title"], result["paper_doi"]),
        )
        return True


async def get_relevance_feedback(tenant_id: str, paper_id: str) -> dict | None:
    pool = await get_pool()
    row = await pool.fetchrow('SELECT * FROM relevance_feedback WHERE tenant_id = $1 AND paper_id = $2', tenant_id, paper_id)
    return dict(row) if row else None


async def restore_flagged(tenant_id: str, paper_id: str) -> bool:
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            restored = await conn.fetchval(
                'UPDATE flagged_papers SET dismissed = false, dismissed_at = NULL WHERE tenant_id = $1 AND id = $2 RETURNING id', tenant_id, paper_id,
            )
            if restored:
                await conn.execute("UPDATE training_log SET feedback = NULL, feedback_at = NULL WHERE tenant_id = $1 AND paper_id = $2 AND feedback = 'dismissed'", tenant_id, paper_id)
    return restored is not None

async def put_backfill_run(tenant_id, run_id, data):
    pool = await get_pool()
    await pool.execute("INSERT INTO backfill_runs VALUES ($1,$2,$3) ON CONFLICT (tenant_id,id) DO UPDATE SET data=EXCLUDED.data",
                       tenant_id, run_id, json.dumps(data))


async def get_backfill_run(tenant_id, run_id):
    pool = await get_pool()
    raw = await pool.fetchval("SELECT data FROM backfill_runs WHERE tenant_id=$1 AND id=$2", tenant_id, run_id)
    return json.loads(raw) if isinstance(raw, str) else raw


async def record_batch(batch_id, model, payload):
    pool = await get_pool()
    await pool.execute(
        "INSERT INTO classification_batches(id,model,payload) VALUES ($1,$2,$3::jsonb)",
        batch_id, model, json.dumps(payload),
    )


async def pending_batches():
    pool = await get_pool()
    rows = await pool.fetch("SELECT * FROM classification_batches WHERE status='pending'")
    return [dict(row, payload=json.loads(row["payload"])) for row in rows]


@asynccontextmanager
async def finalize_batch(batch_id):
    """Commit durable screening writes and completion together on one connection."""
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        claimed = await conn.fetchval(
            "UPDATE classification_batches SET status='finalized', payload=NULL "
            "WHERE id=$1 AND status='pending' RETURNING id", batch_id,
        )
        token = _batch_connection.set(conn)
        try:
            yield bool(claimed)
            # Surface an aborted transaction even if a best-effort write caught its error.
            await conn.execute('SELECT 1')
        finally:
            _batch_connection.reset(token)


async def feedback_quality(tenant_id: str) -> dict:
    pool = await get_pool()
    return dict(await pool.fetchrow(
        "SELECT count(*) AS flagged, count(*) FILTER (WHERE relevance='relevant') AS useful, "
        "count(*) FILTER (WHERE relevance='irrelevant') AS irrelevant FROM training_log "
        "WHERE tenant_id=$1 AND NOT discarded", tenant_id))


async def get_source_criteria(tenant_id: str):
    pool = await get_pool()
    raw = await pool.fetchval("SELECT criteria FROM tenant_source_criteria WHERE tenant_id=$1", tenant_id)
    return json.loads(raw) if raw is not None else None


async def put_source_criteria(tenant_id: str, criteria):
    pool = await get_pool()
    if criteria is None:
        await pool.execute("DELETE FROM tenant_source_criteria WHERE tenant_id=$1", tenant_id)
    else:
        await pool.execute("INSERT INTO tenant_source_criteria VALUES ($1,$2) ON CONFLICT (tenant_id) "
                           "DO UPDATE SET criteria=EXCLUDED.criteria", tenant_id, json.dumps(criteria))


async def active_source_criteria():
    pool = await get_pool()
    rows = await pool.fetch("SELECT criteria FROM tenant_source_criteria c JOIN tenants t "
                            "ON t.id=c.tenant_id WHERE t.active ORDER BY t.id")
    return [json.loads(row["criteria"]) for row in rows]


async def digest_state(tenant_id):
    row = await (await get_pool()).fetchrow(
        "SELECT revision,data FROM digest_settings WHERE tenant_id=$1", tenant_id)
    return (row["revision"], json.loads(row["data"])) if row else (0, {})


async def save_digest_state(tenant_id, rev, data):
    pool = await get_pool()
    if rev == 0:
        result = await pool.execute("INSERT INTO digest_settings VALUES ($1,1,$2::jsonb) ON CONFLICT DO NOTHING",
                                    tenant_id, json.dumps(data))
        return result == "INSERT 0 1"
    result = await pool.execute("UPDATE digest_settings SET data=$3::jsonb, revision=revision+1 "
                                "WHERE tenant_id=$1 AND revision=$2", tenant_id, rev, json.dumps(data))
    return result == "UPDATE 1"


async def digest_tenants():
    rows = await (await get_pool()).fetch("SELECT tenant_id FROM digest_settings JOIN tenants ON id=tenant_id "
                                          "WHERE active AND data->>'enabled'='true'")
    return [row["tenant_id"] for row in rows]


async def claim_digest(tenant_id, end, revision):
    result = await (await get_pool()).execute(
        "INSERT INTO digest_windows(tenant_id,window_end) SELECT tenant_id,$2 FROM digest_settings "
        "WHERE tenant_id=$1 AND revision=$3 ON CONFLICT DO NOTHING", tenant_id, end, revision)
    return result == "INSERT 0 1"


async def finish_digest(tenant_id, end, status, error=None):
    await (await get_pool()).execute("UPDATE digest_windows SET status=$3,error=$4 WHERE tenant_id=$1 AND window_end=$2",
                                     tenant_id, end, status, error)


async def last_digest(tenant_id):
    row = await (await get_pool()).fetchrow("SELECT attempted_at,status,error FROM digest_windows WHERE tenant_id=$1 "
                                           "ORDER BY attempted_at DESC LIMIT 1", tenant_id)
    return dict(row) if row else None


async def create_invite(code_hash, note, expires_at, max_uses):
    pool = await get_pool()
    return await pool.fetchval(
        "INSERT INTO workspace_invites(code_hash,note,expires_at,max_uses) "
        "VALUES ($1,$2,$3,$4) RETURNING id", code_hash, note, expires_at, max_uses)


async def list_invites():
    pool = await get_pool()
    return await pool.fetch("SELECT id,note,expires_at,max_uses,uses,revoked FROM workspace_invites ORDER BY id")


async def revoke_invite(invite_id):
    pool = await get_pool()
    return await pool.fetchval("UPDATE workspace_invites SET revoked=true WHERE id=$1 RETURNING id", invite_id)


async def redeem_invite(code_hash, tenant_id, name, token_ref):
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        claimed = await conn.fetchval(
            "UPDATE workspace_invites SET uses=uses+1 WHERE code_hash=$1 AND NOT revoked "
            "AND expires_at > clock_timestamp() AND uses < max_uses RETURNING id", code_hash)
        if claimed is None:
            return False
        await conn.execute("INSERT INTO tenants(id,name,token_ref) VALUES ($1,$2,$3)", tenant_id, name, token_ref)
        return True


async def rotate_workspace_token(tenant_id, old_ref, new_ref):
    pool = await get_pool()
    return await pool.fetchval("UPDATE tenants SET token_ref=$3 WHERE id=$1 AND active AND token_ref=$2 RETURNING id",
                               tenant_id, old_ref, new_ref)


async def workspace_quota(tenant_id, metric=None, amount=0, *, connection=None):
    from ..quotas import defaults, report
    from fastapi import HTTPException
    if connection is None:
        pool = await get_pool()
        async with pool.acquire() as conn, conn.transaction():
            return await workspace_quota(tenant_id, metric, amount, connection=conn)
    conn = connection
    row = await conn.fetchrow(
        "SELECT active, quota_overrides::text AS overrides, (clock_timestamp() AT TIME ZONE 'UTC')::date AS day "
        "FROM tenants WHERE id=$1 FOR UPDATE", tenant_id)
    if row is None or not row["active"]:
        raise HTTPException(410, "Workspace is inactive")
    limits = defaults() | json.loads(row["overrides"])
    day = row["day"]
    rows = await conn.fetch(
        "SELECT metric, sum(used) FILTER (WHERE day=$2) AS daily, sum(used) AS monthly "
        "FROM workspace_usage WHERE tenant_id=$1 AND day BETWEEN $3 AND $2 GROUP BY metric",
        tenant_id, day, day.replace(day=1))
    used = {r["metric"]: int(r["daily"] or 0) for r in rows}
    used["monthly_classifications"] = sum(int(r["monthly"]) for r in rows if r["metric"] == "classifications")
    counts = await conn.fetchrow("SELECT count(*) AS context_items, coalesce(sum(length(text)),0) AS context_chars "
                                 "FROM context_items WHERE tenant_id=$1", tenant_id)
    used.update(dict(counts))
    usage = report(limits, used, day)
    if metric:
        keys = [metric, "monthly_classifications"] if metric == "classifications" else [metric]
        for key in keys:
            if used.get(key, 0) + amount > limits[key]:
                reset = usage[key]["resets_at"] or "after context is removed"
                raise HTTPException(429, f"{key} limit reached. Capacity returns {reset}.")
        if not metric.startswith("context_"):
            await conn.execute("INSERT INTO workspace_usage VALUES ($1,$2,$3,$4) ON CONFLICT (tenant_id,day,metric) "
                               "DO UPDATE SET used=workspace_usage.used+excluded.used", tenant_id, day, metric, amount)
    return usage


async def set_quota_override(tenant_id, metric, value):
    return await (await get_pool()).fetchval(
        "UPDATE tenants SET quota_overrides=quota_overrides || jsonb_build_object($2::text,$3::int) "
        "WHERE id=$1 RETURNING id", tenant_id, metric, value)


async def defer_workspace_paper(tenant_id, paper):
    await (await get_pool()).execute(
        "INSERT INTO quota_deferred(tenant_id,paper_id,paper) VALUES ($1,$2,$3::jsonb) ON CONFLICT DO NOTHING",
        tenant_id, paper.id, paper.model_dump_json())


async def deferred_papers(tenant_id):
    rows = await (await get_pool()).fetch("SELECT paper::text FROM quota_deferred WHERE tenant_id=$1 "
                                         "ORDER BY queued_at,paper_id LIMIT 50", tenant_id)
    return [Paper.model_validate_json(row[0]) for row in rows]


async def finish_deferred(tenant_id, paper_id):
    await (await get_pool()).execute("DELETE FROM quota_deferred WHERE tenant_id=$1 AND paper_id=$2", tenant_id, paper_id)


async def lock_context_capacity(conn, tenant_id):
    if not get_config().auth_disabled:
        await conn.fetchval("SELECT id FROM tenants WHERE id=$1 FOR UPDATE", tenant_id)


async def check_context_capacity(conn, tenant_id):
    if not get_config().auth_disabled:
        for metric in ("context_items", "context_chars"):
            await workspace_quota(tenant_id, metric, connection=conn)


async def count_deferred(tenant_id):
    return await (await get_pool()).fetchval("SELECT count(*) FROM quota_deferred WHERE tenant_id=$1", tenant_id)


async def reserve_digest_verification(workspace_hash, recipient_hash):
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("LOCK TABLE digest_verification_attempts IN SHARE ROW EXCLUSIVE MODE")
        await conn.execute("DELETE FROM digest_verification_attempts WHERE attempted_at <= now() - interval '1 hour'")
        return await conn.fetchval("""
            INSERT INTO digest_verification_attempts(workspace_hash, recipient_hash)
            SELECT $1::text, $2::text FROM digest_verification_attempts
            HAVING count(*) FILTER (WHERE workspace_hash=$1) < 3
               AND count(*) FILTER (WHERE recipient_hash=$2) < 3
            RETURNING true
        """, workspace_hash, recipient_hash)
