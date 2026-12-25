import pytest

from app import embeddings, llm, vector_store, pdf_processing
from app.models import DEFAULT_TENANT_ID, ContextItem, FlaggedPaper, Label, Paper, Source
from app.pipeline import abstract_resolver, screener
from app.pipeline.screener import PendingClassification, ScreenStatus
from app.storage import redis_client as rc
from app.storage import store
from app.vector_store import ContextMatch


def _paper(abstract="we study protein folding"):
    return Paper(title="A paper", source=Source.ARXIV, doi="10.1/x", abstract=abstract)


def _abstractless():
    return Paper(title="protein folding study", source=Source.ARXIV, doi="10.1/x", abstract=None)


async def test_evidence_and_prompt_matches_are_tenant_scoped(fake_redis, patch_stages, monkeypatch):
    own = ContextItem(text="Own historical context")
    other = ContextItem(text="Other tenant private context", tenant_id="other")
    patch_stages["matches"] = [
        ContextMatch(item=other, similarity=.99),
        ContextMatch(item=own, similarity=.8),
    ]
    captured = []

    async def classify(paper, corpus, matched):
        captured.extend(matched)
        return Label.ANSWERS, "Answer", "keyword", 80

    monkeypatch.setattr(llm, "classify", classify)
    result = await screener.screen(_paper())
    assert [c.id for c in captured] == [own.id]
    assert [c.id for c in result.paper.matched_context] == [own.id]
    assert result.paper.matched_context[0].score == .8


@pytest.fixture
def patch_stages(monkeypatch):
    """Patch the external stages; tests override return values per case."""
    state = {
        "matches": [ContextMatch(item=ContextItem(text="q"), similarity=0.9)],
        "classify": (Label.ANSWERS, "directly answers", "keyword phrase", 90),
    }

    async def fake_embed(text, *, cache=True):
        return [0.1] * 1536

    async def fake_search(embedding, k=5, tenant_id=None):
        return state["matches"]

    async def fake_classify(paper, ctx, matched=None):
        return state["classify"]

    async def fake_upsert(paper):
        return None

    monkeypatch.setattr(embeddings, "embed", fake_embed)
    monkeypatch.setattr(vector_store, "search_context", fake_search)
    monkeypatch.setattr(vector_store, "upsert_paper", fake_upsert)
    monkeypatch.setattr(llm, "classify", fake_classify)
    return state


async def test_flagged_paper_persisted(fake_redis, patch_stages):
    result = await screener.screen(_paper())
    assert result.status is ScreenStatus.FLAGGED
    assert isinstance(result.paper, FlaggedPaper)
    assert result.paper.label is Label.ANSWERS
    assert result.paper.keyword == "keyword phrase"
    assert result.paper.matched_context[0].text == "q"
    assert result.paper.matched_context[0].score == 0.9
    assert result.paper.top_similarity == pytest.approx(0.9)
    # Persisted to the queue + label/source metrics bumped.
    feed = await store.list_flagged(DEFAULT_TENANT_ID)
    assert len(feed) == 1
    m = await rc.get_metrics()
    assert m.by_label == {"ANSWERS": 1}
    assert m.by_source == {"arxiv": 1}


async def test_prefilter_discard_below_threshold(fake_redis, patch_stages):
    patch_stages["matches"] = [ContextMatch(item=ContextItem(text="q"), similarity=0.1)]
    result = await screener.screen(_paper())
    assert result.status is ScreenStatus.DISCARDED_PREFILTER
    assert await store.count_flagged(DEFAULT_TENANT_ID) == 0
    m = await rc.get_metrics()
    assert m.discarded_prefilter == 1


async def test_prefilter_discard_when_no_context(fake_redis, patch_stages):
    patch_stages["matches"] = []
    result = await screener.screen(_paper())
    assert result.status is ScreenStatus.DISCARDED_PREFILTER


async def test_prefilter_discard_does_not_cache(fake_redis, patch_stages):
    """A paper failing the vector threshold must not leave an embedding behind."""
    patch_stages["matches"] = [ContextMatch(item=ContextItem(text="q"), similarity=0.1)]
    p = _paper()
    result = await screener.screen(p)
    assert result.status is ScreenStatus.DISCARDED_PREFILTER
    assert await rc.get_cached_embedding(embeddings.text_hash(p.abstract)) is None


async def test_threshold_pass_caches_embedding(fake_redis, patch_stages):
    """Clearing the pre-filter commits the embedding to the cache for reuse."""
    p = _paper()
    result = await screener.screen(p)
    assert result.status is ScreenStatus.FLAGGED
    cached = await rc.get_cached_embedding(embeddings.text_hash(p.abstract))
    assert cached == pytest.approx([0.1] * 1536)


async def test_background_label_discarded(fake_redis, patch_stages):
    patch_stages["classify"] = (Label.BACKGROUND, "just background", "keyword", 10)
    result = await screener.screen(_paper())
    assert result.status is ScreenStatus.DISCARDED_LLM
    assert await store.count_flagged(DEFAULT_TENANT_ID) == 0
    m = await rc.get_metrics()
    assert m.discarded_llm == 1


async def test_flagging_never_downloads_or_retains_pdf(fake_redis, patch_stages, monkeypatch):
    from unittest.mock import AsyncMock
    download = AsyncMock(side_effect=AssertionError("finalization must not fetch PDFs"))
    monkeypatch.setattr(pdf_processing, "download_text", download)
    p = _paper()
    p.pdf_url = "https://example.org/paper.pdf"
    p.pdf_local_path = "/legacy/paper.pdf"
    p.thumbnail_local_path = "/legacy/paper.png"
    result = await screener.screen(p)
    assert result.status is ScreenStatus.FLAGGED
    assert result.paper.pdf_local_path is None
    assert result.paper.thumbnail_local_path is None
    download.assert_not_awaited()


async def test_empty_text_discarded(fake_redis, patch_stages):
    p = Paper(title="", source=Source.ARXIV, abstract=None)
    result = await screener.screen(p)
    assert result.status is ScreenStatus.DISCARDED_PREFILTER


# --- Abstract-resolver rescue path (abstract-less papers) -------------------


async def test_abstractless_resolved_real(fake_redis, patch_stages, monkeypatch):
    async def fake_resolve(paper):
        return ("a real abstract", False)

    monkeypatch.setattr(abstract_resolver, "resolve_abstract", fake_resolve)
    result = await screener.screen(_abstractless())
    assert result.status is ScreenStatus.FLAGGED
    assert result.paper.abstract == "a real abstract"
    assert result.paper.abstract_synthetic is False
    m = await rc.get_metrics()
    assert m.abstracts_resolved_real == 1
    assert m.abstracts_resolved_synthetic == 0


async def test_abstractless_resolved_synthetic(fake_redis, patch_stages, monkeypatch):
    async def fake_resolve(paper):
        return ("generated summary", True)

    monkeypatch.setattr(abstract_resolver, "resolve_abstract", fake_resolve)
    result = await screener.screen(_abstractless())
    assert result.status is ScreenStatus.FLAGGED
    assert result.paper.abstract == "generated summary"
    assert result.paper.abstract_synthetic is True
    m = await rc.get_metrics()
    assert m.abstracts_resolved_synthetic == 1


async def test_abstractless_title_gate_discards_before_resolving(
    fake_redis, patch_stages, monkeypatch
):
    # Title similarity below the gate → discard cheaply, never call the resolver.
    patch_stages["matches"] = [ContextMatch(item=ContextItem(text="q"), similarity=0.1)]
    called = {"resolve": False}

    async def fake_resolve(paper):
        called["resolve"] = True
        return (None, False)

    monkeypatch.setattr(abstract_resolver, "resolve_abstract", fake_resolve)
    result = await screener.screen(_abstractless())
    assert result.status is ScreenStatus.DISCARDED_PREFILTER
    assert called["resolve"] is False
    m = await rc.get_metrics()
    assert m.discarded_prefilter == 1


async def test_abstractless_unresolved_falls_back_to_title(
    fake_redis, patch_stages, monkeypatch
):
    async def fake_resolve(paper):
        return (None, False)

    monkeypatch.setattr(abstract_resolver, "resolve_abstract", fake_resolve)
    result = await screener.screen(_abstractless())
    # Title embedding still clears the vector threshold → flagged, abstract stays empty.
    assert result.status is ScreenStatus.FLAGGED
    assert result.paper.abstract is None
    assert result.paper.abstract_synthetic is False


# --- Phase A / Phase B split (the batch-classification pipeline) -------------


async def test_prefilter_returns_pending_with_interested_tenant(
    fake_redis, patch_stages
):
    """Phase A on a survivor names the interested tenants (owner of the match)."""
    tick = await screener.load_tick_context()
    outcome = await screener.screen_prefilter(_paper(), tick)
    assert isinstance(outcome, PendingClassification)
    assert outcome.top_similarity == pytest.approx(0.9)
    # The patched match's ContextItem defaults to the default tenant.
    assert outcome.interested == [(DEFAULT_TENANT_ID, pytest.approx(0.9))]
    # matched_context carries the Stage 1 KNN hit(s) separately from the corpus.
    assert [c.text for c in outcome.matched_context] == ["q"]


async def test_prefilter_discard_returns_screenresult(fake_redis, patch_stages):
    patch_stages["matches"] = [ContextMatch(item=ContextItem(text="q"), similarity=0.1)]
    tick = await screener.load_tick_context()
    outcome = await screener.screen_prefilter(_paper(), tick)
    assert isinstance(outcome, screener.ScreenResult)
    assert outcome.status is ScreenStatus.DISCARDED_PREFILTER


async def test_prefilter_per_tenant_thresholds(fake_redis, fake_db, patch_stages):
    """One KNN, grouped by owner: each tenant's top match is judged against THAT
    tenant's own vector threshold."""
    from app.models import Tenant, TenantSettings

    patch_stages["matches"] = [
        ContextMatch(item=ContextItem(text="q", tenant_id="lab-a"), similarity=0.6),
        ContextMatch(item=ContextItem(text="q", tenant_id="lab-b"), similarity=0.5),
    ]
    # lab-b demands 0.7 — its 0.5 match fails; lab-a's default 0.35 passes.
    # (Settings only load for tenants that exist, so create the rows.)
    await fake_db.create_tenant(Tenant(id="lab-a", name="Lab A"))
    await fake_db.create_tenant(Tenant(id="lab-b", name="Lab B"))
    await fake_db.put_tenant_settings("lab-b", TenantSettings(vector_threshold=0.7))

    tick = await screener.load_tick_context()
    outcome = await screener.screen_prefilter(_paper(), tick)
    assert isinstance(outcome, PendingClassification)
    assert outcome.interested == [("lab-a", pytest.approx(0.6))]


async def test_prefilter_unconfigured_tenant_inherits_global_threshold(
    fake_redis, fake_db, patch_stages
):
    """A tenant with no stored TenantSettings row screens against the GLOBAL
    vector_threshold — PUT /api/settings keeps working (regression guard: the
    fan-out rework must not pin unconfigured tenants to hardcoded defaults)."""
    patch_stages["matches"] = [ContextMatch(item=ContextItem(text="q"), similarity=0.6)]
    s = await store.get_settings()
    s.vector_threshold = 0.7  # user raised the global floor above the 0.6 match
    await store.put_settings(s)

    tick = await screener.load_tick_context()
    outcome = await screener.screen_prefilter(_paper(), tick)
    assert isinstance(outcome, screener.ScreenResult)
    assert outcome.status is ScreenStatus.DISCARDED_PREFILTER

    # An explicitly-tuned tenant overrides the global value.
    from app.models import TenantSettings

    await fake_db.put_tenant_settings(
        DEFAULT_TENANT_ID, TenantSettings(vector_threshold=0.5)
    )
    tick = await screener.load_tick_context()
    outcome = await screener.screen_prefilter(_paper(), tick)
    assert isinstance(outcome, PendingClassification)


async def test_finalize_unconfigured_tenant_inherits_global_discard_labels(
    fake_redis, fake_db, patch_stages
):
    """Global discard_labels (PR #19's configurable rule) still applies to
    tenants without their own stored settings."""
    s = await store.get_settings()
    s.discard_labels = [Label.EXTENDS]  # discard EXTENDS globally; keep BACKGROUND
    await store.put_settings(s)

    tick = await screener.load_tick_context()
    pending = PendingClassification(
        paper=_paper(), interested=[(DEFAULT_TENANT_ID, 0.8)], top_similarity=0.8
    )
    pairs = await screener.finalize_paper(
        pending, {DEFAULT_TENANT_ID: (Label.EXTENDS, "e", "", 70)}, tick
    )
    assert pairs[0].result.status is ScreenStatus.DISCARDED_LLM

    pairs = await screener.finalize_paper(
        pending, {DEFAULT_TENANT_ID: (Label.BACKGROUND, "b", "", 15)}, tick
    )
    assert pairs[0].result.status is ScreenStatus.FLAGGED  # BACKGROUND now kept


async def test_finalize_flags_and_persists(fake_redis, patch_stages):
    tick = await screener.load_tick_context()
    pending = PendingClassification(
        paper=_paper(), interested=[(DEFAULT_TENANT_ID, 0.8)], top_similarity=0.8
    )
    pairs = await screener.finalize_paper(
        pending,
        {DEFAULT_TENANT_ID: (Label.ANSWERS, "answers it", "keyword phrase", 70)},
        tick,
    )
    assert len(pairs) == 1
    result = pairs[0].result
    assert result.status is ScreenStatus.FLAGGED
    assert result.paper.label is Label.ANSWERS
    assert result.paper.reason == "answers it"
    assert result.paper.keyword == "keyword phrase"
    assert result.paper.top_similarity == pytest.approx(0.8)
    feed = await store.list_flagged(DEFAULT_TENANT_ID)
    assert len(feed) == 1
    m = await rc.get_metrics()
    assert m.by_label == {"ANSWERS": 1}


async def test_finalize_discards_background(fake_redis, patch_stages):
    tick = await screener.load_tick_context()
    pending = PendingClassification(
        paper=_paper(), interested=[(DEFAULT_TENANT_ID, 0.8)], top_similarity=0.8
    )
    pairs = await screener.finalize_paper(
        pending, {DEFAULT_TENANT_ID: (Label.BACKGROUND, "just background", "", 15)}, tick
    )
    assert pairs[0].result.status is ScreenStatus.DISCARDED_LLM
    assert await store.count_flagged(DEFAULT_TENANT_ID) == 0
    m = await rc.get_metrics()
    assert m.discarded_llm == 1


async def test_finalize_logs_training_data_for_flags_and_discards(
    fake_redis, fake_db, patch_stages
):
    """Every Stage-2 outcome — flag AND rule-discard — lands in the flywheel
    training log with the tenant, per-tenant similarity, and corpus hash."""
    tick = await screener.load_tick_context()
    pending = PendingClassification(
        paper=_paper(),
        interested=[("lab-a", 0.8), ("lab-b", 0.6)],
        top_similarity=0.8,
    )
    await screener.finalize_paper(
        pending,
        {"lab-a": (Label.ANSWERS, "yes", "", 70), "lab-b": (Label.BACKGROUND, "meh", "", 15)},
        tick,
    )

    a = fake_db.training_log[(pending.paper.id, "lab-a")]
    b = fake_db.training_log[(pending.paper.id, "lab-b")]
    assert a["label"] == "ANSWERS" and a["discarded"] is False
    # BACKGROUND fell in the default discard rule — logged as a discard.
    assert b["label"] == "BACKGROUND" and b["discarded"] is True
    # Per-tenant Stage-1 similarity, not the paper-level max.
    assert b["top_similarity"] == pytest.approx(0.6)
    # Corpus fingerprint recorded and its snapshot stored.
    assert a["corpus_hash"] and a["corpus_hash"] in fake_db.corpora_snapshots


async def test_finalize_same_paper_two_tenants_without_pdf_storage(
    fake_redis, fake_db, patch_stages, monkeypatch
):
    """Metadata and counters remain tenant-scoped without shared PDF storage."""
    tick = await screener.load_tick_context()
    pending = PendingClassification(
        paper=_paper(),
        interested=[("lab-a", 0.8), ("lab-b", 0.7)],
        top_similarity=0.8,
    )
    pairs = await screener.finalize_paper(
        pending,
        {"lab-a": (Label.ANSWERS, "a", "", 70), "lab-b": (Label.CONTRADICTS, "b", "", 70)},
        tick,
    )
    assert {p.result.status for p in pairs} == {ScreenStatus.FLAGGED}

    a = await store.list_flagged("lab-a")
    b = await store.list_flagged("lab-b")
    assert [p.label for p in a] == [Label.ANSWERS]
    assert [p.label for p in b] == [Label.CONTRADICTS]
    assert a[0].pdf_local_path is b[0].pdf_local_path is None
    # Each tenant's row carries ITS OWN Stage-1 similarity, not the paper-level max.
    assert a[0].top_similarity == pytest.approx(0.8)
    assert b[0].top_similarity == pytest.approx(0.7)

    assert await fake_db.get_tenant_metrics("lab-a") == {"screened": 1, "flagged": 1}
    assert await fake_db.get_tenant_metrics("lab-b") == {"screened": 1, "flagged": 1}


async def test_finalize_per_tenant_discard_labels(fake_redis, fake_db, patch_stages):
    """The same label can flag for one tenant and discard for another, per each
    tenant's own discard_labels."""
    from app.models import Tenant, TenantSettings

    # lab-b discards EXTENDS; lab-a keeps the default (BACKGROUND only).
    # (Settings only load for tenants that exist, so create the rows.)
    await fake_db.create_tenant(Tenant(id="lab-a", name="Lab A"))
    await fake_db.create_tenant(Tenant(id="lab-b", name="Lab B"))
    await fake_db.put_tenant_settings(
        "lab-b", TenantSettings(discard_labels=[Label.EXTENDS, Label.BACKGROUND])
    )
    tick = await screener.load_tick_context()
    pending = PendingClassification(
        paper=_paper(),
        interested=[("lab-a", 0.8), ("lab-b", 0.7)],
        top_similarity=0.8,
    )
    pairs = await screener.finalize_paper(
        pending,
        {"lab-a": (Label.EXTENDS, "e", "", 70), "lab-b": (Label.EXTENDS, "e", "", 70)},
        tick,
    )
    by_tenant = {p.tenant_id: p.result.status for p in pairs}
    assert by_tenant == {
        "lab-a": ScreenStatus.FLAGGED,
        "lab-b": ScreenStatus.DISCARDED_LLM,
    }
    assert await store.count_flagged("lab-a") == 1
    assert await store.count_flagged("lab-b") == 0


def test_paper_identity_uses_doi_then_normalized_title():
    def discover(title, doi=None):
        return Paper(title=title, doi=doi, source=Source.ARXIV).id

    assert discover("First", " 10/X ") == discover("Retitled", "10/x")
    assert discover(" First ") == discover("FIRST")
    assert len({discover("First"), discover("Second"), discover("First", "10/x"),
                discover("First", "10/y")}) == 4


async def test_recalled_legacy_identity_is_tenant_scoped(fake_redis, fake_db, patch_stages):
    paper = _paper()
    legacy_id = "75296979f72f4361bfedff91e9bb97c5"
    fake_db.training_log[(legacy_id, "lab-a")] = {
        "dedup_key": paper.dedup_key(), "feedback": "dismissed", "relevance": "irrelevant",
    }
    pending = PendingClassification(paper=paper, interested=[("lab-a", .8), ("lab-b", .8)],
                                    top_similarity=.8)
    await screener.finalize_paper(
        pending, {tenant: (Label.ANSWERS, "updated", "", 70) for tenant in ("lab-a", "lab-b")},
        await screener.load_tick_context(),
    )
    assert set(fake_db.training_log) == {(legacy_id, "lab-a"), (paper.id, "lab-b")}
    row = fake_db.training_log[legacy_id, "lab-a"]
    assert (row["reason"], row["relevance"], row["feedback"]) == ("updated", "irrelevant", "dismissed")
    assert await store.list_flagged("lab-a") == []
    assert [p.id for p in await store.list_flagged("lab-b")] == [paper.id]
