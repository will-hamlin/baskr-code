"""
Redis connection singleton, key-space conventions, and the storage layer.

Connection:
  - Async redis client (redis.asyncio) pointed at REDIS_URL
  - redis-stack required (RediSearch module for vector index)

Key conventions:
  baskr:flagged:{id}      — Hash: FlaggedPaper fields
  baskr:flagged:queue     — Sorted set: id → flagged_at timestamp (dashboard feed)
  baskr:archive:{id}      — Hash: saved paper fields
  baskr:archive:set       — Set: saved paper ids
  baskr:seen_dois         — Set: dedup guard (all ingested DOIs)
  baskr:context:{id}      — Hash: ContextItem fields
  baskr:context:list      — List: ordered context item ids
  baskr:emb:{hash}        — String: cached embedding (base64 float32; legacy JSON tolerated)
  baskr:metrics           — Hash: running pipeline counters
  baskr:settings          — Hash: user settings
  baskr:last_run          — String: ISO timestamp of last ingestion tick

This module is the single point of truth for serialization: pydantic models are
flattened to Redis hashes (scalars as strings, complex fields JSON-encoded) and
reconstructed on read.
"""

from __future__ import annotations

import base64
import json
import logging
import struct
from datetime import datetime, timezone
from typing import Any, TypeVar

import redis.asyncio as aioredis
from pydantic import BaseModel
from redis.asyncio.retry import Retry
from redis.backoff import ExponentialBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError

from ..config import get_config
from ..models import ContextItem, FlaggedPaper, Metrics, Settings

logger = logging.getLogger("baskr.storage")

# ---------------------------------------------------------------------------
# Key space
# ---------------------------------------------------------------------------

NS = "baskr"

K_FLAGGED = f"{NS}:flagged:{{id}}"
K_FLAGGED_QUEUE = f"{NS}:flagged:queue"
K_ARCHIVE = f"{NS}:archive:{{id}}"
K_ARCHIVE_SET = f"{NS}:archive:set"
K_SEEN_DOIS = f"{NS}:seen_dois"
K_CONTEXT = f"{NS}:context:{{id}}"
K_CONTEXT_LIST = f"{NS}:context:list"
K_EMB = f"{NS}:emb:{{hash}}"
K_METRICS = f"{NS}:metrics"
K_METRICS_LABELS = f"{NS}:metrics:by_label"
K_METRICS_SOURCES = f"{NS}:metrics:by_source"
K_SETTINGS = f"{NS}:settings"
K_LAST_RUN = f"{NS}:last_run"


# ---------------------------------------------------------------------------
# Connection singleton
# ---------------------------------------------------------------------------

_client: aioredis.Redis | None = None


def _build_client() -> aioredis.Redis:
    """Create a self-healing async Redis client.

    redis-py reconnects on the next command after a drop; the retry/backoff and
    health-check settings here make that automatic and bound the blast radius of
    a transient outage (commands retry instead of raising on the first blip).
    """
    return aioredis.from_url(
        get_config().redis_url,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
        socket_keepalive=True,
        health_check_interval=30,
        retry=Retry(ExponentialBackoff(cap=2.0, base=0.1), retries=3),
        retry_on_error=[RedisConnectionError, RedisTimeoutError],
    )


def get_redis() -> aioredis.Redis:
    """Return the process-wide async Redis client (lazily created)."""
    global _client
    if _client is None:
        _client = _build_client()
    return _client


def set_redis(client: aioredis.Redis | None) -> None:
    """Override the singleton (used by tests to inject a fake client)."""
    global _client
    _client = client


async def close_redis() -> None:
    global _client
    if _client is not None:
        try:
            await _client.aclose()
        except Exception:  # noqa: BLE001 — closing must never raise
            pass
        _client = None


async def ping() -> bool:
    """Liveness probe with one self-healing reconnect attempt.

    Returns True if Redis answers PING. On failure, rebuilds the client once and
    retries — so a dropped connection heals on the next health check rather than
    wedging the process.
    """
    global _client
    try:
        return bool(await get_redis().ping())
    except Exception:  # noqa: BLE001
        logger.warning("redis ping failed; rebuilding client", exc_info=True)
        await close_redis()
        try:
            return bool(await get_redis().ping())
        except Exception:  # noqa: BLE001
            logger.error("redis still unreachable after reconnect", exc_info=True)
            return False


# ---------------------------------------------------------------------------
# Serialization helpers
# ---------------------------------------------------------------------------

M = TypeVar("M", bound=BaseModel)


def _scalar(value: Any) -> str:
    """Encode a single value for a Redis hash field."""
    if isinstance(value, str):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    # lists, dicts, enums-in-containers, None → JSON
    return json.dumps(value, default=str)


def model_to_hash(model: BaseModel) -> dict[str, str]:
    """Flatten a pydantic model into a Redis-hash-friendly dict of strings.

    Scalars are stored directly; lists/dicts are JSON-encoded; None is omitted
    (absence in the hash means "unset", reconstructed as the model default).
    """
    data = model.model_dump(mode="json")
    out: dict[str, str] = {}
    for key, value in data.items():
        if value is None:
            continue
        if isinstance(value, (list, dict)):
            out[key] = json.dumps(value)
        else:
            out[key] = _scalar(value)
    return out


def hash_to_model(cls: type[M], mapping: dict[str, str]) -> M:
    """Reconstruct a pydantic model from a Redis hash mapping.

    JSON-encoded fields are decoded; pydantic handles the rest (type coercion,
    datetime parsing, enum resolution).
    """
    if not mapping:
        raise KeyError("empty hash — record not found")
    parsed: dict[str, Any] = {}
    for key, raw in mapping.items():
        if raw == "":
            continue
        if raw and raw[0] in "[{":
            try:
                parsed[key] = json.loads(raw)
                continue
            except json.JSONDecodeError:
                pass
        parsed[key] = raw
    return cls.model_validate(parsed)


def _safe_model(cls: type[M], mapping: dict[str, str], *, ctx: str = "") -> M | None:
    """hash_to_model that returns None (and logs) on a corrupt record.

    A single malformed hash must not blow up a whole list/feed read.
    """
    try:
        return hash_to_model(cls, mapping)
    except Exception:  # noqa: BLE001
        logger.warning("skipping corrupt %s record: %s", ctx or cls.__name__, mapping, exc_info=True)
        return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Dedup guard
# ---------------------------------------------------------------------------


async def is_seen(dedup_key: str) -> bool:
    """True if this paper identity was already ingested in a prior tick."""
    return bool(await get_redis().sismember(K_SEEN_DOIS, dedup_key))


async def mark_seen(dedup_key: str) -> bool:
    """Record a paper identity. Returns True if newly added, False if duplicate."""
    return bool(await get_redis().sadd(K_SEEN_DOIS, dedup_key))


async def unmark_seen(dedup_key: str) -> None:
    """Remove a paper identity so a transiently-failed paper retries next tick.

    Best-effort: if this fails the paper simply stays marked (no retry), which is
    safe — it just won't be reprocessed.
    """
    try:
        await get_redis().srem(K_SEEN_DOIS, dedup_key)
    except RedisError:
        logger.warning("failed to unmark dedup key %s", dedup_key, exc_info=True)


# ---------------------------------------------------------------------------
# Flagged papers (dashboard feed)
# ---------------------------------------------------------------------------


async def save_flagged(paper: FlaggedPaper) -> None:
    r = get_redis()
    score = paper.flagged_at.timestamp()
    async with r.pipeline(transaction=True) as pipe:
        pipe.hset(K_FLAGGED.format(id=paper.id), mapping=model_to_hash(paper))
        pipe.zadd(K_FLAGGED_QUEUE, {paper.id: score})
        await pipe.execute()


async def get_flagged(paper_id: str) -> FlaggedPaper | None:
    mapping = await get_redis().hgetall(K_FLAGGED.format(id=paper_id))
    if not mapping:
        return None
    return hash_to_model(FlaggedPaper, mapping)


async def list_flagged(offset: int = 0, limit: int = 20) -> list[FlaggedPaper]:
    """Newest-first page of the flagged queue."""
    r = get_redis()
    ids = await r.zrevrange(K_FLAGGED_QUEUE, offset, offset + limit - 1)
    papers: list[FlaggedPaper] = []
    for pid in ids:
        mapping = await r.hgetall(K_FLAGGED.format(id=pid))
        paper = _safe_model(FlaggedPaper, mapping, ctx="flagged") if mapping else None
        if paper is not None:
            papers.append(paper)
    return papers


async def count_flagged() -> int:
    return int(await get_redis().zcard(K_FLAGGED_QUEUE))


async def mark_reviewed(paper_id: str, reviewed: bool = True) -> None:
    await get_redis().hset(
        K_FLAGGED.format(id=paper_id), "reviewed", "1" if reviewed else "0"
    )


# ---------------------------------------------------------------------------
# Archive (saved papers)
# ---------------------------------------------------------------------------


async def save_to_archive(paper_id: str) -> bool:
    """Move a flagged paper into the archive. Returns False if it doesn't exist."""
    r = get_redis()
    mapping = await r.hgetall(K_FLAGGED.format(id=paper_id))
    if not mapping:
        return False
    mapping = {**mapping, "saved_at": _now_iso()}
    async with r.pipeline(transaction=True) as pipe:
        pipe.hset(K_ARCHIVE.format(id=paper_id), mapping=mapping)
        pipe.sadd(K_ARCHIVE_SET, paper_id)
        await pipe.execute()
    return True


async def get_archived(paper_id: str) -> FlaggedPaper | None:
    mapping = await get_redis().hgetall(K_ARCHIVE.format(id=paper_id))
    if not mapping:
        return None
    return hash_to_model(FlaggedPaper, mapping)


async def list_archive() -> list[FlaggedPaper]:
    r = get_redis()
    ids = await r.smembers(K_ARCHIVE_SET)
    papers: list[FlaggedPaper] = []
    for pid in ids:
        mapping = await r.hgetall(K_ARCHIVE.format(id=pid))
        paper = _safe_model(FlaggedPaper, mapping, ctx="archive") if mapping else None
        if paper is not None:
            papers.append(paper)
    papers.sort(key=lambda p: p.flagged_at, reverse=True)
    return papers


# ---------------------------------------------------------------------------
# Context items
# ---------------------------------------------------------------------------


async def add_context(item: ContextItem) -> None:
    r = get_redis()
    async with r.pipeline(transaction=True) as pipe:
        pipe.hset(K_CONTEXT.format(id=item.id), mapping=model_to_hash(item))
        pipe.rpush(K_CONTEXT_LIST, item.id)
        await pipe.execute()


async def list_context() -> list[ContextItem]:
    r = get_redis()
    ids = await r.lrange(K_CONTEXT_LIST, 0, -1)
    items: list[ContextItem] = []
    for cid in ids:
        mapping = await r.hgetall(K_CONTEXT.format(id=cid))
        item = _safe_model(ContextItem, mapping, ctx="context") if mapping else None
        if item is not None:
            items.append(item)
    return items


async def get_context(item_id: str) -> ContextItem | None:
    mapping = await get_redis().hgetall(K_CONTEXT.format(id=item_id))
    if not mapping:
        return None
    return hash_to_model(ContextItem, mapping)


async def delete_context(item_id: str) -> bool:
    r = get_redis()
    async with r.pipeline(transaction=True) as pipe:
        pipe.delete(K_CONTEXT.format(id=item_id))
        pipe.lrem(K_CONTEXT_LIST, 0, item_id)
        results = await pipe.execute()
    return bool(results[0])


# ---------------------------------------------------------------------------
# Embedding cache
# ---------------------------------------------------------------------------


def _encode_embedding(vector: list[float]) -> str:
    """Pack floats as little-endian float32, base64-encoded (~4x smaller than JSON).

    The client runs with decode_responses=True, so the value must be text —
    base64 keeps it UTF-8 safe while storing 4 bytes/float instead of ~12 chars.
    """
    packed = struct.pack(f"<{len(vector)}f", *vector)
    return base64.b64encode(packed).decode("ascii")


def _decode_embedding(raw: str) -> list[float] | None:
    """Decode a cached embedding, tolerating legacy JSON-encoded values."""
    if raw.startswith("["):  # legacy json.dumps(vector) entries
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None
    try:
        packed = base64.b64decode(raw)
        return list(struct.unpack(f"<{len(packed) // 4}f", packed))
    except (ValueError, struct.error):
        return None


async def get_cached_embedding(text_hash: str) -> list[float] | None:
    raw = await get_redis().get(K_EMB.format(hash=text_hash))
    if raw is None:
        return None
    return _decode_embedding(raw)


async def set_cached_embedding(text_hash: str, vector: list[float]) -> None:
    await get_redis().set(
        K_EMB.format(hash=text_hash),
        _encode_embedding(vector),
        ex=get_config().embedding_cache_ttl,
    )


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def _default_settings() -> Settings:
    cfg = get_config()
    return Settings(
        sources_enabled=cfg.sources_enabled,
        vector_threshold=cfg.vector_threshold,
        title_gate_threshold=cfg.title_gate_threshold,
        poll_interval_seconds=cfg.poll_interval_seconds,
    )


async def get_settings() -> Settings:
    """Load user settings, seeding from env config on first access.

    Corrupt stored settings fall back to env-derived defaults rather than
    breaking every route that reads settings (the whole pipeline does).
    """
    mapping = await get_redis().hgetall(K_SETTINGS)
    if not mapping:
        settings = _default_settings()
        await put_settings(settings)
        return settings
    parsed = _safe_model(Settings, mapping, ctx="settings")
    return parsed if parsed is not None else _default_settings()


async def put_settings(settings: Settings) -> None:
    await get_redis().hset(K_SETTINGS, mapping=model_to_hash(settings))


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


async def get_metrics() -> Metrics:
    """Assemble metrics from the scalar hash plus the two atomic counter hashes."""
    r = get_redis()
    mapping = await r.hgetall(K_METRICS)
    by_label = await r.hgetall(K_METRICS_LABELS)
    by_source = await r.hgetall(K_METRICS_SOURCES)

    labels = {k: int(v) for k, v in by_label.items()}
    sources = {k: int(v) for k, v in by_source.items()}
    data: dict[str, Any] = dict(mapping)  # scalar counters as strings; pydantic coerces
    data["by_label"] = labels
    data["by_source"] = sources
    try:
        return Metrics.model_validate(data)
    except Exception:  # noqa: BLE001 — corrupt scalar field shouldn't hide counts
        logger.warning("corrupt metrics scalars; returning counters only", exc_info=True)
        return Metrics(by_label=labels, by_source=sources)


async def incr_metric(field: str, amount: int = 1) -> None:
    """Atomically bump a scalar counter. Best-effort: never raises into callers."""
    try:
        await get_redis().hincrby(K_METRICS, field, amount)
    except RedisError:
        logger.warning("metric incr failed for %s", field, exc_info=True)


async def set_metric(field: str, value: object) -> None:
    """Set a gauge-style metric field (e.g. last-run duration). Best-effort."""
    try:
        await get_redis().hset(K_METRICS, field, str(value))
    except RedisError:
        logger.warning("metric set failed for %s", field, exc_info=True)


async def incr_label(label: str) -> None:
    """Atomic per-label counter (HINCRBY) — safe under concurrent screening."""
    try:
        await get_redis().hincrby(K_METRICS_LABELS, label, 1)
    except RedisError:
        logger.warning("label metric incr failed for %s", label, exc_info=True)


async def incr_source(source: str) -> None:
    """Atomic per-source counter (HINCRBY) — safe under concurrent screening."""
    try:
        await get_redis().hincrby(K_METRICS_SOURCES, source, 1)
    except RedisError:
        logger.warning("source metric incr failed for %s", source, exc_info=True)


# ---------------------------------------------------------------------------
# Last-run tracking
# ---------------------------------------------------------------------------


async def get_last_run() -> datetime | None:
    raw = await get_redis().get(K_LAST_RUN)
    if not raw:
        return None
    return datetime.fromisoformat(raw)


async def set_last_run(when: datetime | None = None) -> None:
    """Record the tick timestamp. Best-effort: a miss just re-overlaps next tick
    (dedup absorbs it), so this must not raise into the ingestion loop."""
    iso = when.isoformat() if when else _now_iso()
    try:
        r = get_redis()
        await r.set(K_LAST_RUN, iso)
        await r.hset(K_METRICS, "last_run", iso)
    except RedisError:
        logger.warning("failed to persist last_run", exc_info=True)


async def purge_workspace_vectors(tenant_id):
    client = get_redis()
    await client.delete("baskr:diagnostics:tenant:" + tenant_id)
    for pattern in ("baskr:ctxvec:*", "baskr:papervec:*", "baskr:space:*:ctxvec:*", "baskr:space:*:papervec:*"):
        async for key in client.scan_iter(match=pattern, count=128):
            if await client.hget(key, "tenant_id") == tenant_id:
                await client.delete(key)
