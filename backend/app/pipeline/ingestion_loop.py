"""
Background ingestion loop (APScheduler) — multi-tenant (central model, Step 4).

On each tick:
  1. Load the tick snapshot once: global settings + every tenant's screening
     prefs and context corpus (see screener.TickContext)
  2. For each enabled source, call fetch(since=last_run_timestamp) — ONCE for
     all tenants (the central model's cost design)
  3. Deduplicate against the GLOBAL seen_dois guard (a paper is seen once for
     everyone)
  4. Phase A per paper: one KNN across the shared context index → interested
     tenants (per-tenant thresholds)
  5. ONE Batch API submission covering every (paper, tenant) pair in the tick
  6. Phase B per paper: per-pair metadata-only discard/flag writes,
     per-tenant durable counters
  7. Update last_run_timestamp + global metrics

Partial-failure story (decided 2026-07-11): a paper is unmarked (retried next
tick) ONLY when no tenant reached a terminal outcome for it. If some pairs
resolved and others didn't (batch + sync fallback both failed), the resolved
pairs stand and each dropped pair is logged + counted in that tenant's durable
error counter — loss requires a double failure and is visible per tenant.

Interval is read from Settings at startup and can be updated live via /api/settings.
"""

from __future__ import annotations

import asyncio
import logging
import time

from datetime import datetime, timedelta, timezone

from anthropic import NotFoundError
from pydantic import TypeAdapter
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from .. import llm, vector_store
from ..observations import cause, now, record
from ..config import get_config
from ..storage import redis_client as rc
from ..storage import store
from . import screener, sources
from .screener import ScreenStatus

# Durable (Postgres, via store): get_settings, mark_seen, unmark_seen.
# Working layer (Redis, via rc): incr_metric, set_metric, get_last_run, set_last_run.

logger = logging.getLogger("baskr.ingestion")

_JOB_ID = "baskr-ingest"


async def _housekeeping(cfg) -> None:
    """End-of-tick pruning (scalability-hardening step 2). Best-effort.

    Bounds the three unbounded-growth surfaces of continuous operation:
      - seen_dois age-out (papers re-served after the window would re-screen)
      - per-tenant flagged-feed ring buffer (archive is never pruned)
      - papers HNSW index entries for pruned rows (~6 KB each in Redis — the
        real long-run memory cost), keeping archived pairs searchable
    Each knob's 0 disables that pruning. A failure here never affects the tick.
    """
    try:
        pruned_seen = await store.prune_seen(cfg.seen_retention_days)
        if pruned_seen:
            await rc.incr_metric("pruned_seen", pruned_seen)

        pruned_bf = await store.prune_backfill_seen(cfg.seen_retention_days)
        if pruned_bf:
            await rc.incr_metric("pruned_backfill_seen", pruned_bf)

        deleted = await store.prune_flagged(cfg.max_flagged_per_tenant)
        if deleted:
            await rc.incr_metric("pruned_flagged", len(deleted))
            # Drop vector entries for pruned pairs — EXCEPT archived ones, which
            # must stay searchable via POST /api/search.
            unindex = [(p, t) for p, t, archived in deleted if not archived]
            if unindex:
                await vector_store.remove_papers(unindex)
            logger.info(
                "housekeeping: pruned %d flagged rows (%d vector entries dropped)",
                len(deleted),
                len(unindex),
            )
    except Exception:  # noqa: BLE001 — housekeeping must never fail the tick
        logger.warning("housekeeping failed; will retry next tick")


def _tick_counts():
    from collections import defaultdict

    return defaultdict(lambda: dict(fetched=0, passed_prefilter=0, classified=0, flagged=0,
                                    discarded=0, pending=0, errors=0))


async def _record_counts(counts, stamp):
    for tenant, values in counts.items():
        await record("tenant:" + tenant, time=stamp, **values)


def _bump(counts, tenant_id, key, n=1):
    """Per-tenant tick counters for diagnostics."""
    if counts is not None:
        counts[tenant_id][key] += n


async def _finalize_one(pc, label_map, tick, counts=None):
    resolutions = {}
    erasing = {row["id"] for row in await store.pending_erasures()}
    for tenant_id, _sim in pc.interested:
        if tenant_id in erasing:
            continue
        resolved = label_map.get((pc.paper.id, tenant_id))
        if resolved is not None:
            _bump(counts, tenant_id, "classified")
            resolutions[tenant_id] = resolved
        else:
            # Batch + sync fallback both failed for this pair. If any
            # other pair resolved, the paper stays seen — drop this
            # pair, loudly and per-tenant-visibly.
            logger.warning(
                "dropping unresolved pair paper=%s tenant=%s",
                pc.paper.id,
                tenant_id,
            )
            _bump(counts, tenant_id, "errors")
            await screener._incr_tenant_metric(tenant_id, "errors")
            await screener.capture_failed_pair(pc.paper, tenant_id, "classification")

    if not resolutions:
        # No tenant resolved → whole paper retries next tick.
        await store.unmark_seen(pc.paper.dedup_key())
        return screener.ScreenResult(ScreenStatus.ERROR)

    pair_results = await screener.finalize_paper(pc, resolutions, tick)
    for pr in pair_results:
        _bump(counts, pr.tenant_id, "discarded", int(pr.result.status is ScreenStatus.DISCARDED_LLM))
        _bump(counts, pr.tenant_id, "flagged", int(pr.result.status is ScreenStatus.FLAGGED))
        _bump(counts, pr.tenant_id, "errors", int(pr.result.status is ScreenStatus.ERROR))
    statuses = {pr.result.status for pr in pair_results}
    if ScreenStatus.FLAGGED in statuses:
        flagged_pair = next(
            pr for pr in pair_results
            if pr.result.status is ScreenStatus.FLAGGED
        )
        return flagged_pair.result
    if ScreenStatus.DISCARDED_LLM in statuses:
        return screener.ScreenResult(
            ScreenStatus.DISCARDED_LLM, top_similarity=pc.top_similarity
        )
    # Every resolved pair errored in finalize → nothing persisted;
    # retry the whole paper next tick.
    await store.unmark_seen(pc.paper.dedup_key())
    return screener.ScreenResult(ScreenStatus.ERROR)


_papers = TypeAdapter(list[screener.PendingClassification])
_tick = TypeAdapter(screener.TickContext)


async def _finish(batch_id, pending, labels, tick, counts=None):
    outcomes = []
    async with screener.after_batch_commit(), store.finalize_batch(batch_id) as claimed:
        if claimed:
            for pc in pending:
                outcome = await _finalize_one(pc, labels, tick, counts)
                if outcome.status is not ScreenStatus.ERROR:
                    await store.mark_seen(pc.paper.dedup_key())
                outcomes.append(outcome)
    return outcomes


async def reconcile_batches(counts=None):
    outcomes, active = [], set()
    for batch in await store.pending_batches():
        payload = batch["payload"]
        pending = _papers.validate_python(payload["papers"])
        tick = _tick.validate_python(payload["tick"])
        tick.classification_model = batch["model"]
        papers = {pc.paper.id: pc for pc in pending}
        items = {}
        for key, (paper_id, tenant) in payload["mapping"].items():
            pc = papers[paper_id]
            items[key] = pc.paper, tenant, tick.corpora.get(tenant, []), pc.matches_for(tenant)
        age = datetime.now(timezone.utc) - batch["submitted_at"]
        labels = {}
        try:
            current = await llm.get_client().messages.batches.retrieve(batch["id"])
            if current.processing_status == "ended" and age < timedelta(days=29):
                labels = await llm.read_batch_results(batch["id"], items, model=batch["model"])
            elif age < timedelta(hours=25):
                for _, tenant in payload["mapping"].values():
                    _bump(counts, tenant, "pending")
                active.update(pc.paper.dedup_key() for pc in pending)
                continue
            else:
                logger.error("batch %s aged out at %s (status=%s)", batch["id"], age, current.processing_status)
        except NotFoundError:
            logger.warning("classification batch unavailable: %s", batch["id"])
        except Exception:
            logger.error("could not reconcile classification batch %s", batch["id"])
            if age < timedelta(hours=25):
                for _, tenant in payload["mapping"].values():
                    _bump(counts, tenant, "pending")
                active.update(pc.paper.dedup_key() for pc in pending)
                continue
        outcomes.extend(await _finish(batch["id"], pending, labels, tick, counts))
    return outcomes, active


async def _record_outcomes(results):
    flagged = sum(1 for r in results if r.status is ScreenStatus.FLAGGED)
    discarded = sum(
        1
        for r in results
        if r.status in (ScreenStatus.DISCARDED_PREFILTER, ScreenStatus.DISCARDED_LLM)
    )
    errored = sum(1 for r in results if r.status is ScreenStatus.ERROR)
    # Scanned counts papers that reached a terminal outcome (errors retry later).
    scanned = flagged + discarded

    await rc.incr_metric("papers_scanned", scanned)
    await rc.incr_metric("papers_flagged", flagged)
    await rc.incr_metric("papers_discarded", discarded)
    if errored:
        await rc.incr_metric("errors", errored)

    return {
        "scanned": scanned,
        "flagged": flagged,
        "discarded": discarded,
        "errors": errored,
    }


_tick_lock = asyncio.Lock()


async def run_once() -> dict:
    """Run a single ingestion tick. Returns a summary dict of counters.

    Safe to call directly (tests, manual trigger) — independent of the scheduler.
    """
    try:
        async with _tick_lock, store.work_fence():
            if await store.pending_erasures():
                return {}
            return await _run_tick()
    except Exception:
        await record("tick", time=now(), outcome="error")
        raise


_query_cursor = 0
_query_watermarks = {}
MAX_QUERIES_PER_TICK = 16


def query_plan(settings, workspaces, cfg):
    jobs = []
    for source in dict.fromkeys(settings.sources_enabled):
        if source == "arxiv":
            defaults = settings.source_options.get(source) or cfg.arxiv_categories
        elif source == "pubmed":
            defaults = settings.source_options.get(source) or [cfg.pubmed_query]
        elif source == "jstage":
            defaults = settings.source_options.get(source, [])
        else:
            jobs.append((source, None))
            continue
        values = dict.fromkeys(defaults)
        for criteria in workspaces:
            values.update(dict.fromkeys(criteria.get(source, [])))
        jobs.extend((source, value) for value in values or [None])
    return jobs


async def _run_tick():
    global _query_cursor
    cfg = get_config()
    started = time.monotonic()
    counts = _tick_counts()
    recovered, active = await reconcile_batches(counts)
    # The tick snapshot (global settings + every tenant's prefs and corpus) is
    # loaded once and shared across the whole tick. Guard the read: without it
    # we can't screen anything.
    try:
        tick = await screener.load_tick_context()
    except Exception:  # noqa: BLE001 — without the snapshot we can't run; bail cleanly
        logger.error("could not load tick context; skipping ingestion tick")
        await rc.incr_metric("errors")
        if recovered:
            await _record_outcomes(recovered)
        stamp = now()
        await _record_counts(counts, stamp)
        await record("tick", time=stamp, outcome="error")
        return {"scanned": 0, "flagged": 0, "discarded": 0, "errors": 1}
    if not any(tick.corpora.values()):
        _query_watermarks.clear()
        if recovered:
            # Batches reconciled above still count, even though this tick fetches nothing.
            await _record_outcomes(recovered)
        scheduler.waiting_for_context = True
        stamp = now()
        await _record_counts(counts, stamp)
        await record("tick", time=stamp, outcome="skipped_no_context")
        return {"scanned": 0, "flagged": 0, "discarded": 0, "errors": 0, "outcome": "skipped_no_context"}

    for tid in tick.corpora:
        counts[tid]["fetched"] = 0
    failed_sources = set()
    if not cfg.auth_disabled:
        for tenant_id, corpus in tick.corpora.items():
            if not corpus:
                continue
            from fastapi import HTTPException
            try:
                usage = await store.workspace_quota(tenant_id)
            except HTTPException as exc:
                if exc.status_code == 410:
                    continue
                raise
            remaining = min(usage[k]["limit"] - usage[k]["used"] for k in ("classifications", "monthly_classifications"))
            if remaining > 0:
                for paper in (await store.deferred_papers(tenant_id))[:remaining]:
                    result = await screener.screen(paper, tenant_id)
                    if result.status is not ScreenStatus.ERROR:
                        await store.finish_deferred(tenant_id, paper.id)
    dedup_errors = 0
    settings = tick.settings

    try:
        since = await rc.get_last_run()
    except Exception:  # noqa: BLE001 — fall back to a full window; dedup absorbs it
        logger.warning("could not read last_run; using open window")
        since = None

    # --- Fetch + dedup ---
    # max_papers_per_tick is a safeguard for unattended runs: once reached we stop
    # marking papers seen, so the overflow is re-fetched and screened next tick
    # rather than dropped. 0 disables the cap.
    cap = cfg.max_papers_per_tick
    deferred = False
    new_papers = []
    jobs = query_plan(settings, await store.active_source_criteria(), cfg)
    offset = _query_cursor % len(jobs) if jobs else 0
    for obsolete in _query_watermarks.keys() - set(jobs):
        del _query_watermarks[obsolete]
    tick_start = datetime.now(timezone.utc)
    completed_queries = []
    checked_keys = set(active)
    rotated = jobs[offset:] + jobs[:offset]
    for source_name, criterion in rotated[:MAX_QUERIES_PER_TICK]:
        if cap and len(new_papers) >= cap:
            deferred = True
            break
        _query_cursor += 1
        try:
            options = {source_name: [criterion]} if criterion else {}
            source = sources.build_source(source_name, options)
            window = _query_watermarks.get((source_name, criterion), since)
            fetched = await source.fetch(window)
            await record("source:" + source_name, time=now(), count=len(fetched), error=getattr(source, "fetch_error", None))
            if getattr(source, "fetch_error", None):
                failed_sources.add(source_name)
                deferred = True
        except Exception as exc:  # noqa: BLE001 — one bad source must not kill the tick
            deferred = True
            first_failure = source_name not in failed_sources
            failed_sources.add(source_name)
            category = cause(exc)
            status = getattr(getattr(exc, "response", None), "status_code", None)
            await record("source:" + source_name, time=now(), count=None, error=category)
            logger.warning("source %s fetch failed status=%s category=%s", source_name,
                           status if isinstance(status, int) else None, category)
            if first_failure:
                await rc.incr_metric("errors")
            continue
        for paper in fetched:
            if cap and len(new_papers) >= cap:
                deferred = True
                break
            try:
                key = paper.dedup_key()
                if key in checked_keys:
                    continue
                if await store.mark_seen(key):
                    new_papers.append(paper)
                checked_keys.add(key)
            except Exception:  # noqa: BLE001 — dedup blip: skip this paper, not the tick
                dedup_errors += 1
                logger.warning("dedup check failed for %s", paper.id)
                await rc.incr_metric("errors")
        else:
            if not getattr(source, "fetch_error", None):
                completed_queries.append((source_name, criterion))
    if deferred:
        logger.info(
            "max_papers_per_tick (%d) reached; overflow deferred to next tick", cap
        )

    # --- Screen new papers ---
    # Two phases with the Batch API in between:
    #   Phase A (per-paper, bounded concurrency): Stage 0 abstract-rescue +
    #     Stage 1 one-KNN-across-all-tenants prefilter. Yields terminal
    #     discards/errors or a PendingClassification naming interested tenants.
    #   Batch: every (paper, tenant) pair in the tick → ONE Anthropic Batch API
    #     job (shared rubric cache block; per-tenant corpus blocks).
    #   Phase B (per-paper, bounded concurrency): per-pair discard/flag writes,
    #     no retained PDFs, per-tenant durable counters.
    semaphore = asyncio.Semaphore(cfg.screen_concurrency)
    # Paper-level terminal outcomes (one entry per decided paper) for the
    # global counters; per-tenant detail lives in the durable tenant_metrics.
    results: list[screener.ScreenResult] = recovered

    async def _unmark(paper) -> None:
        # Self-heal: let a transiently-failed paper be retried next tick.
        try:
            await store.unmark_seen(paper.dedup_key())
        except Exception:  # noqa: BLE001 — best-effort; dedup resolves it eventually
            logger.warning("unmark_seen failed for %s", paper.id)

    # Phase A
    async def _prefilter_one(paper):
        async with semaphore:
            return paper, await screener.screen_prefilter(paper, tick)

    prefiltered = await asyncio.gather(*[_prefilter_one(p) for p in new_papers])

    pending: list[screener.PendingClassification] = []
    for paper, outcome in prefiltered:
        if isinstance(outcome, screener.PendingClassification):
            if not cfg.auth_disabled:
                from fastapi import HTTPException
                from ..quotas import reserve
                admitted = []
                for tenant_id, similarity in outcome.interested:
                    try:
                        await reserve(tenant_id, "classifications")
                    except HTTPException as exc:
                        if exc.status_code == 410:
                            continue
                        if exc.status_code != 429:
                            raise
                        await store.defer_workspace_paper(tenant_id, paper)
                    else:
                        admitted.append((tenant_id, similarity))
                outcome.interested = admitted
            if outcome.interested:
                for tenant, _ in outcome.interested:
                    _bump(counts, tenant, "passed_prefilter")
                pending.append(outcome)
        else:  # terminal ScreenResult from Phase A
            results.append(outcome)
            if outcome.status is ScreenStatus.ERROR:
                for values in counts.values():
                    values["errors"] += 1
                await _unmark(paper)

    # Batch (Stage 2) — ONE submission covering every (paper, tenant) pair.
    erasing = {row['id'] for row in await store.pending_erasures()}
    pairs = [
        (pc.paper, tenant_id, tick.corpora.get(tenant_id, []), pc.matches_for(tenant_id))
        for pc in pending
        for tenant_id, _sim in pc.interested if tenant_id not in erasing
    ]
    batch_id = None

    async def submitted(provider_id, custom_ids):
        nonlocal batch_id
        tick.classification_model = cfg.classify_model
        for _, tenant, _, _ in pairs:
            tick.corpus_fingerprint(tenant)
        payload = {
            "papers": _papers.dump_python(pending, mode="json"),
            "tick": _tick.dump_python(tick, mode="json"),
            "mapping": {key: [paper.id, tenant] for key, (paper, tenant, _, _)
                        in zip(custom_ids, pairs, strict=True)},
        }
        await store.record_batch(provider_id, cfg.classify_model, payload)
        batch_id = provider_id

    label_map: dict = {}
    if pairs:
        try:
            label_map = await llm.classify_batch(pairs, on_submitted=submitted)
        except Exception:  # noqa: BLE001 — BatchTimeout or transport failure
            # Only pre-checkpoint failures release papers for resubmission.
            logger.error("classification batch failed; deferring papers")
            label_map = {}
            if batch_id:
                for _, tenant, _, _ in pairs:
                    _bump(counts, tenant, "pending")
                pending = []
                deferred = True

    if batch_id and pending:
        results.extend(await _finish(batch_id, pending, label_map, tick, counts))
    else:
        for pc in pending:
            results.append(await _finalize_one(pc, label_map, tick, counts))

    summary = await _record_outcomes(results)
    errored = summary['errors']

    # End-of-tick housekeeping (best-effort; never fails the tick).
    await _housekeeping(cfg)

    await rc.set_metric("last_run_duration_s", round(time.monotonic() - started, 2))
    if not active and not errored and not dedup_errors and not (batch_id and not pending):
        for job in completed_queries:
            _query_watermarks[job] = tick_start
    if len(jobs) <= MAX_QUERIES_PER_TICK and not deferred and not active and not errored and not dedup_errors:
        await rc.set_last_run()

    stamp = now()
    for tid in tick.corpora:
        counts[tid]["fetched"] = len(new_papers)
    await _record_counts(counts, stamp)
    failed = failed_sources or dedup_errors or errored or any(v["errors"] for v in counts.values())
    await record("tick", time=stamp, outcome="error" if failed else "ok")
    logger.info("ingestion tick complete: %s", summary)
    return summary


class IngestionScheduler:
    """Owns the APScheduler job and its lifecycle."""

    def __init__(self) -> None:
        self.waiting_for_context = False
        self.scheduler = AsyncIOScheduler()
        self._wake_after_skip = False
        from apscheduler.events import EVENT_JOB_EXECUTED
        self.scheduler.add_listener(self._after_execution, EVENT_JOB_EXECUTED)

    def _after_execution(self, event):
        # A wake-up submitted while the skipping job is still running can
        # collide with max_instances=1. Re-arm it once that job has finished.
        if event.job_id == _JOB_ID and self._wake_after_skip:
            self._wake_after_skip = False
            if (event.retval or {}).get("outcome") == "skipped_no_context":
                self._wake_now()

    def _wake_now(self):
        from datetime import datetime, timezone
        self.scheduler.modify_job(_JOB_ID, next_run_time=datetime.now(timezone.utc))

    async def start(self, run_immediately: bool = True) -> None:
        counts = _tick_counts()
        async with store.work_fence():
            recovered, _ = await reconcile_batches(counts)
            if recovered:
                await _record_outcomes(recovered)
            if counts:
                stamp = now()
                await _record_counts(counts, stamp)
                await record("tick", time=stamp, outcome="error" if any(v["errors"] for v in counts.values()) else "ok")
        settings = await store.get_settings()
        kwargs = {}
        if run_immediately:
            from datetime import datetime, timezone

            kwargs["next_run_time"] = datetime.now(timezone.utc)
        self.scheduler.add_job(
            run_once,
            trigger="interval",
            seconds=settings.poll_interval_seconds,
            id=_JOB_ID,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            **kwargs,
        )
        if not self.scheduler.running:
            self.scheduler.start()

    def context_ready(self):
        if self.waiting_for_context and self.scheduler.running:
            self._wake_after_skip = True
            self._wake_now()
            self.waiting_for_context = False

    def reschedule(self, seconds: int) -> None:
        """Update the tick interval live (called when settings change)."""
        if self.scheduler.get_job(_JOB_ID):
            self.scheduler.reschedule_job(_JOB_ID, trigger="interval", seconds=seconds)

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)


# Process-wide singleton used by main.py's lifespan.
scheduler = IngestionScheduler()
