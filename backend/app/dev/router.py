"""
Dev dashboard API + page.

Routes (mounted under the app in main.py, in every environment):
  GET /dev                 — single-page dashboard UI (static shell, no data;
                             404s where the page isn't bundled, e.g. prod images)
  GET /api/dev/status      — connection statuses for every dependency  [auth]
  GET /api/dev/metrics     — pipeline metrics + queue sizes from Redis  [auth]

The two JSON endpoints require a bearer token (`require_operator`) — the dashboard
is served/run locally and attaches the operator's token, so the live backend
only ever exposes authenticated status data (deploy playbook: authenticated
status view). The `/dev` page route stays open: it's a data-less static shell
loaded by browser navigation (which can't carry a bearer header), and it fetches
nothing until given a token.

This module is intentionally self-contained and reads through the same storage
layer the pipeline writes to, so the dashboard reflects real, live data.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse, JSONResponse, Response

from app.auth import require_operator
from app.config import get_config
from app.dev import checks
from app.models import DEFAULT_TENANT_ID
from app.storage import store
from app.storage.redis_client import (
    K_LAST_RUN,
    K_METRICS,
    K_METRICS_LABELS,
    get_redis,
)

router = APIRouter()

# One canonical dashboard artifact is copied into Vercel builds from the Vite
# public directory and served by the backend during local development. It stays
# outside the backend Docker build context, so the server image exposes only the
# authenticated JSON endpoints below.
_PAGE = (
    Path(__file__).resolve().parents[3]
    / "frontend"
    / "user-platform"
    / "public"
    / "dev"
    / "index.html"
)

# Maps the dashboard's expected counter keys → the field names the pipeline
# actually writes into baskr:metrics. Keeps the UI stable across naming.
COUNTER_MAP: dict[str, str] = {
    "papers_scanned": "papers_scanned",
    "papers_flagged": "papers_flagged",
    "papers_discarded_prefilter": "discarded_prefilter",
    "papers_discarded_llm": "discarded_llm",
    "abstracts_resolved_real": "abstracts_resolved_real",
    "abstracts_resolved_synthetic": "abstracts_resolved_synthetic",
}

LABEL_FIELDS = ["ANSWERS", "EXTENDS", "CONTRADICTS", "BACKGROUND"]


@router.get("/dev", include_in_schema=False)
async def dev_page() -> Response:
    """Serve the static single-page dashboard."""
    if not _PAGE.is_file():
        return JSONResponse(
            status_code=404,
            content={
                "detail": "dev dashboard UI is not bundled in this deployment; "
                "the /api/dev/* endpoints remain available"
            },
        )
    return FileResponse(_PAGE, media_type="text/html")


@router.get("/api/dev/status", dependencies=[Depends(require_operator)])
async def dev_status() -> JSONResponse:
    """Run every dependency check concurrently and return a combined snapshot."""
    config = get_config()

    source_checks = [
        checks.check_source(name, name in config.sources_enabled)
        for name in checks.SOURCE_PROBES
    ]

    results = await asyncio.gather(
        checks.check_postgres(config),
        checks.check_redis(),
        checks.check_openai(config),
        checks.check_anthropic(config),
        *source_checks,
    )

    infra = list(results[:4])
    sources = list(results[4:])

    overall = "ok"
    for group in (infra, sources):
        for c in group:
            if c["status"] == "down":
                overall = "down"
            elif c["status"] == "degraded" and overall != "down":
                overall = "degraded"

    return JSONResponse(
        {
            "overall": overall,
            "infrastructure": infra,
            "sources": sources,
            "config": {
                "redis_url": _redact_redis(config.redis_url),
                "poll_interval_seconds": config.poll_interval_seconds,
                "vector_threshold": config.vector_threshold,
                "sources_enabled": config.sources_enabled,
                "pdf_handling": "temporary processing only; no retained paper files",
            },
        }
    )


@router.get("/api/dev/metrics", dependencies=[Depends(require_operator)])
async def dev_metrics() -> JSONResponse:
    """Read pipeline counters (Redis) + queue sizes (Postgres durable store)."""
    r = get_redis()
    try:
        raw, labels_raw, last_run = await asyncio.gather(
            r.hgetall(K_METRICS),
            r.hgetall(K_METRICS_LABELS),
            r.get(K_LAST_RUN),
        )
    except Exception as exc:  # noqa: BLE001 — surface, don't crash the dashboard
        return JSONResponse(
            {
                "redis_ok": False,
                "error": f"{type(exc).__name__}: {exc}",
                "counters": {k: 0 for k in COUNTER_MAP},
                "labels": {label: 0 for label in LABEL_FIELDS},
                "queues": {},
                "last_run": None,
                "flag_rate": 0.0,
            }
        )

    # Queue sizes live in the durable store (Postgres), not Redis. A durable
    # outage here shouldn't blank out the working-layer counters above, so this
    # is guarded separately and degrades to zeros with an error flag.
    try:
        flagged_n, archive_n, context_n, seen_n = await asyncio.gather(
            store.count_flagged(DEFAULT_TENANT_ID),
            store.list_archive(DEFAULT_TENANT_ID),
            store.list_context(DEFAULT_TENANT_ID),
            store.count_seen(),
        )
        archive_n = len(archive_n)
        context_n = len(context_n)
        postgres_ok = True
        postgres_error = None
    except Exception as exc:  # noqa: BLE001 — surface, don't crash the dashboard
        flagged_n = archive_n = context_n = seen_n = 0
        postgres_ok = False
        postgres_error = f"{type(exc).__name__}: {exc}"

    raw = raw or {}
    labels_raw = labels_raw or {}
    counters = {ui: _as_int(raw.get(field)) for ui, field in COUNTER_MAP.items()}
    labels = {label: _as_int(labels_raw.get(label)) for label in LABEL_FIELDS}

    scanned = counters["papers_scanned"]
    flagged = counters["papers_flagged"]

    return JSONResponse(
        {
            "redis_ok": True,
            "postgres_ok": postgres_ok,
            "postgres_error": postgres_error,
            "counters": counters,
            "labels": labels,
            "queues": {
                "flagged_pending": flagged_n,
                "archived": archive_n,
                "context_items": context_n,
                "seen_dois": seen_n,
            },
            "last_run": last_run,
            "last_run_duration_s": _as_float(raw.get("last_run_duration_s")),
            "flag_rate": round(flagged / scanned, 4) if scanned else 0.0,
        }
    )


def _as_int(v: Any) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _as_float(v: Any) -> float | None:
    try:
        return round(float(v), 2)
    except (TypeError, ValueError):
        return None


def _redact_redis(url: str) -> str:
    """Strip any password from the Redis URL before showing it in the UI."""
    if "@" in url and "//" in url:
        scheme, rest = url.split("//", 1)
        creds, host = rest.split("@", 1)
        user = creds.split(":", 1)[0]
        return f"{scheme}//{user}:***@{host}" if ":" in creds else url
    return url
