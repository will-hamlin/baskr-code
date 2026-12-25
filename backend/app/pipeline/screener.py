"""
Screening pipeline — multi-tenant (central processing model, Step 4).

Each paper is fetched, deduped, and embedded ONCE, then screened against every
tenant's context in a single pass:

Stage 0 — Abstract rescue (abstract-less papers only):
  - Gate cheaply on the title embedding vs the GLOBAL title_gate_threshold,
    against the best match across ANY tenant — abstract resolution is shared
    work that benefits every tenant, so one interested tenant is enough to
    spend the effort.

Stage 1 — Vector pre-filter (fast, cheap):
  - Embed the paper abstract (OpenAI text-embedding-3-small) once.
  - ONE unfiltered KNN across the shared context index (k scales with tenant
    count), grouped by each match's tenant_id: "which tenants care?"
  - Each tenant's top similarity is checked against THAT tenant's
    vector_threshold (TenantSettings). Tenants that clear it are "interested".
  - No interested tenants → discard (no LLM call).

Stage 2 — LLM classification (slow, expensive; runs per (paper, tenant) pair):
  - The ingestion loop collects every pending (paper, tenant) pair for the tick
    into ONE Batch API submission (see llm.classify_batch): the rubric prompt
    block caches across all tenants, each tenant's corpus block per tenant.
  - Per pair: label in that tenant's discard_labels → discard for that tenant;
    otherwise a FlaggedPaper row (id, tenant_id) is written.

Phase B persists only metadata: the flagged row, papers-index entry, and
durable per-tenant counters are per pair. PDF text recovery belongs to Phase A;
no paper files or thumbnails are retained.

The single-paper ``screen()`` wrapper preserves the one-tenant path (backfill,
manual screening, tests) — pinned to one tenant with a TAG-filtered KNN.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from contextvars import ContextVar
from fastapi import HTTPException

import hashlib
import asyncio
import logging
from dataclasses import dataclass, field, replace
from enum import Enum

from .. import embeddings, llm, vector_store
from ..config import get_config
from ..models import (
    DEFAULT_TENANT_ID,
    ContextItem,
    FlaggedPaper,
    Label,
    Paper,
    Settings,
    TenantSettings,
)
from ..storage import redis_client as rc
from ..quotas import reserve
from ..storage import store
from . import abstract_resolver

# Durable (Postgres, via store): get_settings, tenant settings/corpora reads,
# save_flagged, incr_tenant_metric. Working layer (Redis, via rc): global
# metrics counters (incr_metric, incr_label, incr_source).

logger = logging.getLogger("baskr.screener")


class ScreenStatus(str, Enum):
    FLAGGED = "flagged"
    DISCARDED_PREFILTER = "discarded_prefilter"
    DISCARDED_LLM = "discarded_llm"
    ERROR = "error"


@dataclass
class ScreenResult:
    status: ScreenStatus
    paper: FlaggedPaper | None = None
    top_similarity: float = 0.0
    error_step: str | None = None
    quota_detail: str | None = None


@dataclass
class PairResult:
    """Terminal outcome of Stage 2 for one (paper, tenant) pair."""

    tenant_id: str
    result: ScreenResult


@dataclass
class TickContext:
    """Per-tick snapshot of everything screening needs, loaded ONCE per tick.

    Avoids per-paper durable reads: the global settings, the stored per-tenant
    screening prefs, and each tenant's full context corpus (grouped from one
    ``list_all_context`` read) are fetched up front and shared across the tick.

    ``tenant_settings`` holds only EXPLICITLY-CONFIGURED tenants. Everyone else
    inherits the GLOBAL Settings screening values — this keeps the runtime
    knobs (PUT /api/settings: vector_threshold, discard_labels) meaningful for
    tenants that have never been individually tuned, including the default
    tenant on a single-tenant deployment.
    """

    settings: Settings
    tenant_settings: dict[str, TenantSettings] = field(default_factory=dict)
    corpora: dict[str, list[ContextItem]] = field(default_factory=dict)
    # Memoized per-tenant corpus fingerprints + which have been snapshotted to
    # the training_corpora table this tick (flywheel logging, Step 6).
    _corpus_fingerprints: dict[str, str] = field(default_factory=dict)
    _corpus_snapshotted: set[str] = field(default_factory=set)

    classification_model: str | None = None

    def corpus_fingerprint(self, tenant_id: str) -> str:
        """sha256 of the tenant's rendered corpus — the exact Stage-2 block."""
        fp = self._corpus_fingerprints.get(tenant_id)
        if fp is None:
            rendered = llm.render_corpus(self.corpora.get(tenant_id, []))
            fp = hashlib.sha256(rendered.encode("utf-8")).hexdigest()
            self._corpus_fingerprints[tenant_id] = fp
        return fp

    def threshold(self, tenant_id: str, language: str | None = None) -> float:
        prefs = self.tenant_settings.get(tenant_id)
        base = prefs.vector_threshold if prefs else self.settings.vector_threshold
        offset = self.settings.language_threshold_offsets.get(language, 0.0)
        return max(0.0, min(1.0, base - offset))

    def discard_labels(self, tenant_id: str) -> list[Label]:
        prefs = self.tenant_settings.get(tenant_id)
        return prefs.discard_labels if prefs else self.settings.discard_labels

    def knn_k(self) -> int:
        """KNN breadth: ~5 candidates per tenant with context, floor of 10.

        One KNN with a scaled k preserves the old "5 candidates" semantics per
        tenant without issuing per-tenant queries — a tenant whose best match
        ranks below the global top-k of a small k would otherwise be missed.
        """
        return max(10, 5 * max(1, len(self.corpora)))


async def load_tick_context() -> TickContext:
    """Build the tick snapshot: global settings + stored prefs + corpora.

    Three queries total, regardless of tenant count: the global settings row,
    the stored tenant_settings rows (unconfigured tenants inherit the global
    values), and one cross-tenant context read grouped by owner.
    """
    settings = await store.get_settings()

    corpora: dict[str, list[ContextItem]] = {}
    for item in await store.list_all_context():
        corpora.setdefault(item.tenant_id, []).append(item)

    tenant_settings = await store.list_tenant_settings()

    return TickContext(
        settings=settings, tenant_settings=tenant_settings, corpora=corpora
    )


@dataclass
class PendingClassification:
    """A paper that cleared Phase A and needs Stage-2 work for ≥1 tenant.

    ``interested`` holds (tenant_id, top_similarity) for every tenant whose
    context cleared that tenant's vector threshold. The ingestion loop expands
    this into (paper, tenant) Batch requests; Phase B (``finalize_paper``)
    turns the per-pair labels into flag-or-discard outcomes.
    """

    paper: Paper
    interested: list[tuple[str, float]] = field(default_factory=list)
    top_similarity: float = 0.0
    # The paper's nearest-matched context item(s) from the Stage 1 KNN search
    # (top few by cosine similarity) — passed to the LLM alongside the paper so
    # it can ground the classification keyword in that specific vector match.
    matched_context: list[ContextItem] = field(default_factory=list)
    context_evidence: list[vector_store.ContextMatch] = field(default_factory=list)

    def matches_for(self, tenant_id: str) -> list[ContextItem]:
        """Select a tenant's prompt evidence before applying the three-hit cap."""
        return [c for c in self.matched_context if c.tenant_id == tenant_id][:3]


async def _incr_tenant_metric(tenant_id: str, metric: str, amount: int = 1) -> None:
    """Best-effort durable per-tenant counter bump; failures log loudly."""
    try:
        await store.incr_tenant_metric(tenant_id, metric, amount)
    except Exception:  # noqa: BLE001 — a metrics blip must not fail the pair
        logger.error(
            "tenant metric increment lost: %s %s +%d", tenant_id, metric, amount,
        )


def _pair_similarity(pending: PendingClassification, tenant_id: str) -> float:
    """Use the interested tenant's score, never another tenant's maximum."""
    return dict(pending.interested)[tenant_id]


async def _log_training(
    pending: PendingClassification,
    tenant_id: str,
    label: Label,
    reason: str,
    discarded: bool,
    tick: TickContext,
    breakthrough_potential: int | None = None,
) -> None:
    """Persist one Stage-2 outcome to the flywheel training log. Best-effort —
    a logging blip must not fail the pair — but losses log loudly: every entry
    not captured is training data gone (the whole point of Step 6)."""
    try:
        corpus_hash = tick.corpus_fingerprint(tenant_id)
        if tenant_id not in tick._corpus_snapshotted:
            await store.ensure_corpus_snapshot(
                corpus_hash, tenant_id, llm.render_corpus(tick.corpora.get(tenant_id, []))
            )
            tick._corpus_snapshotted.add(tenant_id)
        sim = _pair_similarity(pending, tenant_id)
        await store.log_classification(
            pending.paper,
            tenant_id,
            label,
            reason,
            discarded=discarded,
            top_similarity=sim,
            corpus_hash=corpus_hash,
            model=tick.classification_model or get_config().classify_model,
            breakthrough_potential=breakthrough_potential,
        )
    except Exception:  # noqa: BLE001
        logger.error(
            "training log entry lost: paper=%s tenant=%s", pending.paper.id, tenant_id,
        )


# ---------------------------------------------------------------------------
# Phase A — per-paper prefilter (Stage 0 abstract rescue + Stage 1 vector)
# ---------------------------------------------------------------------------


async def screen_prefilter(
    paper: Paper, tick: TickContext, only_tenant: str | None = None
) -> ScreenResult | PendingClassification:
    """Run Phase A for one paper. Never raises.

    Returns a terminal ``ScreenResult`` (discard/error) when the paper is decided
    without an LLM call, or a ``PendingClassification`` naming the interested
    tenants. ``only_tenant`` pins the whole pass to one tenant (TAG-filtered
    KNN) — the single-tenant ``screen()``/backfill path.
    """
    try:
        from ..languages import enrich_language
        await asyncio.to_thread(enrich_language, paper)
        return await _prefilter(paper, tick, only_tenant)
    except Exception:  # noqa: BLE001 — contain the blast radius to this paper
        logger.error("prefilter errored for paper %s", paper.id)
        return ScreenResult(ScreenStatus.ERROR)


async def _context_matches(embedding, tick: TickContext, only_tenant=None):
    if only_tenant is not None or get_config().context_search_mode == "shared":
        return await vector_store.search_context(embedding, k=tick.knn_k(), tenant_id=only_tenant)
    # Every populated tenant gets its own filtered query, eliminating global
    # top-k crowding. HNSW remains approximate; this is not an exact cosine scan.
    semaphore = asyncio.Semaphore(4)
    async def query(tenant_id):
        async with semaphore:
            return await vector_store.search_context(embedding, k=3, tenant_id=tenant_id)
    groups = await asyncio.gather(*(query(t) for t, corpus in tick.corpora.items() if corpus))
    return sorted((m for group in groups for m in group), key=lambda m: m.similarity, reverse=True)


async def capture_failed_pair(paper, tenant_id, stage):
    if not get_config().capture_failed_pairs:
        return
    try:
        await store.enqueue_failed_pair(paper, tenant_id, stage)
    except Exception:
        # The same durable store may be down; preserve the original failure.
        logger.error("could not checkpoint failed pair %s/%s", paper.id, tenant_id)


def _top_per_tenant(matches: list[vector_store.ContextMatch]) -> dict[str, float]:
    """Each tenant's best similarity from a (sorted-desc) match list."""
    tops: dict[str, float] = {}
    for m in matches:
        tops.setdefault(m.item.tenant_id, m.similarity)
    return tops


async def _prefilter(
    paper: Paper, tick: TickContext, only_tenant: str | None
) -> ScreenResult | PendingClassification:
    if not (paper.title and paper.title.strip()):
        return ScreenResult(ScreenStatus.DISCARDED_PREFILTER)

    k = tick.knn_k()

    # --- Stage 0: abstract rescue (abstract-less papers only) ---
    # A bare title is a weak embedding signal, so abstract-less papers are prone
    # to being wrongly dropped at Stage 1. Gate cheaply on the title — against
    # the best match across ANY tenant (abstract resolution is shared work; one
    # interested tenant is enough to spend the effort) — then resolve a real (or
    # LLM-summarized) abstract so the paper is screened on actual content.
    if not (paper.abstract and paper.abstract.strip()):
        # Speculative: most abstract-less papers fail this gate, so don't cache.
        title_embedding = await embeddings.embed(paper.title, cache=False)
        title_matches = await _context_matches(title_embedding, tick, only_tenant)
        if only_tenant is not None:
            title_matches = [m for m in title_matches if m.item.tenant_id == only_tenant]
        title_similarity = title_matches[0].similarity if title_matches else 0.0
        if title_similarity < tick.settings.title_gate_threshold:
            await rc.incr_metric("discarded_prefilter")
            return ScreenResult(
                ScreenStatus.DISCARDED_PREFILTER, top_similarity=title_similarity
            )
        abstract, synthetic = await abstract_resolver.resolve_abstract(paper)
        if abstract:
            paper.abstract = abstract
            paper.abstract_synthetic = synthetic
            await rc.incr_metric(
                "abstracts_resolved_synthetic"
                if synthetic
                else "abstracts_resolved_real"
            )

    # --- Stage 1: vector pre-filter (on the abstract if present, else title) ---
    # Embed once, speculatively (cache=False): the cache is keyed by text hash and
    # paper abstracts are unique, so a discarded paper's embedding would never be
    # reused — caching it just fills Redis. Only survivors are committed below.
    text = paper.abstract or paper.title
    embedding = await embeddings.embed(text, cache=False)
    # ONE KNN across the shared index answers "which tenants care?" — grouped by
    # owner, each tenant's top similarity vs THAT tenant's threshold.
    matches = await _context_matches(embedding, tick, only_tenant)
    if only_tenant is not None:
        matches = [m for m in matches if m.item.tenant_id == only_tenant]
    tops = _top_per_tenant(matches)
    interested = [
        (tenant_id, sim)
        for tenant_id, sim in tops.items()
        if sim >= tick.threshold(tenant_id, paper.language)
    ]
    top_similarity = max(tops.values(), default=0.0)

    if not interested:
        await rc.incr_metric("discarded_prefilter")
        return ScreenResult(ScreenStatus.DISCARDED_PREFILTER, top_similarity=top_similarity)

    # Cleared ≥1 tenant's threshold — now the embedding is worth keeping.
    # upsert_paper() re-embeds the same text for the paper index and hits this.
    await embeddings.cache_embedding(text, embedding)

    # Stage 2 runs on the FULL context corpus (not the KNN top-3) so the shared
    # cached prompt prefix is identical across the whole batch — see llm.py.
    # The top KNN matches are kept separately (matched_context) so the LLM can
    # ground the classification keyword in the paper's actual vector match.
    # Keep screening-time values independent of any later in-memory edits.
    evidence = [m.model_copy(deep=True) for m in matches]
    matched_context = [m.item for m in evidence]
    return PendingClassification(
        paper=paper,
        interested=interested,
        top_similarity=top_similarity,
        matched_context=matched_context,
        context_evidence=evidence,
    )


# ---------------------------------------------------------------------------
# Phase B — per-paper finalize (per-pair discard rule, metadata persistence)
# ---------------------------------------------------------------------------


async def finalize_paper(
    pending: PendingClassification,
    resolutions: dict[str, tuple[Label, str, str, int | None]],
    tick: TickContext,
) -> list[PairResult]:
    """Run Phase B for one classified paper across its resolved tenants.

    ``resolutions`` maps tenant_id → (label, reason, keyword, breakthrough_potential)
    for every pair Stage 2 resolved. Applies each tenant's own discard rule.
    Only metadata is retained. A per-pair failure becomes that pair's ERROR result.
    """

    # Split pairs into flag vs discard by each tenant's own discard labels.
    results: list[PairResult] = []
    erasing = {row['id'] for row in await store.pending_erasures()}
    interested = dict(pending.interested)
    decisions: list[tuple[str, Label, str, str, int | None, bool]] = []
    for tenant_id, (label, reason, keyword, score) in resolutions.items():
        if tenant_id in erasing:
            continue
        if tenant_id not in interested:
            logger.warning("ignoring unrequested resolution paper=%s tenant=%s", pending.paper.id, tenant_id)
            results.append(PairResult(tenant_id, ScreenResult(ScreenStatus.ERROR)))
            continue
        discard = label in tick.discard_labels(tenant_id)
        decisions.append((tenant_id, label, reason, keyword, score, discard))
    # --- Per-pair persistence ---
    for tenant_id, label, reason, keyword, score, discard in decisions:
        # Flywheel first: every Stage-2 outcome (flag AND rule-discard) is
        # training data, regardless of what persistence does next.
        try:
            prior = await store.prior_classification(tenant_id, pending.paper.dedup_key())
            pair = pending
            if prior:
                pair = replace(pending, paper=pending.paper.model_copy(update={"id": prior["paper_id"]}))
            await _log_training(pair, tenant_id, label, reason, discard, tick, score)
            results.append(
                await _finalize_pair(
                    pair, tenant_id, label, reason, keyword, score, discard,
                    tick.threshold(tenant_id, pending.paper.language),
                    dismissed=bool(prior and prior["feedback"] == "dismissed"),
                )
            )
        except Exception:  # noqa: BLE001 — contain the blast radius to this pair
            logger.error(
                "finalize errored for paper %s tenant %s", pending.paper.id, tenant_id
            )
            await _incr_tenant_metric(tenant_id, "errors")
            await capture_failed_pair(pending.paper, tenant_id, "finalization")
            results.append(PairResult(tenant_id, ScreenResult(ScreenStatus.ERROR)))
    return results


_pending_work = ContextVar("pending_screening_writes", default=None)


@asynccontextmanager
async def after_batch_commit():
    writes = []
    token = _pending_work.set(writes)
    try:
        yield
    finally:
        _pending_work.reset(token)
    for fn, args in writes:
        try:
            await fn(*args)
        except Exception:
            logger.warning("working store update failed after batch commit")


async def _working_write(fn, *args):
    writes = _pending_work.get()
    if writes is None:
        await fn(*args)
    else:
        writes.append((fn, args))


async def _finalize_pair(
    pending: PendingClassification,
    tenant_id: str,
    label: Label,
    reason: str,
    keyword: str,
    breakthrough_potential: int | None,
    discard: bool,
    threshold: float,
    dismissed: bool = False,
) -> PairResult:
    paper = pending.paper
    await _incr_tenant_metric(tenant_id, "screened")

    if discard:
        # Label configured as a discard label for THIS tenant → drop the pair.
        try:
            await _working_write(rc.incr_metric, "discarded_llm")
        except Exception:  # Working counters must not reverse a terminal decision.
            logger.warning("discard counter increment lost for %s", paper.id)
        await _incr_tenant_metric(tenant_id, "discarded_llm")
        return PairResult(
            tenant_id,
            ScreenResult(
                ScreenStatus.DISCARDED_LLM, top_similarity=_pair_similarity(pending, tenant_id)
            ),
        )

    flagged = FlaggedPaper(
        **paper.model_dump(),
        dismissed=dismissed,
        tenant_id=tenant_id,
        label=label,
        reason=reason,
        keyword=keyword or None,
        top_similarity=_pair_similarity(pending, tenant_id),
        matched_context=[
            {"id": m.item.id, "type": m.item.type, "text": m.item.text, "score": m.similarity}
            for m in pending.context_evidence
            if m.item.tenant_id == tenant_id and m.similarity >= threshold
        ][:3],
        breakthrough_potential=breakthrough_potential,
    )
    flagged.pdf_local_path = None
    flagged.thumbnail_local_path = None

    await store.save_flagged(flagged)
    # The durable write is the terminal success boundary. A rebuildable counter
    # failure after this point must not cause the whole paper to be retried.
    for increment, value in ((rc.incr_label, label.value), (rc.incr_source, paper.source.value)):
        try:
            await _working_write(increment, value)
        except Exception:
            logger.warning("working counter increment lost for %s", paper.id)
    await _incr_tenant_metric(tenant_id, "flagged")

    # Index the (paper, tenant) embedding for /api/search (best-effort).
    try:
        await _working_write(vector_store.upsert_paper, flagged)
    except Exception:  # noqa: BLE001 — indexing is non-essential
        logger.warning("paper index upsert failed for %s", flagged.id)

    return PairResult(
        tenant_id,
        ScreenResult(
            ScreenStatus.FLAGGED, paper=flagged, top_similarity=_pair_similarity(pending, tenant_id)
        ),
    )


# ---------------------------------------------------------------------------
# Convenience: run both phases for a single (paper, tenant) — backfill, manual
# screening, tests. The ingestion loop drives Phase A / Phase B directly so
# Stage 2 goes through the Batch API across all tenants.
# ---------------------------------------------------------------------------


async def screen(paper: Paper, tenant_id: str = DEFAULT_TENANT_ID) -> ScreenResult:
    """Run one paper through both stages for ONE tenant, with a sync LLM call.

    Never raises: any unexpected failure becomes a ``ScreenStatus.ERROR`` result.
    The KNN is TAG-filtered to the tenant, Stage 2 uses that tenant's corpus,
    and the outcome is that single pair's result.
    """
    try:
        if await store.erasure_requested(tenant_id):
            return ScreenResult(ScreenStatus.ERROR)
        settings = await store.get_settings()
        tenant_settings = await store.get_tenant_settings(tenant_id)
        corpus = await store.list_context(tenant_id)
    except Exception:  # noqa: BLE001 — storage blip → treat as a paper error
        logger.error("could not load screening context for %s", tenant_id)
        return ScreenResult(ScreenStatus.ERROR)

    tick = TickContext(
        settings=settings,
        # None = unconfigured → inherit the global settings via TickContext.
        tenant_settings={tenant_id: tenant_settings} if tenant_settings else {},
        corpora={tenant_id: corpus},
    )
    outcome = await screen_prefilter(paper, tick, only_tenant=tenant_id)
    if isinstance(outcome, ScreenResult):
        if outcome.status is ScreenStatus.ERROR:
            outcome.error_step = "embedding_or_prefilter"
        return outcome

    try:
        if await store.erasure_requested(tenant_id):
            return ScreenResult(ScreenStatus.ERROR)
        await reserve(tenant_id, "classifications")
        label, reason, keyword, score = await llm.classify(
            outcome.paper, corpus, outcome.matches_for(tenant_id)
        )
    except HTTPException as exc:
        return ScreenResult(ScreenStatus.ERROR, error_step="quota", quota_detail=exc.detail)
    except Exception:  # noqa: BLE001 — contain the blast radius to this paper
        logger.error("classification errored for paper %s", paper.id)
        return ScreenResult(ScreenStatus.ERROR, error_step="classification")

    pairs = await finalize_paper(
        outcome, {tenant_id: (label, reason, keyword, score)}, tick
    )
    return pairs[0].result if pairs else ScreenResult(ScreenStatus.ERROR)
