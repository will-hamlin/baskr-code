"""Tests for the retrospective backfill (pipeline/backfill.py).

External recall (OpenAlex) and the screener are stubbed; these exercise query
generation, the two-layer dedup (global guard read-only + per-tenant backfill
claims), tenant scoping, metric bookkeeping, and the never-raises contract.
"""

import pytest

from app import config
from app.models import (
    DEFAULT_TENANT_ID,
    ContextItem,
    ContextType,
    FlaggedPaper,
    Label,
    Paper,
    Source,
)
from app.pipeline import backfill, screener
from app.pipeline.screener import ScreenResult, ScreenStatus
from app.storage import redis_client as rc
from app.storage import store

T = DEFAULT_TENANT_ID


def _paper(doi, title="A prior paper", abstract="prior work abstract"):
    return Paper(title=title, source=Source.OPENALEX, doi=doi, abstract=abstract)


def _flagged(paper, label=Label.CONTRADICTS, tenant_id=T):
    return FlaggedPaper(
        **paper.model_dump(), label=label, reason="because", tenant_id=tenant_id
    )


@pytest.fixture
def patch_backfill(monkeypatch):
    """Stub external recall + screening; cases override the return values."""
    state = {
        "candidates": [_paper("10.1/a"), _paper("10.1/b")],
        # doi -> (status, label)
        "outcomes": {},
        # (doi, tenant_id) calls observed by the fake screener
        "screened_pairs": [],
    }

    async def fake_search(query, per_page):
        return list(state["candidates"])

    async def fake_screen(paper, tenant_id=T):
        state["screened_pairs"].append((paper.doi, tenant_id))
        status, label = state["outcomes"].get(
            paper.doi, (ScreenStatus.FLAGGED, Label.CONTRADICTS)
        )
        fp = _flagged(paper, label, tenant_id) if status is ScreenStatus.FLAGGED else None
        return ScreenResult(status=status, paper=fp)

    monkeypatch.setattr(backfill, "_search_openalex", fake_search)
    monkeypatch.setattr(screener, "screen", fake_screen)
    return state


# ---------------------------------------------------------------------------
# build_queries
# ---------------------------------------------------------------------------


def test_build_queries_single_line():
    item = ContextItem(text="CRISPR base editing off-target effects", type=ContextType.QUESTION)
    assert backfill.build_queries(item) == ["CRISPR base editing off-target effects"]


def test_build_queries_strips_demo_marker_and_punctuation():
    item = ContextItem(text="[DEMO] Does TP53 loss drive resistance?", type=ContextType.FINDING)
    queries = backfill.build_queries(item)
    assert queries == ["Does TP53 loss drive resistance"]
    assert "[DEMO]" not in queries[0]


def test_build_queries_splits_first_line_of_blob():
    item = ContextItem(
        text="Title line about protein folding\n\nlong abstract body goes here",
        type=ContextType.NOTE,
    )
    queries = backfill.build_queries(item)
    # First line (tight) plus the whole blob (broad), in that order.
    assert queries[0] == "Title line about protein folding"
    assert len(queries) == 2
    assert "abstract body" in queries[1]


def test_build_queries_respects_max():
    item = ContextItem(text="line one\n\nline two body", type=ContextType.NOTE)
    assert len(backfill.build_queries(item, max_queries=1)) == 1


def test_build_queries_empty():
    assert backfill.build_queries(ContextItem(text="   ", type=ContextType.NOTE)) == []


# ---------------------------------------------------------------------------
# backfill_context_item
# ---------------------------------------------------------------------------


async def test_backfill_flags_prior_papers(fake_redis, patch_backfill):
    item = ContextItem(text="soft actor critic is most sample efficient", type=ContextType.FINDING)
    summary = await backfill.backfill_context_item(item)

    assert summary.recalled == 2
    assert summary.screened == 2
    assert summary.flagged == 2
    assert summary.by_label == {"CONTRADICTS": 2}
    assert len(summary.flagged_ids) == 2

    m = await rc.get_metrics()
    assert m.backfill_recalled == 2
    assert m.backfill_flagged == 2
    assert m.papers_flagged == 2
    assert m.papers_scanned == 2


async def test_backfill_marks_candidates_as_retrospective(fake_redis, patch_backfill, monkeypatch):
    seen = {}

    async def capture_screen(paper, tenant_id=T):
        seen[paper.doi] = paper.retrospective
        return ScreenResult(status=ScreenStatus.FLAGGED, paper=_flagged(paper))

    monkeypatch.setattr(screener, "screen", capture_screen)
    await backfill.backfill_context_item(ContextItem(text="q", type=ContextType.QUESTION))
    assert seen == {"10.1/a": True, "10.1/b": True}


async def test_backfill_screens_under_items_tenant(fake_redis, patch_backfill):
    """The run belongs to the tenant who added the context item — every candidate
    is screened for THAT tenant."""
    item = ContextItem(text="q", type=ContextType.QUESTION, tenant_id="lab-a")
    summary = await backfill.backfill_context_item(item)
    assert summary.tenant_id == "lab-a"
    assert patch_backfill["screened_pairs"] == [
        ("10.1/a", "lab-a"),
        ("10.1/b", "lab-a"),
    ]


async def test_backfill_never_writes_global_guard(fake_redis, patch_backfill):
    """THE poisoning regression (known-issues #1): a successful backfill must
    leave the global seen_dois guard untouched, so the forward pipeline can
    still screen these papers for every other tenant."""
    item = ContextItem(text="q", type=ContextType.QUESTION, tenant_id="lab-a")
    summary = await backfill.backfill_context_item(item)
    assert summary.flagged == 2
    assert await store.is_seen(_paper("10.1/a").dedup_key()) is False
    assert await store.is_seen(_paper("10.1/b").dedup_key()) is False


async def test_backfill_skips_globally_seen_readonly(fake_redis, patch_backfill):
    # Pretend one candidate was already ingested by the forward poller — it was
    # screened for EVERY tenant there, so backfill skips it (read-only check).
    await store.mark_seen(_paper("10.1/a").dedup_key())

    item = ContextItem(text="q", type=ContextType.QUESTION)
    summary = await backfill.backfill_context_item(item)

    # Recalled 2, but only the unseen one is screened/flagged.
    assert summary.recalled == 2
    assert summary.screened == 1
    assert summary.flagged == 1


async def test_backfill_dedups_across_two_runs_same_tenant(fake_redis, patch_backfill):
    item = ContextItem(text="q", type=ContextType.QUESTION)
    first = await backfill.backfill_context_item(item)
    assert first.screened == 2
    # Same candidates surface for a second context item of the SAME tenant →
    # already claimed in backfill_seen.
    second = await backfill.backfill_context_item(ContextItem(text="q2", type=ContextType.NOTE))
    assert second.screened == 0


async def test_backfill_other_tenant_can_screen_same_candidates(
    fake_redis, patch_backfill
):
    """Per-tenant claims: lab-a's backfill must not consume the candidates for
    lab-b — each tenant screens against its own context."""
    a = await backfill.backfill_context_item(
        ContextItem(text="q", type=ContextType.QUESTION, tenant_id="lab-a")
    )
    assert a.screened == 2
    b = await backfill.backfill_context_item(
        ContextItem(text="q", type=ContextType.QUESTION, tenant_id="lab-b")
    )
    assert b.screened == 2
    assert ("10.1/a", "lab-b") in patch_backfill["screened_pairs"]


async def test_backfill_error_releases_claim_for_retry(fake_redis, fake_db, patch_backfill):
    patch_backfill["outcomes"] = {"10.1/a": (ScreenStatus.ERROR, None)}
    item = ContextItem(text="q", type=ContextType.QUESTION)
    summary = await backfill.backfill_context_item(item)

    assert summary.errors == 1
    # The errored candidate's per-tenant claim was released → a later backfill
    # for the same tenant retries it; the successful one stays claimed.
    key_a = (_paper("10.1/a").dedup_key(), T)
    key_b = (_paper("10.1/b").dedup_key(), T)
    assert key_a not in fake_db.backfill_seen
    assert key_b in fake_db.backfill_seen
    # A released claim may later belong to another run, so it is not reported.
    assert summary.dedup_keys == [key_b[0]]
    # And the global guard was never touched either way.
    assert await store.is_seen(_paper("10.1/b").dedup_key()) is False


async def test_backfill_per_tenant_metrics(fake_redis, fake_db, patch_backfill):
    item = ContextItem(text="q", type=ContextType.QUESTION, tenant_id="lab-a")
    await backfill.backfill_context_item(item)
    m = await fake_db.get_tenant_metrics("lab-a")
    assert m.get("backfill_recalled") == 2
    assert m.get("backfill_flagged") == 2


async def test_backfill_disabled_skips(fake_redis, patch_backfill, monkeypatch):
    monkeypatch.setenv("BACKFILL_ENABLED", "false")
    config.get_config.cache_clear()
    try:
        summary = await backfill.backfill_context_item(
            ContextItem(text="q", type=ContextType.QUESTION)
        )
        assert summary.skipped is True
        assert summary.screened == 0
    finally:
        config.get_config.cache_clear()


async def test_backfill_candidate_cap(fake_redis, patch_backfill, monkeypatch):
    monkeypatch.setenv("BACKFILL_MAX_CANDIDATES", "1")
    config.get_config.cache_clear()
    try:
        summary = await backfill.backfill_context_item(
            ContextItem(text="q", type=ContextType.QUESTION)
        )
        assert summary.recalled == 1
        assert summary.screened == 1
    finally:
        config.get_config.cache_clear()


async def test_recall_dedups_same_work_across_queries(fake_redis, monkeypatch):
    # Two queries both return the same DOI → screened once.
    async def fake_search(query, per_page):
        return [_paper("10.1/dup", title=f"hit for {query}")]

    async def fake_screen(paper, tenant_id=T):
        return ScreenResult(status=ScreenStatus.FLAGGED, paper=_flagged(paper))

    monkeypatch.setattr(backfill, "_search_openalex", fake_search)
    monkeypatch.setattr(screener, "screen", fake_screen)

    item = ContextItem(text="title line\n\nbody text differs", type=ContextType.NOTE)
    summary = await backfill.backfill_context_item(item)
    assert len(summary.queries) == 2  # two distinct queries generated
    assert summary.recalled == 1      # but deduped to one candidate
    assert summary.screened == 1


async def test_run_safe_never_raises(fake_redis, monkeypatch):
    async def boom(item):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(backfill, "backfill_context_item", boom)
    # Should swallow the error, not propagate.
    await backfill.run_safe(ContextItem(text="q", type=ContextType.NOTE))
