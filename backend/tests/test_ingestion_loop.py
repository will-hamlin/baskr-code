import pytest

from app import llm
from app.models import DEFAULT_TENANT_ID, Label, Paper, Source
from app.pipeline import ingestion_loop, screener, sources
from app.pipeline.screener import (
    PairResult,
    PendingClassification,
    ScreenResult,
    ScreenStatus,
)
from app.storage import redis_client as rc
from app.storage import store

T = DEFAULT_TENANT_ID


async def test_batch_prompt_matches_stay_with_their_tenant(fake_redis, patch_pipeline, monkeypatch):
    from app.models import ContextItem
    own = ContextItem(text="Own context")
    other = ContextItem(text="Private other context", tenant_id="other")
    captured = []

    async def prefilter(paper, tick, only_tenant=None):
        return PendingClassification(paper=paper, interested=[(T, .8), ("other", .9)],
                                     matched_context=[other, own])

    async def batch(items, **kwargs):
        captured.extend(items)
        return {(p.id, tenant): (Label.ANSWERS, "Reason", "keyword", 80)
                for p, tenant, corpus, matches in items}

    monkeypatch.setattr(screener, "screen_prefilter", prefilter)
    monkeypatch.setattr(llm, "classify_batch", batch)
    await ingestion_loop.run_once()
    assert captured
    for paper, tenant, corpus, matches in captured:
        assert matches and all(c.tenant_id == tenant for c in matches)


class FakeSource:
    def __init__(self, papers):
        self._papers = papers

    async def fetch(self, since):
        return self._papers


def _paper(doi):
    return Paper(title=f"P {doi}", source=Source.ARXIV, doi=doi, abstract="a")


@pytest.fixture
async def patch_pipeline(monkeypatch, fake_redis):
    """Drive the Phase-A / batch / Phase-B pipeline per paper by DOI.

    Multi-tenant seams: prefilter yields interested-tenant lists (default: the
    default tenant), the batch resolves (paper, tenant) pairs, finalize_paper
    yields per-pair results.
    """
    from app.models import ContextItem
    for tenant in (T, "other", "lab-a", "lab-b"):
        await store.add_context(ContextItem(text="Research", tenant_id=tenant))
    state = {
        "papers": {Source.ARXIV: [_paper("10.1/a"), _paper("10.1/b")]},
        # doi -> "classify" (default, needs Stage 2) | "discard" | "error"
        "prefilter": {},
        # doi -> list of interested tenant ids (default: [default tenant])
        "interested": {},
        # (doi, tenant) -> (Label, reason, keyword) | None (None → omitted from batch map)
        "labels": {},
        # (doi, tenant) -> ScreenStatus produced by finalize (default FLAGGED)
        "final": {},
        # if set, classify_batch raises this
        "batch_exc": None,
    }

    def fake_build(name, source_options=None):
        return FakeSource(state["papers"].get(name, []))

    async def fake_prefilter(paper, tick, only_tenant=None):
        kind = state["prefilter"].get(paper.doi, "classify")
        if kind == "discard":
            return ScreenResult(ScreenStatus.DISCARDED_PREFILTER)
        if kind == "error":
            return ScreenResult(ScreenStatus.ERROR)
        tenants = state["interested"].get(paper.doi, [T])
        return PendingClassification(
            paper=paper,
            interested=[(t, 0.9) for t in tenants],
            top_similarity=0.9,
        )

    async def fake_classify_batch(items, **kwargs):
        if state["batch_exc"] is not None:
            raise state["batch_exc"]
        out = {}
        for paper, tenant_id, _ctx, _matched in items:
            label = state["labels"].get(
                (paper.doi, tenant_id), (Label.ANSWERS, "r", "kw", 75)
            )
            if label is not None:
                out[(paper.id, tenant_id)] = label
        return out

    async def fake_finalize_paper(pending, resolutions, tick):
        results = []
        for tenant_id in resolutions:
            status = state["final"].get(
                (pending.paper.doi, tenant_id), ScreenStatus.FLAGGED
            )
            results.append(PairResult(tenant_id, ScreenResult(status=status)))
        return results

    monkeypatch.setattr(sources, "build_source", fake_build)
    monkeypatch.setattr(screener, "screen_prefilter", fake_prefilter)
    monkeypatch.setattr(screener, "finalize_paper", fake_finalize_paper)
    monkeypatch.setattr(llm, "classify_batch", fake_classify_batch)
    return state


async def _only_arxiv():
    settings = await store.get_settings()
    settings.sources_enabled = [Source.ARXIV]
    await store.put_settings(settings)


async def test_tick_counts_and_dedups(fake_redis, patch_pipeline):
    # a → classify → flagged; b → discarded at the prefilter.
    patch_pipeline["prefilter"] = {"10.1/b": "discard"}
    await _only_arxiv()

    summary = await ingestion_loop.run_once()
    assert summary == {"scanned": 2, "flagged": 1, "discarded": 1, "errors": 0}

    m = await rc.get_metrics()
    assert m.papers_scanned == 2
    assert m.papers_flagged == 1
    assert m.papers_discarded == 1
    assert await rc.get_last_run() is not None


async def test_tick_dedup_skips_seen_on_second_run(fake_redis, patch_pipeline):
    await _only_arxiv()

    first = await ingestion_loop.run_once()
    assert first["scanned"] == 2
    # Second tick: same papers already in seen_dois → nothing new.
    second = await ingestion_loop.run_once()
    assert second["scanned"] == 0


async def test_source_failure_is_isolated(fake_redis, patch_pipeline, monkeypatch):
    def boom(name, source_options=None):
        if name is Source.ARXIV:
            raise RuntimeError("arxiv down")
        return FakeSource([_paper("10.2/ok")])

    monkeypatch.setattr(sources, "build_source", boom)
    settings = await store.get_settings()
    settings.sources_enabled = [Source.ARXIV, Source.BIORXIV]
    await store.put_settings(settings)

    summary = await ingestion_loop.run_once()
    # arxiv failed, biorxiv contributed 1 paper (classify → flagged).
    assert summary["scanned"] == 1
    m = await rc.get_metrics()
    assert m.errors == 1


async def test_max_papers_per_tick_caps_and_defers(
    fake_redis, patch_pipeline, monkeypatch
):
    """A per-tick cap bounds work; overflow is deferred (not dropped)."""
    from app import config

    monkeypatch.setenv("MAX_PAPERS_PER_TICK", "2")
    config.get_config.cache_clear()
    try:
        patch_pipeline["papers"] = {
            Source.ARXIV: [_paper("10.1/a"), _paper("10.1/b"), _paper("10.1/c")]
        }
        await _only_arxiv()

        # Tick 1: only 2 of the 3 papers are screened.
        first = await ingestion_loop.run_once()
        assert first["scanned"] == 2

        # The 3rd was never marked seen, so it's screened on the next tick.
        second = await ingestion_loop.run_once()
        assert second["scanned"] == 1

        # And nothing remains for a third tick.
        third = await ingestion_loop.run_once()
        assert third["scanned"] == 0
    finally:
        config.get_config.cache_clear()


async def test_batch_unresolved_paper_deferred(fake_redis, patch_pipeline):
    """A paper with NO resolved pair is an error and re-screened next tick."""
    # a resolves; b's only pair is omitted from the batch map (unresolvable).
    patch_pipeline["labels"] = {("10.1/b", T): None}
    await _only_arxiv()

    first = await ingestion_loop.run_once()
    assert first["flagged"] == 1
    assert first["errors"] == 1
    assert first["scanned"] == 1  # only the resolved paper reached an outcome

    # b was unmarked → next tick it re-screens. Give it a real label now.
    patch_pipeline["labels"] = {}
    second = await ingestion_loop.run_once()
    assert second["scanned"] == 1
    assert second["flagged"] == 1


async def test_batch_timeout_defers_all_pending(fake_redis, patch_pipeline):
    """When the whole batch times out, every pending paper defers to next tick."""
    patch_pipeline["batch_exc"] = llm.BatchTimeout("batch-1")
    await _only_arxiv()

    first = await ingestion_loop.run_once()
    assert first["flagged"] == 0
    assert first["errors"] == 2  # both papers deferred
    assert first["scanned"] == 0

    # Batch recovers next tick; both papers re-screen and flag.
    patch_pipeline["batch_exc"] = None
    second = await ingestion_loop.run_once()
    assert second["scanned"] == 2
    assert second["flagged"] == 2


async def test_multi_tenant_pairs_one_paper_level_flag(fake_redis, patch_pipeline):
    """A paper interesting two tenants yields two batch pairs but counts once in
    the paper-level global counters."""
    patch_pipeline["papers"] = {Source.ARXIV: [_paper("10.1/a")]}
    patch_pipeline["interested"] = {"10.1/a": ["lab-a", "lab-b"]}
    await _only_arxiv()

    summary = await ingestion_loop.run_once()
    assert summary == {"scanned": 1, "flagged": 1, "discarded": 0, "errors": 0}


async def test_partial_pair_failure_drops_pair_keeps_paper(
    fake_redis, fake_db, patch_pipeline
):
    """Some pairs resolved, one not: the paper stays seen (no retry), the dropped
    pair is counted in that tenant's durable error metric — the decided
    partial-failure story."""
    patch_pipeline["papers"] = {Source.ARXIV: [_paper("10.1/a")]}
    patch_pipeline["interested"] = {"10.1/a": ["lab-a", "lab-b"]}
    patch_pipeline["labels"] = {("10.1/a", "lab-b"): None}  # lab-b pair unresolved
    await _only_arxiv()

    first = await ingestion_loop.run_once()
    # lab-a's pair flagged → the paper reached a terminal outcome, no error.
    assert first == {"scanned": 1, "flagged": 1, "discarded": 0, "errors": 0}
    # The dropped pair is visible in lab-b's durable counters.
    assert await fake_db.get_tenant_metrics("lab-b") == {"errors": 1}

    # The paper stays marked seen — it does NOT retry next tick.
    second = await ingestion_loop.run_once()
    assert second["scanned"] == 0


async def test_housekeeping_prunes_and_unindexes(
    fake_redis, fake_db, patch_pipeline, monkeypatch
):
    """End-of-tick housekeeping ring-buffers the feed and drops the pruned pairs'
    vector entries — except archived ones."""
    from datetime import datetime, timezone

    from app import config, vector_store
    from app.models import FlaggedPaper

    monkeypatch.setenv("MAX_FLAGGED_PER_TENANT", "1")
    config.get_config.cache_clear()
    removed = []

    async def fake_remove(pairs):
        removed.extend(pairs)
        return len(pairs)

    monkeypatch.setattr(vector_store, "remove_papers", fake_remove)
    try:
        # Seed two old flagged rows (cap is 1); archive the older one.
        older = FlaggedPaper(
            title="older", source=Source.ARXIV, label=Label.ANSWERS, reason="r",
            flagged_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
        )
        newer = FlaggedPaper(
            title="newer", source=Source.ARXIV, label=Label.ANSWERS, reason="r",
            flagged_at=datetime(2021, 1, 1, tzinfo=timezone.utc),
        )
        await fake_db.save_flagged(older)
        await fake_db.save_flagged(newer)
        patch_pipeline["papers"] = {}  # nothing new this tick; housekeeping only
        await _only_arxiv()

        await ingestion_loop.run_once()

        # Ring buffer kept only the newest row...
        assert [p.title for p in await store.list_flagged(T)] == ["newer"]
        # ...and the pruned (non-archived) pair lost its vector entry.
        assert removed == [(older.id, T)]
    finally:
        config.get_config.cache_clear()


async def test_housekeeping_failure_never_fails_tick(
    fake_redis, patch_pipeline, monkeypatch
):
    async def boom(*a, **k):
        raise RuntimeError("prune exploded")

    monkeypatch.setattr(store, "prune_seen", boom)
    await _only_arxiv()
    summary = await ingestion_loop.run_once()
    # Both papers still screened and flagged; housekeeping failure only logged.
    assert summary["flagged"] == 2
    assert await rc.get_last_run() is not None


async def test_prefilter_error_is_unmarked_and_retried(fake_redis, patch_pipeline):
    """A Phase-A error unmarks the paper so it retries, without a batch call."""
    patch_pipeline["prefilter"] = {"10.1/a": "error", "10.1/b": "discard"}
    await _only_arxiv()

    first = await ingestion_loop.run_once()
    assert first["errors"] == 1
    assert first["discarded"] == 1
    assert first["scanned"] == 1  # only the discard reached an outcome

    # a (errored) retries next tick; make it resolve this time.
    patch_pipeline["prefilter"] = {}
    second = await ingestion_loop.run_once()
    assert second["scanned"] == 1
    assert second["flagged"] == 1

async def test_source_union_rotation_and_dedup(fake_db, patch_pipeline, monkeypatch):
    from app.models import Tenant
    cfg = ingestion_loop.get_config()
    monkeypatch.setattr(cfg, "max_papers_per_tick", 1)
    monkeypatch.setattr(ingestion_loop, "_query_cursor", 0)
    settings = await store.get_settings()
    settings.sources_enabled = [Source.PUBMED]
    settings.source_options = {"pubmed": ["shared"]}
    await store.put_settings(settings)
    for name in ("first", "second"):
        await fake_db.create_tenant(Tenant(id=name, name=name))
        await store.put_source_criteria(name, {"pubmed": ["shared", name]})
    queried = []
    def build(name, options):
        term = options[name][0]
        queried.append(term)
        return FakeSource([_paper(term + "/a"), _paper(term + "/b")])
    monkeypatch.setattr(sources, "build_source", build)
    for _ in range(3):
        assert (await ingestion_loop.run_once())["scanned"] == 1
    assert queried == ["shared", "first", "second"]

    monkeypatch.setattr(cfg, "max_papers_per_tick", 0)
    monkeypatch.setattr(ingestion_loop, "MAX_QUERIES_PER_TICK", 2)
    queried.clear()
    for _ in range(2):
        await ingestion_loop.run_once()
    assert queried == ["shared", "first", "second", "shared"]



async def test_over_quota_workspace_defers_only_its_pairs(fake_redis, patch_pipeline, monkeypatch):
    from app.config import get_config
    monkeypatch.setattr(get_config(), "auth_disabled", False)
    await _only_arxiv()
    await store.set_quota_override("lab-a", "classifications", 0)
    patch_pipeline["interested"] = {p.doi: ["lab-a", "lab-b"] for p in patch_pipeline["papers"][Source.ARXIV]}
    await ingestion_loop.run_once()
    waiting = await store.deferred_papers("lab-a")
    assert len(waiting) == 2
    assert not await store.deferred_papers("lab-b")
    assert (await store.workspace_quota("lab-b"))["classifications"]["used"] == 2
    for paper in waiting:
        assert await store.is_seen(paper.dedup_key())
    await store.set_quota_override("lab-a", "classifications", 1)
    async def classify(*args, **kwargs):
        return Label.ANSWERS, "reason", "keyword", 80
    monkeypatch.setattr(llm, "classify", classify)
    await ingestion_loop.run_once()
    assert len(await store.deferred_papers("lab-a")) == 1
    assert (await store.workspace_quota("lab-a"))["classifications"]["used"] == 1

async def test_pubmed_error_omits_query_and_key(fake_redis, patch_pipeline, monkeypatch, caplog):
    import httpx
    from app.config import get_config

    monkeypatch.setattr(get_config(), "ncbi_api_key", "placeholder-secret")
    monkeypatch.setattr(sources, "build_source", lambda *a, **kw: sources.PubMedSource("private-term"))

    async def rejected(url, params):
        request = httpx.Request("GET", url, params=params)
        httpx.Response(403, request=request).raise_for_status()

    monkeypatch.setattr(sources, "_http_get", rejected)
    settings = await store.get_settings()
    settings.sources_enabled = [Source.PUBMED]
    await store.put_settings(settings)
    await ingestion_loop.run_once()
    assert "status=403 category=auth" in caplog.text
    assert "placeholder-secret" not in caplog.text
    assert "private-term" not in caplog.text
