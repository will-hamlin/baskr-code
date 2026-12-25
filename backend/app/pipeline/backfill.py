"""
Retrospective backfill — "go back in time" when context is added.

The forward pipeline (ingestion_loop → screener) only ever sees papers published
*after* polling starts. This module inverts that: when a researcher adds a piece
of context (a question, a finding, an assumption…), it asks scholarly APIs
"what prior work matches this?" and runs the answers through the *same* screener,
so possibly-relevant — or directly contradicting — older papers are flagged the
moment the context lands, instead of only when they happen to be re-published.

Four stages, mirroring the design theory:

  1. Turn context into searches — derive a small set of search queries from the
     context item's text (cheap, no LLM: OpenAlex does relevance ranking itself).
  2. Search the past — hit OpenAlex Works (free, no key, decades of coverage) and
     reuse the source parser so candidates are ordinary ``Paper`` objects. We
     never store the world's literature; we query it per context item.
  3. Filter and flag — feed candidates through the existing ``screener.screen``
     (vector pre-filter → LLM classify). The pre-filter drops most candidates
     before any LLM call, which is what keeps this inexpensive.
  4. (Citation expansion is intentionally left as future work — see design notes.)

Multi-tenancy (central model, Step 5): a backfill run belongs to the tenant who
added the context item — candidates are screened against THAT tenant's context
(TAG-filtered KNN + that tenant's corpus via ``screener.screen``) and flags land
in that tenant's feed. Dedup is two-layered and deliberately asymmetric:

  - Papers already in the GLOBAL ``seen_dois`` guard are skipped read-only —
    the forward pipeline has already screened them for every tenant, including
    this one. Backfill NEVER writes that guard: claiming a candidate globally
    after screening it against one tenant's corpus would hide it from every
    other tenant's forward screening (the "poisoning" bug).
  - Per-tenant claims live in ``backfill_seen (dedup_key, tenant_id)``: the same
    candidate is backfilled at most once per tenant, while another tenant's
    backfill remains free to screen it against its own context.

Accepted rarity: a paper backfilled for tenant A may later be fetched by the
forward loop (which ignores backfill claims) and screened for ALL tenants — A
would then see the paper twice under different internal ids. Backfill recalls
prior work and the forward loop fetches new publications, so the overlap window
is narrow; preventing it would put a per-pair guard check in the hot path.

Per-run ``backfill_*`` caps bound each run, and since a run belongs to exactly
one tenant, they are per-tenant caps in effect. ``backfill_context_item`` never
raises: partial failure degrades to a smaller result, never a crashed request.
"""

from __future__ import annotations

import asyncio
import logging
import re
from uuid import uuid4
from dataclasses import dataclass, field

import httpx

from ..config import get_config
from ..models import ContextItem, FlaggedPaper, Paper
from ..resilience import with_retry
from ..quotas import reserve_backfill
from ..storage import store
from . import screener, sources
from .screener import ScreenStatus

logger = logging.getLogger("baskr.backfill")

_OPENALEX_WORKS = "https://api.openalex.org/works"

# Markers/prefixes stripped from context text before it becomes a search query.
_DEMO_MARKER = "[DEMO]"
# Collapse runs of non-word characters so a full title+abstract blob still makes
# a usable OpenAlex relevance query.
_NON_QUERY_CHARS = re.compile(r"[^0-9A-Za-z\-\s]+")
# OpenAlex search rejects very long query strings; keep each query compact.
_MAX_QUERY_CHARS = 240


@dataclass
class BackfillSummary:
    """Outcome of backfilling one context item (JSON-friendly via ``as_dict``)."""

    context_id: str
    tenant_id: str = ""
    queries: list[str] = field(default_factory=list)
    already_seen: int = 0
    failures: list[dict] = field(default_factory=list)
    recalled: int = 0        # distinct candidates found across all queries
    screened: int = 0        # candidates actually run through the screener
    flagged: int = 0
    discarded: int = 0
    errors: int = 0
    skipped: bool = False    # backfill disabled → nothing ran
    top_paper: FlaggedPaper | None = None
    flagged_ids: list[str] = field(default_factory=list)
    by_label: dict[str, int] = field(default_factory=dict)
    dedup_keys: list[str] = field(default_factory=list, repr=False)

    def as_dict(self) -> dict:
        return {
            "context_id": self.context_id,
            "tenant_id": self.tenant_id,
            "queries": self.queries,
            "already_seen": self.already_seen,
            "failures": self.failures,
            "recalled": self.recalled,
            "screened": self.screened,
            "flagged": self.flagged,
            "discarded": self.discarded,
            "errors": self.errors,
            "skipped": self.skipped,
            "top_paper": self.top_paper.model_dump(mode="json") if self.top_paper else None,
            "flagged_ids": self.flagged_ids,
            "by_label": self.by_label,
        }


# ---------------------------------------------------------------------------
# Stage 1 — turn context into searches
# ---------------------------------------------------------------------------


def build_queries(item: ContextItem, max_queries: int = 3) -> list[str]:
    """Derive up to ``max_queries`` OpenAlex search strings from a context item.

    Deliberately LLM-free to keep backfill cheap: OpenAlex already relevance-ranks
    natural-language ``search`` queries server-side. We just clean the text (drop
    the demo marker and punctuation) and, for long multi-line items (e.g. a seeded
    "title\\n\\nabstract" blob), also emit the first line on its own — usually the
    title/claim, which makes a tighter query than the whole paragraph.
    """
    raw = item.text.replace(_DEMO_MARKER, " ").strip()
    if raw.startswith("Library reference: "):
        raw = raw.splitlines()[0].removeprefix("Library reference: ")
    if not raw:
        return []

    candidates: list[str] = []

    # A distinct, tighter query from the first non-empty line (often the title
    # or the core claim) when the item spans multiple lines.
    first_line = next((ln.strip() for ln in raw.splitlines() if ln.strip()), "")
    if first_line and first_line != raw:
        candidates.append(first_line)

    # The whole item as one query (single-line items only produce this).
    candidates.append(" ".join(raw.split()))

    queries: list[str] = []
    seen: set[str] = set()
    for cand in candidates:
        cleaned = _NON_QUERY_CHARS.sub(" ", cand)
        cleaned = " ".join(cleaned.split())[:_MAX_QUERY_CHARS].strip()
        key = cleaned.lower()
        if cleaned and key not in seen:
            seen.add(key)
            queries.append(cleaned)
        if len(queries) >= max_queries:
            break
    return queries


# ---------------------------------------------------------------------------
# Stage 2 — search the past (OpenAlex, reusing the source parser)
# ---------------------------------------------------------------------------


async def _search_openalex(query: str, per_page: int) -> list[Paper]:
    """Relevance-search OpenAlex Works for ``query``; parse to ``Paper`` objects.

    Reuses :meth:`sources.OpenAlexSource.parse` so retrospective candidates carry
    exactly the same normalized shape as forward-ingested papers. Failures return
    an empty list (logged) rather than propagating — one dead query must not sink
    the whole backfill.
    """
    cfg = get_config()
    params = {
        "search": query,
        "per-page": str(max(1, min(per_page, 200))),
        "sort": "relevance_score:desc",
    }
    # mailto → OpenAlex polite pool + ToS identification (Phase 2); omit when
    # unconfigured rather than sending a placeholder address.
    if cfg.polite_email:
        params["mailto"] = cfg.polite_email

    async def _do() -> httpx.Response:
        async with httpx.AsyncClient(
            timeout=cfg.backfill_timeout_seconds,
            follow_redirects=True,
            headers={"User-Agent": cfg.user_agent},
        ) as client:
            resp = await client.get(_OPENALEX_WORKS, params=params)
            resp.raise_for_status()
            return resp

    resp = await with_retry(_do, label="openalex.search")
    return sources.OpenAlexSource.parse(resp.json())


async def _recall_candidates(queries: list[str], summary: BackfillSummary) -> list[Paper]:
    """Run all queries and return distinct candidates (deduped by identity).

    Dedup is by ``Paper.dedup_key`` (DOI, else normalized title) so the same work
    surfacing under two queries is screened once. Order is preserved (first query,
    highest relevance first) and the whole set is capped by config downstream.
    """
    cfg = get_config()
    by_key: dict[str, Paper] = {}
    for query in queries:
        if await store.erasure_requested(summary.tenant_id):
            break
        summary.queries.append(query)
        try:
            papers = await _search_openalex(query, cfg.backfill_recall_per_query)
        except Exception as exc:
            limited = isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429
            summary.failures.append({"step": "rate_limited" if limited else "source_unreachable", "query": query})
            summary.errors += 1
            continue
        for paper in papers:
            key = paper.dedup_key()
            if key not in by_key:
                by_key[key] = paper
        if cfg.backfill_max_candidates and len(by_key) >= cfg.backfill_max_candidates:
            break
    candidates = list(by_key.values())
    if cfg.backfill_max_candidates:
        candidates = candidates[: cfg.backfill_max_candidates]
    return candidates


# ---------------------------------------------------------------------------
# Stage 3 — filter and flag (reuse the screener)
# ---------------------------------------------------------------------------


async def backfill_context_item(item: ContextItem, progress=None) -> BackfillSummary:
    """Search the past for one context item and screen it for the item's TENANT.

    Never raises. Returns a :class:`BackfillSummary`; on any partial failure the
    counts simply reflect what completed. Dedup: skips candidates the forward
    pipeline already screened (global guard, read-only), claims the rest in the
    per-tenant ``backfill_seen`` guard (screened at most once per tenant), and
    NEVER writes the global guard — see the module docstring. Mirrors the
    ingestion loop's top-level metric bookkeeping plus the backfill-specific
    counters, globally and per tenant (durable).
    """
    tenant_id = item.tenant_id
    summary = BackfillSummary(context_id=item.id, tenant_id=tenant_id)
    cfg = get_config()
    if not cfg.backfill_enabled or await store.erasure_requested(tenant_id):
        summary.skipped = True
        return summary

    queries = build_queries(item, cfg.backfill_max_queries)
    if not queries:
        return summary

    candidates = await _recall_candidates(queries, summary)
    summary.recalled = len(candidates)
    if candidates:
        await store.incr_metric("backfill_recalled", len(candidates))
        await _incr_tenant(tenant_id, "backfill_recalled", len(candidates))

    semaphore = asyncio.Semaphore(max(1, cfg.backfill_concurrency))

    async def _screen_one(paper: Paper) -> None:
        paper.retrospective = True
        dedup_key = paper.dedup_key()
        try:
            # Already screened for EVERYONE by the forward pipeline → skip.
            # Read-only: backfill never writes the global guard.
            if await store.is_seen(dedup_key):
                summary.already_seen += 1
                return
            # Claim per (identity, tenant): this tenant backfills a candidate at
            # most once; other tenants' backfills stay free to screen it.
            if not await store.mark_backfill_seen(dedup_key, tenant_id):
                summary.already_seen += 1
                return
        except Exception:  # noqa: BLE001 — dedup blip: skip this one, not the run
            summary.errors += 1
            summary.failures.append({"step": "dedup", "paper": paper.id})
            logger.warning("backfill dedup check failed for %s", paper.id)
            return
        summary.dedup_keys.append(dedup_key)

        async with semaphore:
            if await store.erasure_requested(tenant_id):
                return
            result = await screener.screen(paper, tenant_id=tenant_id)

        summary.screened += 1
        if result.status is ScreenStatus.FLAGGED and result.paper is not None:
            best = summary.top_paper
            if best is None or (result.paper.top_similarity or 0) > (best.top_similarity or 0):
                summary.top_paper = result.paper
            summary.flagged += 1
            summary.flagged_ids.append(result.paper.id)
            label = result.paper.label.value
            summary.by_label[label] = summary.by_label.get(label, 0) + 1
            await store.incr_metric("papers_scanned")
            await store.incr_metric("papers_flagged")
            await store.incr_metric("backfill_flagged")
            await _incr_tenant(tenant_id, "backfill_flagged")
        elif result.status in (
            ScreenStatus.DISCARDED_PREFILTER,
            ScreenStatus.DISCARDED_LLM,
        ):
            summary.discarded += 1
            await store.incr_metric("papers_scanned")
            await store.incr_metric("papers_discarded")
        else:  # ERROR — release the claim so a later backfill can retry it.
            summary.errors += 1
            summary.failures.append({"step": result.error_step or "screening", "paper": paper.id})
            if result.quota_detail:
                summary.failures[-1]["detail"] = result.quota_detail
            summary.dedup_keys.remove(dedup_key)  # no longer this run's claim
            await store.unmark_backfill_seen(dedup_key, tenant_id)

    lock = asyncio.Lock()
    async def report(paper):
        await _screen_one(paper)
        if progress:
            async with lock:
                await progress(summary)
    if progress:
        await progress(summary)
    await asyncio.gather(*(report(p) for p in candidates))

    logger.info(
        "backfill for context %s (tenant %s): %d recalled, %d screened, %d flagged (%s)",
        item.id,
        tenant_id,
        summary.recalled,
        summary.screened,
        summary.flagged,
        summary.by_label,
    )
    return summary


async def _incr_tenant(tenant_id: str, metric: str, amount: int = 1) -> None:
    """Best-effort durable per-tenant counter bump; failures log loudly."""
    try:
        await store.incr_tenant_metric(tenant_id, metric, amount)
    except Exception:  # noqa: BLE001 — a metrics blip must not fail the run
        logger.error(
            "tenant metric increment lost: %s %s +%d", tenant_id, metric, amount,
        )


async def report_run(item, run_id=None, *, reserved=False):
    if not reserved:
        await reserve_backfill(item.tenant_id)
    run_id = run_id or str(uuid4())
    latest = BackfillSummary(context_id=item.id, tenant_id=item.tenant_id)

    async def progress(summary):
        nonlocal latest
        latest = summary
        await store.put_backfill_run(item.tenant_id, run_id, {**summary.as_dict(), "status": "screening"})

    try:
        latest = await backfill_context_item(item, progress)
        report = {**latest.as_dict(), "status": "complete"}
    except Exception:
        logger.error("Backfill run failed")
        latest.errors += 1
        latest.failures.append({"step": "run_failed"})
        report = {**latest.as_dict(), "status": "failed"}
    await store.put_backfill_run(item.tenant_id, run_id, report)
    return report


async def run_safe(item: ContextItem) -> None:
    """Fire-and-forget wrapper for background execution — swallows everything.

    Used by the API's add-context handlers (via FastAPI BackgroundTasks) so a
    backfill failure can never surface as a request error or crash the worker.
    """
    try:
        await report_run(item)
    except Exception:  # noqa: BLE001 — background task must never propagate
        logger.error("background backfill failed for context %s", item.id)


__all__ = ["BackfillSummary", "backfill_context_item", "build_queries", "run_safe"]
