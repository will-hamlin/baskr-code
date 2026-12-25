"""
FastAPI entry point.

Routes:
  GET  /api/health            — liveness check
  GET  /api/server/info       — public server discovery for clients
  GET  /api/auth/session      — validate token + return current tenant
  GET  /api/papers/flagged    — paginated queue of flagged papers for dashboard
  POST /api/papers/{id}/save  — move paper to archive
  GET  /api/papers/archive    — saved papers
  GET  /api/context           — current user context items
  POST /api/context/text      — add free-text context entry (auto-triggers backfill)
  POST /api/context/pdf       — upload PDF, extract context via LLM (returns candidates)
  POST /api/context/{id}/backfill — retrospectively search prior work for one item
  DELETE /api/context/{id}    — remove a context item
  GET  /api/metrics           — pipeline performance stats
  GET  /api/settings          — current settings
  PUT  /api/settings          — update settings
  POST /api/ingest/run        — trigger one ingestion tick now (manual)
  POST /api/search            — semantic search over flagged/archived papers
  GET  /api/profile           — lab profile (derived from context items)
  POST /api/profile/memory    — add a profile memory item

Dev tooling (mounted in every environment):
  GET  /dev                   — dev dashboard page (data-less static shell; 404s
                                where not bundled, e.g. prod images)
  GET  /api/dev/status        — dependency health snapshot   [bearer token]
  GET  /api/dev/metrics       — pipeline metrics + queue sizes [bearer token]

Hardening (deploy playbook Phase 1): every /api/* data route requires a
bearer token (auth.py) — including /api/dev/*; CORS is restricted to
CORS_ALLOWED_ORIGINS; AUTH_DISABLED=true serves loopback hosts and origins only;
the money endpoints are rate-limited (ratelimit.py);
production drops the auto-docs (/docs, /redoc, /openapi.json).

Background tasks:
  - ingestion_loop: polls all sources on a configurable interval (APScheduler)
"""

from __future__ import annotations

import logging
import asyncio
from contextlib import asynccontextmanager

from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from slowapi.errors import RateLimitExceeded
from starlette.datastructures import UploadFile

import anthropic
import asyncpg
import httpx
import openai

from . import llm, vector_store
from .auth import workspace_background, workspace_write, TenantId, resolve_tenant, require_operator, is_operator
from .config import LOOPBACK_HOSTS, PROTOCOL_VERSION, get_config, normalize_origin, parse_origin
from .quotas import reserve
from .workspace import router as workspace_router
from .dev.router import router as dev_router
from .embeddings import embed
from .models import ContextItem, ContextType, Settings, TenantSettings
from .pipeline import backfill, ingestion_loop, questions
from .request_limits import RequestBodyLimit
from .ratelimit import expensive_limit, ingest_limit, limiter, public_default_limit, rate_limit_handler
from .storage import redis_client as rc
from .storage import store

logger = logging.getLogger("baskr.api")


async def rebuild_context_index() -> None:
    """Recompute the shared context vector index from the durable source.

    Loads EVERY tenant's context into the one index — each entry carries its
    owner's tenant_id TAG, so searches can span all tenants (the Step-4 fan-out)
    or be scoped to one. Full rebuild is intentional: the index is small.
    """
    items = await store.list_all_context()
    await vector_store.build_context_index(items)
    if items:
        ingestion_loop.scheduler.context_ready()
    else:
        ingestion_loop.scheduler.waiting_for_context = True


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = get_config()
    if cfg.auth_disabled:
        logger.warning("AUTH_DISABLED=true: anyone who can reach baskr has workspace access. Publish on loopback only.")
        if cfg.is_production:
            raise RuntimeError("AUTH_DISABLED=true is forbidden in production")

    # Durable store first, as a hard requirement: if DATABASE_URL is unset or
    # Postgres is unreachable, this raises and boot aborts. The system of record
    # must be present before we accept traffic.
    await store.startup()

    # Seed settings + rebuild the context vector index from the durable store,
    # then start the ingestion scheduler. The app must still come up to serve
    # /api/health (and recover) even if Redis is down at boot.
    for pending in await store.pending_erasures():
        await store.finish_erasure(pending['id'])
    search_missing = False
    try:
        await store.get_settings()
        from redis.exceptions import ResponseError
        try:
            await store.search_indexes()
        except ResponseError as exc:
            if "unknown command" not in str(exc).lower():
                raise
            search_missing = True
            logger.error("Redis Search is unavailable. Use the redis/redis-stack-server image and restart baskr.")
        else:
            logging.getLogger('uvicorn.error').info('Redis Search capability check passed')
            async with store.work_fence():
                await rebuild_context_index()
    except Exception:  # noqa: BLE001
        logger.error("could not seed settings/context index at startup (redis down?)")
    try:
        if not search_missing:
            digest_delivery.register(ingestion_loop.scheduler.scheduler)
            await ingestion_loop.scheduler.start()
    except Exception:  # noqa: BLE001 — API should still serve if scheduler can't start
        logger.error("ingestion scheduler failed to start")
    async def recover():
        while True:
            try:
                async with store.work_fence():
                    await vector_store.recover_papers()
                return
            except Exception:
                logger.error("paper index recovery failed; retrying in 60 seconds")
                await asyncio.sleep(60)

    recovery = asyncio.create_task(recover()) if not search_missing else None
    yield
    if recovery:
        recovery.cancel()
        await asyncio.gather(recovery, return_exceptions=True)
    try:
        ingestion_loop.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        logger.error("scheduler shutdown failed")
    await store.shutdown()


_cfg = get_config()

# Production trims the public surface (deploy playbook 1d): FastAPI's auto-docs
# leak the full route/schema map, so they're disabled outside dev.
app = FastAPI(
    dependencies=[Depends(public_default_limit)],
    title="baskr",
    lifespan=lifespan,
    docs_url=None if _cfg.is_production else "/docs",
    redoc_url=None if _cfg.is_production else "/redoc",
    openapi_url=None if _cfg.is_production else "/openapi.json",
)

# Rate limiting (deploy playbook 1c): the limiter must be reachable via app.state
# for the per-route decorators and dependency-based default limits.
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, rate_limit_handler)

# CORS (deploy playbook 1b): only the configured frontend origin(s) — no wildcard.
# Clients send bearer tokens, never cookies, so credentials stay off.
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cfg.cors_allowed_origins,
    allow_origin_regex=_cfg.cors_allowed_origin_regex or None,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Retry-After", "Content-Disposition", "X-Request-ID"],
)


def _open_mode_host_allowed(request: Request) -> bool:
    hosts = request.headers.getlist("host")
    if len(hosts) != 1 or "/" in hosts[0]:
        return False
    try:
        host = parse_origin(f"http://{hosts[0]}")[1]
    except ValueError:
        return False
    # Starlette's TestClient sends this host name; accept it only in-process.
    in_process = request.client is None or request.client.host == "testclient"
    return host in LOOPBACK_HOSTS or (host == "testserver" and in_process)


def _open_mode_origin_allowed(request: Request, allowed: list[str]) -> bool:
    origins = request.headers.getlist("origin")
    if not origins:
        # Browsers may omit Origin but still send fetch metadata. Neither header
        # means a non-browser client, which cannot be tricked by a web page.
        return request.headers.get("sec-fetch-site", "none").lower() in ("same-origin", "none")
    try:
        listed = {normalize_origin(origin) for origin in allowed}
        return all(parse_origin(origin)[1] in LOOPBACK_HOSTS and normalize_origin(origin) in listed
                   for origin in origins)
    except ValueError:
        return False


@app.middleware("http")
async def protect_open_mode(request: Request, call_next):
    """Keep web pages away from a server that runs without authentication.

    Publishing on loopback does not stop a page in the user's own browser. The
    Host check blocks DNS rebinding; the origin check blocks cross-site writes,
    including simple requests that never trigger a CORS preflight.
    """
    cfg = get_config()
    if cfg.auth_disabled:
        if not _open_mode_host_allowed(request):
            return JSONResponse(
                {"detail": "Only loopback hosts are allowed while authentication is disabled."}, status_code=403)
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and not _open_mode_origin_allowed(
                request, cfg.cors_allowed_origins):
            return JSONResponse(
                {"detail": "Cross-origin request blocked while authentication is disabled."}, status_code=403)
    return await call_next(request)


# Developer dashboard — live connection statuses + pipeline metrics.
# Mounted in every environment: the two /api/dev/* JSON endpoints are bearer-token
# gated (see dev/router.py), so the operator's dashboard can read the live backend
# with a token while nothing status-related is exposed unauthenticated. The /dev
# page itself is a data-less static shell (404s in prod images that don't bundle
# it). Only the auto-docs are dropped in production (below).
from .first_session import router as first_session_router
from . import digest_delivery
from .workspace_data import build_revision, require_disclosure, router as workspace_data_router

app.include_router(workspace_data_router)
app.include_router(digest_delivery.router)
app.include_router(workspace_router)
app.include_router(first_session_router)
from .setup_status import router as setup_router
app.include_router(setup_router)
app.include_router(dev_router)


@app.get("/", include_in_schema=False)
async def root():
    # In production the operations dashboard is served by Vercel, so expose only
    # a minimal service banner here. In local development, send people to the
    # backend-served copy of the same dashboard for convenience.
    if _cfg.is_production:
        return JSONResponse({"service": "baskr", "status": "ok"})
    return RedirectResponse(url="/dev")


@app.exception_handler(store.FenceTimeout)
async def workspace_busy(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=503, headers={"Retry-After": "5"})


@app.exception_handler(httpx.HTTPError)
@app.exception_handler(anthropic.APIError)
@app.exception_handler(openai.APIError)
async def upstream_unavailable(request, exc):
    return JSONResponse({"detail": "Upstream service unavailable"}, status_code=502)


@app.exception_handler(RedisError)
async def _redis_unavailable(request: Request, exc: RedisError):
    """Turn a storage-layer outage into a clean, retryable 503 (not a 500)."""
    logger.error("redis error serving %s", request.scope["route"].path)
    return JSONResponse(
        status_code=503,
        content={"detail": "storage temporarily unavailable, retry shortly"},
        headers={"Retry-After": "5"},
    )


@app.exception_handler(asyncpg.PostgresError)
async def _postgres_unavailable(request: Request, exc: asyncpg.PostgresError):
    """Turn a durable-store outage into a clean, retryable 503 (not a 500).

    Scoped to asyncpg's own exception hierarchy (not bare OSError/ConnectionError)
    so unrelated processing errors elsewhere in the app
    aren't mislabeled as a Postgres outage.
    """
    logger.error("postgres error serving %s", request.scope["route"].path)
    return JSONResponse(
        status_code=503,
        content={"detail": "durable storage temporarily unavailable, retry shortly"},
        headers={"Retry-After": "5"},
    )


# ---------------------------------------------------------------------------
# Request/response bodies
# ---------------------------------------------------------------------------


class ContextTextIn(BaseModel):
    text: str
    type: ContextType = ContextType.NOTE


class ExtractedItem(BaseModel):
    type: str
    text: str


class ContextPdfOut(BaseModel):
    items: list[ExtractedItem]


class SearchIn(BaseModel):
    question: str
    limit: int = 20


class ProfileMemoryIn(BaseModel):
    kind: str
    text: str


# ---------------------------------------------------------------------------
# Authentication session
# ---------------------------------------------------------------------------


@app.get("/api/auth/session")
async def auth_session(tenant_id: TenantId, operator: bool = Depends(is_operator)):
    """Validate the bearer token and identify its tenant for the SPA.

    ``resolve_tenant`` has already authenticated the request. Returning only
    the tenant's public identity gives the frontend a cheap session bootstrap
    without exposing the stored token hash or making a data-heavy API call.
    """
    tenant = await store.get_tenant(tenant_id)
    if tenant is None:
        raise HTTPException(status_code=503, detail="authenticated tenant is unavailable")
    return {
        "tenant": {
            "id": tenant.id,
            "name": tenant.name,
            "kind": tenant.kind.value,
            "is_operator": operator,
        }
    }


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------


@app.get("/api/health")
async def health():
    """Liveness + dependency check.

    Reports ``degraded`` (HTTP 200) when Redis is unreachable so a load balancer
    can keep the process in rotation to serve cached/static responses while the
    self-healing client reconnects, rather than flapping the whole service.
    """
    # Postgres is a hard requirement — its absence means durable reads/writes
    # will 503, so it degrades overall status to "down", not just "degraded".
    postgres_ok = await store.ping_durable()
    redis_ok = await store.ping_working()
    scheduler_running = ingestion_loop.scheduler.scheduler.running

    if not postgres_ok:
        status = "down"
    elif not redis_ok:
        status = "degraded"
    else:
        status = "ok"

    return {
        "service": "baskr",
        "protocol_version": PROTOCOL_VERSION,
        "status": status,
        "postgres": "up" if postgres_ok else "down",
        "redis": "up" if redis_ok else "down",
        "scheduler": "running" if scheduler_running else "stopped",
    }


@app.get("/api/server/info")
def server_info():
    """Describe this server to a client that has not signed in yet.

    Public: return only what an operator publishes. Never add keys, connection
    strings or internal addresses here.
    """
    cfg = get_config()
    return {
        "service": "baskr",
        "protocol_version": PROTOCOL_VERSION,
        "server_name": cfg.server_name,
        "public_server_url": cfg.public_server_url,
        "version": cfg.app_version,
        "commit": cfg.build_commit or build_revision(),
        "auth_mode": "local_open" if cfg.auth_disabled else "token_and_invite",
        "invites_enabled": not cfg.auth_disabled,
        "embedding_provider": cfg.embedding_provider,
        "classification_provider": cfg.classification_provider,
        "classification_model": cfg.classify_model,
        "operator_name": cfg.operator_name,
        "operator_contact": cfg.operator_contact,
        "privacy_url": cfg.privacy_url,
        "terms_url": cfg.terms_url,
        "source_url": cfg.source_url,
    }


# ---------------------------------------------------------------------------
# Papers — durable (Postgres via the storage facade).
# ---------------------------------------------------------------------------


@app.get("/api/papers/flagged")
async def flagged_papers(
    tenant_id: TenantId,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    sort: str = Query("recent", pattern="^(recent|discovery)$"),
):
    settings = await store.get_tenant_settings(tenant_id) or await store.get_settings()
    allowed = {label.value for label in settings.label_filter}
    papers = await store.list_flagged(tenant_id, offset=offset, limit=limit, sort=sort)
    visible = [p for p in papers if p.label.value in allowed]
    return {
        "items": [p.model_dump(mode="json") for p in visible],
        "offset": offset,
        "limit": limit,
        "total": await store.count_flagged(tenant_id),
    }


@app.post("/api/papers/{paper_id}/save")
async def save_paper(paper_id: str, tenant_id: TenantId):
    async with workspace_write(tenant_id):
        ok = await store.save_to_archive(tenant_id, paper_id)
        if not ok:
            raise HTTPException(status_code=404, detail="paper not found")
        await store.mark_reviewed(tenant_id, paper_id, True)
        # Flywheel: a save is positive relevance feedback. Best-effort — rows
        # flagged before the training log existed have nothing to attach to.
        try:
            await store.set_training_feedback(tenant_id, paper_id, "saved")
        except Exception:  # noqa: BLE001 — feedback is a signal, not the save itself
            logger.warning("could not record 'saved' feedback for %s", paper_id)
        return {"status": "saved", "id": paper_id}


@app.post("/api/papers/{paper_id}/dismiss")
async def dismiss_paper(paper_id: str, tenant_id: TenantId):
    """Dismiss a flagged paper: the user saw it and rejected it.

    Drops the row from the default feed and records negative relevance feedback
    in the flywheel training log — replacing the SPA's localStorage-only
    dismiss, which taught the pipeline nothing.
    """
    async with workspace_write(tenant_id):
        ok = await store.dismiss_flagged(tenant_id, paper_id)
        if not ok:
            raise HTTPException(status_code=404, detail="paper not found")
        try:
            await store.set_training_feedback(tenant_id, paper_id, "dismissed")
        except Exception:  # noqa: BLE001 — feedback is a signal, not the dismiss itself
            logger.warning("could not record 'dismissed' feedback for %s", paper_id)
        return {"status": "dismissed", "id": paper_id}


@app.get("/api/papers/archive")
async def archive(tenant_id: TenantId):
    papers = await store.list_archive(tenant_id)
    return {"items": [p.model_dump(mode="json") for p in papers]}


@app.delete("/api/papers/{paper_id}/save")
async def unsave_paper(paper_id: str, tenant_id: TenantId):
    # Idempotent removal: a second request has the same result as the first.
    async with workspace_write(tenant_id):
        await store.remove_from_archive(tenant_id, paper_id)
        return {"status": "removed", "id": paper_id}


class PaperNoteIn(BaseModel):
    note: str = Field(max_length=10000)


async def _require_paper(tenant_id: str, paper_id: str) -> None:
    if not (await store.get_flagged(tenant_id, paper_id) or await store.get_archived(tenant_id, paper_id)):
        raise HTTPException(status_code=404, detail="paper not found")


@app.get("/api/papers/{paper_id}/note")
async def get_paper_note(paper_id: str, tenant_id: TenantId):
    await _require_paper(tenant_id, paper_id)
    return {"note": await store.get_paper_note(tenant_id, paper_id)}


@app.put("/api/papers/{paper_id}/note")
async def put_paper_note(paper_id: str, body: PaperNoteIn, tenant_id: TenantId):
    await _require_paper(tenant_id, paper_id)
    async with workspace_write(tenant_id):
        await store.put_paper_note(tenant_id, paper_id, body.note)
        return {"note": body.note}


# ---------------------------------------------------------------------------
# Context — durable (Postgres via the storage facade). Each mutation rebuilds
# the Redis vector index from the durable store.
# ---------------------------------------------------------------------------


@app.get("/api/context")
async def get_context(tenant_id: TenantId):
    """Return the tenant's context, splitting the user's own items from the
    machine-synthesized open-question surface.

    ``items`` is the user-authored, editable context (what the manage-context UI
    lists). ``auto_questions`` is the read-only set baskr inferred from that
    context (auto_generated=True) — surfaced for transparency, not editing; they
    regenerate whenever the user's context changes.
    """
    all_items = await store.list_context(tenant_id)
    items = [c for c in all_items if not c.auto_generated]
    auto = [c for c in all_items if c.auto_generated]
    return {
        "items": [c.model_dump(mode="json") for c in items],
        "auto_questions": [c.model_dump(mode="json") for c in auto],
    }


def _maybe_schedule_backfill(background: BackgroundTasks, item: ContextItem) -> None:
    """Kick off a retrospective backfill for a newly-added context item.

    Runs in the background (via BackgroundTasks) so the add-context request
    returns immediately; the "possibly relevant prior papers" appear in the
    flagged feed as the job drains. Gated by both config flags so it can be
    turned off entirely without touching the routes.
    """
    cfg = get_config()
    if cfg.backfill_enabled and cfg.backfill_on_add:
        background.add_task(workspace_background, item.tenant_id, backfill.run_safe, item)


def _maybe_refresh_questions(background: BackgroundTasks, tenant_id: str) -> None:
    """Regenerate the tenant's auto-question surface after a context change.

    Runs in the background (best-effort) so the add/delete request returns
    immediately; gated by config so it can be turned off without touching routes.
    """
    if get_config().auto_questions_enabled:
        background.add_task(workspace_background, tenant_id, questions.run_safe, tenant_id)


@app.post("/api/context/text", dependencies=[Depends(require_disclosure)])
@limiter.limit(expensive_limit)
async def add_context_text(
    request: Request,
    body: ContextTextIn,
    background: BackgroundTasks,
    tenant_id: TenantId,
    defer_backfill: bool = False,
):
    async with workspace_write(tenant_id):
        if not body.text.strip():
            raise HTTPException(status_code=400, detail="text is required")
        item = ContextItem(text=body.text.strip(), type=body.type, tenant_id=tenant_id)
        await store.add_context(item)
        await rebuild_context_index()
        if not defer_backfill:
            _maybe_schedule_backfill(background, item)
        _maybe_refresh_questions(background, tenant_id)
        return item.model_dump(mode="json")


@app.put("/api/context/{item_id}", dependencies=[Depends(require_disclosure)])
@limiter.limit(expensive_limit)
async def edit_context(request: Request, item_id: str, body: ContextTextIn,
                       background: BackgroundTasks, tenant_id: TenantId):
    async with workspace_write(tenant_id):
        if not body.text.strip():
            raise HTTPException(status_code=400, detail="text is required")
        item = await store.update_context(tenant_id, item_id, body.text.strip(), body.type)
        if item is None:
            raise HTTPException(status_code=404, detail="editable context item not found")
        await rebuild_context_index()
        _maybe_refresh_questions(background, tenant_id)
        return item.model_dump(mode="json")


@app.post("/api/context/{item_id}/backfill")
@limiter.limit(expensive_limit)
async def backfill_context(request: Request, item_id: str, tenant_id: TenantId):
    """Manually run a retrospective backfill for one context item (synchronous).

    Searches scholarly APIs for prior work matching the item and screens the
    candidates, returning a summary of what was recalled/flagged. The auto-run on
    add uses the same machinery in the background; this endpoint is for triggering
    it on demand (e.g. re-running after tuning, or from a demo script).
    """
    async with workspace_write(tenant_id):
        item = await store.get_context(tenant_id, item_id)
        if item is None:
            raise HTTPException(status_code=404, detail="context item not found")
        report = await backfill.report_run(item)
        for failure in report.get("failures", []):
            if failure.get("step") == "quota":
                raise HTTPException(429, failure["detail"])
        return report


@app.post(
    "/api/context/pdf",
    response_model=ContextPdfOut,
    openapi_extra={"requestBody": {"required": True, "content": {"multipart/form-data": {
        "schema": {"type": "object", "required": ["file"],
                   "properties": {"file": {"type": "string", "format": "binary"}}}
    }}}},
    dependencies=[Depends(require_disclosure)],
)
@limiter.limit(expensive_limit)
async def add_context_pdf(request: Request, tenant_id: TenantId):
    """Extract candidate context items from an uploaded PDF (not yet saved).

    The frontend shows these for confirmation; confirmed items are POSTed back
    to /api/context/text.
    """
    from . import pdf_processing
    cfg = get_config()
    try:
        async with request.form(max_files=1) as form:
            file = form.get("file")
            if not isinstance(file, UploadFile):
                raise HTTPException(422, "A PDF file is required.")
            raw = await pdf_processing.read_upload(file, cfg.pdf_max_bytes)
        try:
            if cfg.auth_disabled:
                text = await asyncio.to_thread(pdf_processing.extract_text, raw, cfg.pdf_context_text_limit)
            else:
                text, pages = await asyncio.to_thread(pdf_processing.extract_text_with_pages, raw, cfg.pdf_context_text_limit)
                await reserve(tenant_id, "pdf_pages", pages)
        finally:
            del raw  # Retain extracted text only, before invoking the model.
    except pdf_processing.PdfTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except pdf_processing.InvalidPdf as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    items = await llm.extract_context_from_pdf(text)
    return ContextPdfOut(items=[ExtractedItem(**i) for i in items])


@app.delete("/api/context/{item_id}")
async def delete_context(
    item_id: str, background: BackgroundTasks, tenant_id: TenantId
):
    async with workspace_write(tenant_id):
        ok = await store.delete_context(tenant_id, item_id)
        if not ok:
            raise HTTPException(status_code=404, detail="context item not found")
        await rebuild_context_index()
        _maybe_refresh_questions(background, tenant_id)
        return {"status": "deleted", "id": item_id}


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


@app.post("/api/search")
@limiter.limit(expensive_limit)
async def search_papers(request: Request, body: SearchIn, tenant_id: TenantId):
    """Semantic search over this tenant's previously flagged/archived papers.

    Embeds the question and KNN-searches ``baskr:idx:papers`` (populated by the
    screener for every paper that clears the vector pre-filter). Each match is
    resolved back to its stored classification (flagged queue, falling back to
    archive) rather than re-running the LLM screener against this ad-hoc query.
    Matches that don't belong to this tenant are skipped.
    """
    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="question is required")
    await reserve(tenant_id, "searches")
    vector = await embed(question)
    # TAG-filtered to this tenant, so other tenants' entries never consume one
    # of the k result slots (the per-tenant row lookup below stays as a
    # belt-and-braces check).
    matches = await vector_store.search_papers(vector, k=body.limit, tenant_id=tenant_id)

    hits = []
    for m in matches:
        paper = await store.get_flagged(
            tenant_id, m.paper_id
        ) or await store.get_archived(tenant_id, m.paper_id)
        if paper is None:
            continue
        hits.append(
            {
                "paper": paper.model_dump(mode="json"),
                "classification": {
                    "label": paper.label.value,
                    "reason": paper.reason,
                    "keyword": paper.keyword,
                    "matched_item_id": None,
                    "confidence": m.similarity,
                },
            }
        )
    return hits


# ---------------------------------------------------------------------------
# Lab profile
# ---------------------------------------------------------------------------

# Profile items are context items under the hood — a profile "kind" maps onto
# the existing ContextType so lab-context uploads and profile memories share
# one store instead of a second one.
_KIND_TO_CONTEXT_TYPE = {
    "open_question": ContextType.QUESTION,
    "assumption": ContextType.ASSUMPTION,
    "finding": ContextType.FINDING,
    "planned_experiment": ContextType.METHOD,
}
_CONTEXT_TYPE_TO_KIND = {v: k for k, v in _KIND_TO_CONTEXT_TYPE.items()}


async def _build_profile(tenant_id: str) -> dict:
    settings = await store.get_settings()
    items = await store.list_context(tenant_id)
    profile_items = [
        {
            "id": item.id,
            "kind": _CONTEXT_TYPE_TO_KIND.get(item.type, "assumption"),
            "text": item.text,
        }
        for item in items
    ]
    return {
        "lab_id": tenant_id,
        "niche": ", ".join(s.value for s in settings.sources_enabled) or "general",
        "display_name": "Your Lab",
        "items": profile_items,
    }


@app.get("/api/profile")
async def get_profile(tenant_id: TenantId):
    return await _build_profile(tenant_id)


@app.post("/api/profile/memory", dependencies=[Depends(require_disclosure)])
@limiter.limit(expensive_limit)
async def add_profile_memory(
    request: Request,
    body: ProfileMemoryIn,
    background: BackgroundTasks,
    tenant_id: TenantId,
):
    async with workspace_write(tenant_id):
        if not body.text.strip():
            raise HTTPException(status_code=400, detail="text is required")
        ctx_type = _KIND_TO_CONTEXT_TYPE.get(body.kind)
        if ctx_type is None:
            raise HTTPException(status_code=400, detail=f"unknown kind: {body.kind}")
        item = ContextItem(text=body.text.strip(), type=ctx_type, tenant_id=tenant_id)
        await store.add_context(item)
        await rebuild_context_index()
        _maybe_schedule_backfill(background, item)
        return await _build_profile(tenant_id)


# ---------------------------------------------------------------------------
# Metrics
#
# WORKING layer — `rc.get_metrics()` stays on Redis. No change needed.
# ---------------------------------------------------------------------------


# Global routes (metrics, settings, manual ingest) still require a valid token —
# fail-closed like the rest of /api/* — but are not tenant-scoped: they read/write
# pipeline-wide state. Any authenticated tenant may call them today; admin-role
# authorization is future work.
@app.get("/api/metrics", dependencies=[Depends(require_operator)])
async def metrics():
    m = await rc.get_metrics()
    return m.model_dump(mode="json")


@app.get("/api/metrics/tenant")
async def tenant_metrics(tenant_id: TenantId):
    """The calling tenant's durable pipeline counters (screened / flagged /
    discarded_llm / errors) — the per-tenant COGS view. Unlike the global
    Redis metrics these survive restarts and Redis wipes."""
    counters = await store.get_tenant_metrics(tenant_id)
    return {"tenant_id": tenant_id, "counters": counters}


@app.get("/api/metrics/activity")
async def tenant_activity(tenant_id: TenantId):
    """Recorded screenings over the past 24 hours and saved papers, all dates."""
    return await store.get_tenant_activity(tenant_id)


# ---------------------------------------------------------------------------
# Settings — durable (Postgres via the storage facade).
# ---------------------------------------------------------------------------


@app.get("/api/settings", dependencies=[Depends(require_operator)])
async def get_settings():
    s = await store.get_settings()
    from .models import Source
    return {**s.model_dump(mode="json"), "supported_sources": [s.value for s in Source]}


@app.put("/api/settings", dependencies=[Depends(require_operator)])
async def put_settings(new: Settings):
    old = await store.get_settings()
    await store.put_settings(new)
    # Reschedule the ingestion job if the interval changed.
    if new.poll_interval_seconds != old.poll_interval_seconds:
        try:
            ingestion_loop.scheduler.reschedule(new.poll_interval_seconds)
        except Exception:  # noqa: BLE001
            logger.error("failed to reschedule ingestion job")
    from .models import Source
    return {**new.model_dump(mode="json"), "supported_sources": [s.value for s in Source]}


# ---------------------------------------------------------------------------
# Manual ingestion trigger
# ---------------------------------------------------------------------------


@app.post("/api/ingest/run", dependencies=[Depends(require_operator)])
@limiter.limit(ingest_limit)
async def trigger_ingest(request: Request):
    summary = await ingestion_loop.run_once()
    return summary


@app.get("/api/settings/tenant")
async def get_screening_preferences(tenant_id: TenantId):
    prefs = await store.get_tenant_settings(tenant_id)
    if prefs is None:
        settings = await store.get_settings()
        prefs = TenantSettings(vector_threshold=settings.vector_threshold,
                               discard_labels=settings.discard_labels,
                               label_filter=settings.label_filter)
    return prefs.model_dump(mode="json")


@app.put("/api/settings/tenant")
async def put_screening_preferences(body: TenantSettings, tenant_id: TenantId):
    async with workspace_write(tenant_id):
        if not 0 <= body.vector_threshold <= 1:
            raise HTTPException(status_code=422, detail="threshold must be between 0 and 1")
        await store.put_tenant_settings(tenant_id, body)
        return body.model_dump(mode="json")


@app.get("/api/digests/preview")
async def digest_preview(tenant_id: TenantId, days: int = Query(default=1)):
    from .digests import preview
    if days not in (1, 7):
        raise HTTPException(422, "days must be 1 or 7")
    return await preview(tenant_id, days)


from .library_import import LibraryUpload, parse as parse_library


@app.post("/api/library/preview", dependencies=[Depends(require_disclosure)])
async def library_preview(body: LibraryUpload, tenant_id: TenantId):
    try:
        items = await asyncio.to_thread(parse_library, body, tenant_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"items": [item.model_dump(mode="json") for item in items]}


@app.post("/api/library/import", dependencies=[Depends(require_disclosure)])
@limiter.limit(expensive_limit)
async def library_import(request: Request, body: LibraryUpload, tenant_id: TenantId, background: BackgroundTasks, defer_backfill: bool = False):
    try:
        items = await asyncio.to_thread(parse_library, body, tenant_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    async with workspace_write(tenant_id):
        added = await store.import_library_context(items)
        try:
            await rebuild_context_index()
            index_status = "ready"
        except Exception:
            logger.error("Library saved; context index refresh failed")
            index_status = "pending_rebuild"
        if added and index_status == "ready" and not defer_backfill:
            _maybe_schedule_backfill(background, items[0])
        return {"added": added, "duplicates": len(items) - added, "index_status": index_status}


from typing import Literal
from pydantic import Field
from fastapi.responses import Response


class ResearchExportIn(BaseModel):
    paper_ids: list[str] = Field(min_length=1, max_length=100)
    format: Literal["markdown-zip", "csl-json"] = "markdown-zip"


@app.post("/api/papers/export")
async def research_export(body: ResearchExportIn, tenant_id: TenantId):
    from .research_export import export
    papers = await store.export_archive(tenant_id, list(set(body.paper_ids)))
    if len(papers) != len(set(body.paper_ids)):
        raise HTTPException(404, "One or more saved papers were not found")
    content, media, filename = export(papers, body.format)
    return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


from .evidence import EvidenceIn


@app.get("/api/context/{item_id}/evidence")
async def context_evidence(item_id: str, tenant_id: TenantId):
    if await store.get_context(tenant_id, item_id) is None:
        raise HTTPException(404, "Context item not found")
    items = await store.list_context_evidence(tenant_id, item_id)
    return {"items": items, "counts": {relation: sum(row["relation"] == relation for row in items)
            for relation in ("supports", "contradicts", "uncertain")}}


@app.put("/api/context/{item_id}/evidence/{paper_id}")
async def put_evidence(item_id: str, paper_id: str, body: EvidenceIn, tenant_id: TenantId):
    async with workspace_write(tenant_id):
        if not await store.put_context_evidence(tenant_id, item_id, paper_id, body.relation, body.explanation, body.excerpt):
            raise HTTPException(404, "Context item or paper not found")
        return {"status": "saved"}


@app.delete("/api/context/{item_id}/evidence/{paper_id}")
async def delete_evidence(item_id: str, paper_id: str, tenant_id: TenantId):
    async with workspace_write(tenant_id):
        if not await store.delete_context_evidence(tenant_id, item_id, paper_id):
            raise HTTPException(404, "Evidence link not found")
        return {"status": "deleted"}


from . import monitoring
app.middleware("http")(monitoring.observe)
app.add_middleware(RequestBodyLimit)


@app.get("/api/health/ready", dependencies=[Depends(require_operator)])
async def readiness(tenant_id: TenantId):
    result = await monitoring.readiness()
    return JSONResponse(result, status_code=200 if result["ready"] else 503)


@app.get("/api/monitoring", dependencies=[Depends(require_operator)])
async def process_monitoring(tenant_id: TenantId):
    return monitoring.snapshot()


from .feedback import FeedbackIn


@app.get("/api/papers/{paper_id}/feedback")
async def get_feedback(paper_id: str, tenant_id: TenantId):
    return {"feedback": await store.get_relevance_feedback(tenant_id, paper_id)}


@app.put("/api/papers/{paper_id}/feedback")
async def put_feedback(paper_id: str, body: FeedbackIn, tenant_id: TenantId):
    async with workspace_write(tenant_id):
        if not await store.put_relevance_feedback(tenant_id, paper_id, body.relevance, body.reason):
            raise HTTPException(404, "Paper not found")
        return {"status": "saved"}


@app.post("/api/papers/{paper_id}/restore")
async def restore_paper(paper_id: str, tenant_id: TenantId):
    async with workspace_write(tenant_id):
        if not await store.restore_flagged(tenant_id, paper_id):
            raise HTTPException(404, "Paper not found")
        return {"status": "restored", "id": paper_id}


@app.get("/api/feedback/quality")
async def feedback_quality(tenant_id: TenantId):
    return await store.feedback_quality(tenant_id)
