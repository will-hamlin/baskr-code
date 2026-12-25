"""Authenticated setup observations. GET never contacts a provider."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Depends

from . import embeddings, llm, vector_store
from .auth import TenantId, is_operator, require_operator
from .config import get_config
from .observations import cause, observed, read
from .pipeline.ingestion_loop import scheduler
from .storage import store

router = APIRouter(prefix="/api/setup")
FIX = {
    "auth": "Replace the provider key and restart baskr.",
    "quota": "Add credit to the provider account.",
    "rate limit": "Wait for the provider limit to reset.",
    "network": "Check your connection to the service.",
    "service": "Check the service status and retry.",
}


@router.get("/status")
async def status(tenant_id: TenantId, operator: bool = Depends(is_operator)):
    checks = []

    def add(id, status, explanation, remedy, **details):
        checks.append(
            dict(
                id=id, status=status, explanation=explanation, remedy=remedy, **details
            )
        )

    try:
        items = await store.list_context(tenant_id)
        add(
            "context",
            "ok" if items else "warning",
            f"Your workspace has {len(items)} research context items.",
            "Add research context in Lab context.",
            count=len(items),
        )
    except Exception:
        add(
            "context",
            "unknown",
            "Your context could not be loaded.",
            "Check the database connection.",
        )
    if not operator:
        counts = await read("tenant:" + tenant_id)
        add("counts", "ok" if counts else "unknown", "Latest workspace screening counts.",
            "Wait for the next scheduled check.",
            **{key: counts[key] for key in ("time", "passed_prefilter", "classified", "flagged", "discarded", "pending", "errors") if key in counts})
        return {"checks": checks}

    for name, ping in (("database", store.ping_durable), ("redis", store.ping_working)):
        try:
            up = await ping()
        except Exception:
            up = False
        add(
            name,
            "ok" if up else "error",
            f"The {name} service is {'reachable' if up else 'unreachable'}.",
            f"Start the {name} service and check its connection URL.",
        )

    try:
        indexes = await store.search_indexes()
        search = True
    except Exception:
        search = False
    add(
        "redis_search",
        "ok" if search else "error",
        f"Redis Search is {'available' if search else 'unavailable'}.",
        "Start redis/redis-stack-server and restart baskr.",
    )
    for name, index in (
        ("context_index", vector_store._space_name(vector_store.CONTEXT_INDEX)),
        ("papers_index", vector_store._space_name(vector_store.PAPERS_INDEX)),
    ):
        if search and index not in indexes:
            pending = name == "papers_index"
            add(
                name,
                "warning" if pending else "error",
                f"The {name.replace('_', ' ')} does not exist yet.",
                "Flagging the first paper creates this index automatically."
                if pending
                else "Restart baskr to rebuild the context index.",
                exists=False,
            )
            continue
        try:
            size = await store.index_size(index)
            add(
                name,
                "warning" if not size and name == "context_index" else "ok",
                f"The {name.replace('_', ' ')} contains {size} entries.",
                "Add research context or restart baskr to rebuild the index.",
                exists=True,
                count=size,
            )
        except Exception:
            add(
                name,
                "error" if name == "context_index" and search else "unknown",
                f"The {name.replace('_', ' ')} could not be read.",
                "Check Redis Search and restart baskr.",
            )
    cfg = get_config()
    for name, configured in (
        ("embedding", cfg.embedding_provider == "ollama" or cfg.openai_api_key),
        ("classification", cfg.anthropic_api_key),
    ):
        data = await read(name)
        state = data.get("outcome", "unknown") if configured else "error"
        reason = data.get("cause", "service")
        message = (
            {
                "unknown": "has no recorded call",
                "ok": "last succeeded",
                "error": f"last failed ({reason})",
            }[state]
            if configured
            else "needs an API key"
        )
        add(
            name,
            state,
            f"The {name} provider {message}.",
            FIX.get(reason, FIX["service"])
            if configured and state == "error"
            else "Use Test now to check the configured provider."
            if configured
            else f"Set {'OPENAI' if name == 'embedding' else 'ANTHROPIC'}_API_KEY and restart baskr.",
            **data,
        )
    try:
        settings = await store.get_settings()
        for name in settings.sources_enabled:
            data = await read("source:" + name)
            error = data.get("error")
            source_fix = {
                "auth": "Check the source credentials or disable this source in Settings.",
                "blocked": "Disable the blocked source in Settings or check access from your network.",
            }.get(
                error, FIX.get(error, "Check the source settings and try the next run.")
            )
            message = (
                f"failed ({error})"
                if error
                else f"returned {data['count']} papers"
                if data
                else "has no recorded fetch"
            )
            add(
                "source:" + name,
                "error" if error else "ok" if data else "unknown",
                f"{name.value} {message}.",
                source_fix,
                **data,
            )
    except Exception:
        add(
            "sources",
            "unknown",
            "Enabled sources could not be loaded.",
            "Check the database connection.",
        )
    job = scheduler.scheduler.get_job("baskr-ingest")
    next_run = getattr(job, "next_run_time", None)
    running = bool(scheduler.scheduler.running and next_run)
    add(
        "scheduler",
        "ok" if running else "error",
        f"Scheduled monitoring is {'running' if running else 'stopped'}.",
        "Restart the backend to start scheduled monitoring.",
        next_run=next_run,
    )
    tick = await read("tick")
    outcome = tick.get("outcome")
    add(
        "tick",
        {"ok": "ok", "error": "error", "skipped_no_context": "warning"}.get(
            outcome, "unknown"
        ),
        {
            None: "Waiting for the first check.",
            "error": "The last check encountered an error.",
            "ok": "The last check finished.",
            "skipped_no_context": "The last check skipped screening because no context was available.",
        }[outcome],
        "Review the source and provider checks."
        if outcome != "skipped_no_context"
        else "Add research context.",
        **tick,
    )
    counts = await read("tenant:" + tenant_id)
    if counts.get("time") != tick.get("time"):
        counts = {}
    add(
        "counts",
        "ok" if counts else "unknown",
        "Your screening counts are available."
        if counts
        else "There are no screening counts for your workspace yet.",
        "Wait for the next scheduled check.",
        **counts,
    )
    return {"checks": checks}


@observed("classification")
async def _test_classifier():
    await (
        llm.get_client()
        .with_options(max_retries=0)
        .messages.create(
            model=get_config().classify_model,
            max_tokens=1,
            messages=[{"role": "user", "content": "Hi"}],
        )
    )


@router.post("/test/{provider}", dependencies=[Depends(require_operator)])
async def test_provider(
    provider: Literal["embedding", "classification"], tenant_id: TenantId
):
    try:
        reserved = await store.reserve_provider_test(provider)
    except Exception:
        raise HTTPException(503, "Start Redis before testing a provider.") from None
    if not reserved:
        raise HTTPException(429, "Wait one minute before testing again.")
    try:
        if provider == "embedding":
            await embeddings._embed_uncached(["test"], retries=0)
        else:
            await _test_classifier()
    except Exception as exc:
        return {"outcome": "error", "cause": cause(exc)}
    return {"outcome": "ok"}
