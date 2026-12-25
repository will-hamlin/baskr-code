"""
Connection / dependency health checks for the dev dashboard.

Every check returns a uniform dict so the frontend can render them
identically:

    {
      "name":      str,              # human label
      "status":    "ok" | "degraded" | "down" | "unconfigured",
      "detail":    str,              # short human explanation
      "latency_ms": float | None,    # round-trip time when a call was made
    }

Checks never raise — a dependency being down is the normal, expected case for
a status dashboard, so every failure is caught and reported as data.
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from app.config import Config
from app.storage.redis_client import get_redis

# How long to wait on any single network probe before calling it "down".
PROBE_TIMEOUT = 5.0

# Lightweight reachability probes for each paper source. We hit a cheap,
# low-cost endpoint and only care that the service answers.
SOURCE_PROBES: dict[str, str] = {
    "pubmed": "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/einfo.fcgi?retmode=json",
    "arxiv": "http://export.arxiv.org/api/query?search_query=all:test&max_results=1",
    "biorxiv": "https://api.biorxiv.org/details/biorxiv/2024-01-01/2024-01-02/0",
    "medrxiv": "https://api.medrxiv.org/details/medrxiv/2024-01-01/2024-01-02/0",
    "openalex": "https://api.openalex.org/works?per-page=1",
    "chemrxiv": "https://chemrxiv.org/engage/chemrxiv/public-api/v1/items?limit=1",
}


def _result(
    name: str,
    status: str,
    detail: str,
    latency_ms: float | None = None,
) -> dict[str, Any]:
    return {
        "name": name,
        "status": status,
        "detail": detail,
        "latency_ms": round(latency_ms, 1) if latency_ms is not None else None,
    }


async def check_redis() -> dict[str, Any]:
    """PING Redis and confirm the RediSearch module is loaded (vector indexes)."""
    r = get_redis()
    start = time.perf_counter()
    try:
        await r.ping()
        latency = (time.perf_counter() - start) * 1000
    except Exception as exc:  # noqa: BLE001 — report any failure as data
        return _result("Redis", "down", f"Unreachable: {type(exc).__name__}: {exc}")

    # Confirm the search module exists — plain Redis can't host the vector index.
    try:
        modules = await r.execute_command("MODULE", "LIST")
        names = {
            str(m[1]).lower()
            for m in modules
            if isinstance(m, (list, tuple)) and len(m) >= 2
        }
        has_search = any("search" in n for n in names)
    except Exception:  # noqa: BLE001
        has_search = False

    if has_search:
        try:
            memory = await r.info("memory")
            used = int(memory.get("used_memory", 0))
            limit = int(memory.get("maxmemory", 0))
            policy = str(memory.get("maxmemory_policy", "unknown"))
            warnings = []
            if limit <= 0:
                warnings.append("no maxmemory limit configured")
            elif used / limit >= 0.8:
                warnings.append(f"memory at {used / limit:.0%} of limit")
            # Only embedding cache keys have TTLs. Evicting context vectors can
            # silently reduce screening recall, so allkeys policies are unsafe.
            if policy != "volatile-lru":
                warnings.append(f"policy {policy}; recommend volatile-lru for cache-only eviction")
            result = _result(
                "Redis", "degraded" if warnings else "ok",
                "; ".join(warnings) if warnings else "Connected · RediSearch loaded · memory bounded",
                latency,
            )
            result["memory"] = {"used_bytes": used, "limit_bytes": limit, "policy": policy}
            return result
        except Exception:
            return _result("Redis", "degraded", "RediSearch loaded; memory policy unavailable", latency)
    return _result(
        "Redis",
        "degraded",
        "Connected, but RediSearch module missing (need redis-stack)",
        latency,
    )


async def check_postgres(config: Config) -> dict[str, Any]:
    """Probe the durable Postgres store: connect and run ``SELECT 1``.

    Reports ``unconfigured`` when ``DATABASE_URL`` is unset. Because Postgres is
    a hard requirement at boot, a ``down`` result here means the app should not
    be considered healthy — the dashboard surfaces that as data.
    """
    if not config.database_url:
        return _result("Postgres", "unconfigured", "DATABASE_URL not set")

    # Imported lazily: db.py imports asyncpg at module load, and the app must
    # stay importable in environments where the durable driver isn't installed
    # (e.g. Redis-only unit tests). Only pull it in when actually probing PG.
    from app.storage import db

    start = time.perf_counter()
    try:
        ok = await db.ping()
        latency = (time.perf_counter() - start) * 1000
    except Exception as exc:  # noqa: BLE001 — report any failure as data
        return _result("Postgres", "down", f"Unreachable: {type(exc).__name__}: {exc}")

    if ok:
        return _result("Postgres", "ok", "Connected · durable store ready", latency)
    return _result("Postgres", "down", "Ping returned no result", latency)


async def _check_keyed_http(
    name: str,
    api_key: str,
    url: str,
    headers: dict[str, str],
) -> dict[str, Any]:
    """Shared logic for OpenAI/Anthropic: verify key presence then auth."""
    if not api_key:
        return _result(name, "unconfigured", "API key not set")

    start = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=PROBE_TIMEOUT) as client:
            resp = await client.get(url, headers=headers)
        latency = (time.perf_counter() - start) * 1000
    except Exception as exc:  # noqa: BLE001
        return _result(name, "down", f"Unreachable: {type(exc).__name__}")

    if resp.status_code == 200:
        return _result(name, "ok", "Authenticated", latency)
    if resp.status_code in (401, 403):
        return _result(name, "degraded", "Reachable but key rejected (401/403)", latency)
    return _result(name, "degraded", f"Reachable · HTTP {resp.status_code}", latency)


async def check_openai(config: Config) -> dict[str, Any]:
    """Validate the OpenAI key with a cost-free GET /v1/models."""
    return await _check_keyed_http(
        "OpenAI",
        config.openai_api_key,
        "https://api.openai.com/v1/models",
        {"Authorization": f"Bearer {config.openai_api_key}"},
    )


async def check_anthropic(config: Config) -> dict[str, Any]:
    """Validate the Anthropic key with a cost-free GET /v1/models."""
    return await _check_keyed_http(
        "Anthropic",
        config.anthropic_api_key,
        "https://api.anthropic.com/v1/models",
        {
            "x-api-key": config.anthropic_api_key,
            "anthropic-version": "2023-06-01",
        },
    )


async def check_source(name: str, enabled: bool) -> dict[str, Any]:
    """Probe a single paper source for reachability.

    Disabled sources are reported as ``unconfigured`` rather than probed so the
    dashboard reflects what the ingestion loop will actually poll.
    """
    label = name.capitalize()
    if not enabled:
        return _result(label, "unconfigured", "Disabled in SOURCES_ENABLED")

    url = SOURCE_PROBES.get(name)
    if not url:
        return _result(label, "unconfigured", "No probe configured")

    start = time.perf_counter()
    try:
        async with httpx.AsyncClient(
            timeout=PROBE_TIMEOUT, follow_redirects=True
        ) as client:
            resp = await client.get(url)
        latency = (time.perf_counter() - start) * 1000
    except Exception as exc:  # noqa: BLE001
        return _result(label, "down", f"Unreachable: {type(exc).__name__}")

    if resp.status_code < 400:
        return _result(label, "ok", f"Reachable · HTTP {resp.status_code}", latency)
    return _result(label, "degraded", f"HTTP {resp.status_code}", latency)
