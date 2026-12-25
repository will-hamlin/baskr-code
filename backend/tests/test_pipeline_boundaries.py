"""Pipeline regressions using only in-memory stores and stubbed providers."""
from unittest.mock import AsyncMock

import pytest

from app import embeddings, llm, vector_store
from app.models import ContextItem, Label, Paper, Settings, Source, TenantSettings
from app.pipeline import abstract_resolver, screener
from app.storage import store
from app.storage import redis_client as rc
from app.vector_store import ContextMatch


def match(tenant, text, score):
    return ContextMatch(item=ContextItem(tenant_id=tenant, text=text), similarity=score)


@pytest.fixture
def stages(monkeypatch):
    search = AsyncMock(return_value=[])
    classify = AsyncMock(return_value=(Label.ANSWERS, "Reason", "keyword", 80))
    resolve = AsyncMock(return_value=("Recovered abstract", False))
    monkeypatch.setattr(vector_store, "search_context", search)
    monkeypatch.setattr(vector_store, "upsert_paper", AsyncMock())
    monkeypatch.setattr(embeddings, "embed", AsyncMock(return_value=[.1] * 1536))
    monkeypatch.setattr(embeddings, "cache_embedding", AsyncMock())
    monkeypatch.setattr(llm, "classify", classify)
    monkeypatch.setattr(abstract_resolver, "resolve_abstract", resolve)
    return search, classify, resolve


def paper(abstract="Study abstract"):
    return Paper(title="Study", source=Source.ARXIV, abstract=abstract)


@pytest.mark.parametrize("abstract", [None, "Study abstract"])
async def test_single_tenant_rejects_foreign_only_matches(fake_redis, stages, abstract):
    search, classify, resolve = stages
    search.return_value = [match("other", "Private context", .99)]
    result = await screener.screen(paper(abstract), "target")
    assert result.status is screener.ScreenStatus.DISCARDED_PREFILTER
    classify.assert_not_awaited()
    resolve.assert_not_awaited()
    assert await store.list_flagged("target") == []
    assert await store.list_flagged("other") == []


async def test_three_prompt_matches_selected_after_tenant_filter(fake_redis, stages):
    search, classify, _ = stages
    search.return_value = [match("other", str(i), .99) for i in range(4)] + [
        match("target", f"Own {i}", .9 - i * .1) for i in range(5)
    ]
    result = await screener.screen(paper(), "target")
    assert result.status is screener.ScreenStatus.FLAGGED
    assert [c.text for c in classify.await_args.args[2]] == ["Own 0", "Own 1", "Own 2"]
    assert result.top_similarity == pytest.approx(.9)


@pytest.mark.parametrize("label", [Label.ANSWERS, Label.BACKGROUND])
async def test_pair_result_uses_own_score_for_flag_and_discard(fake_redis, stages, label):
    pending = screener.PendingClassification(
        paper=paper(), interested=[("a", .95), ("b", .6)], top_similarity=.95,
    )
    results = await screener.finalize_paper(
        pending, {"b": (label, "Reason", "keyword", 80)}, screener.TickContext(Settings()),
    )
    assert results[0].result.top_similarity == pytest.approx(.6)


async def test_unknown_resolution_has_no_storage_or_counter_side_effects(fake_redis, fake_db, stages):
    pending = screener.PendingClassification(paper=paper(), interested=[("a", .8)], top_similarity=.8)
    results = await screener.finalize_paper(
        pending, {"unexpected": (Label.ANSWERS, "Reason", "keyword", 80)},
        screener.TickContext(Settings()),
    )
    assert results[0].result.status is screener.ScreenStatus.ERROR
    assert await store.list_flagged("unexpected") == []
    assert await store.get_tenant_metrics("unexpected") == {}
    assert fake_db.training_log == {}


@pytest.mark.parametrize("language,offset", [(None, 0.0), ("fr", 0.1)])
async def test_evidence_snapshots_are_scoped_capped_and_include_threshold_boundary(fake_redis, stages, language, offset):
    search, _, _ = stages
    search.return_value = [
        match("a", "A best", .95), match("b", "B best", .9),
        match("a", "A second", .8), match("a", "A boundary", .7),
        match("b", "B below", .69), match("a", "A fourth", .7),
    ]
    tick = screener.TickContext(Settings(language_threshold_offsets={"fr": offset}), tenant_settings={
        "a": TenantSettings(vector_threshold=.7 + offset), "b": TenantSettings(vector_threshold=.9 + offset),
    })
    candidate = paper()
    candidate.language = language
    pending = await screener.screen_prefilter(candidate, tick)
    # A later in-memory context change must not rewrite screening-time evidence.
    search.return_value[0].item.text = "Edited later"
    results = await screener.finalize_paper(pending, {
        "a": (Label.ANSWERS, "A", "a", 80), "b": (Label.EXTENDS, "B", "b", 70),
    }, tick)
    by_tenant = {r.tenant_id: r.result.paper for r in results}
    assert [m.text for m in by_tenant["a"].matched_context] == ["A best", "A second", "A boundary"]
    assert [m.text for m in by_tenant["b"].matched_context] == ["B best"]


async def test_one_failed_persistence_does_not_drop_other_tenant(fake_redis, fake_db, stages, monkeypatch):
    original = store.save_flagged

    async def save(flagged):
        if flagged.tenant_id == "a":
            raise RuntimeError("Simulated database write failure")
        await original(flagged)

    monkeypatch.setattr(store, "save_flagged", save)
    pending = screener.PendingClassification(paper=paper(), interested=[("a", .8), ("b", .7)])
    results = await screener.finalize_paper(pending, {
        "a": (Label.ANSWERS, "A", "a", 80), "b": (Label.ANSWERS, "B", "b", 70),
    }, screener.TickContext(Settings()))
    assert {r.tenant_id: r.result.status for r in results} == {
        "a": screener.ScreenStatus.ERROR, "b": screener.ScreenStatus.FLAGGED,
    }
    assert await store.list_flagged("a") == []
    assert len(await store.list_flagged("b")) == 1
    assert (await store.get_tenant_metrics("a"))["errors"] == 1


@pytest.mark.parametrize("operation", ["incr_label", "incr_source", "upsert_paper"])
async def test_auxiliary_failure_does_not_retry_already_persisted_paper(fake_redis, stages, monkeypatch, operation):
    target = vector_store if operation == "upsert_paper" else rc
    monkeypatch.setattr(target, operation, AsyncMock(side_effect=RuntimeError("Working store unavailable")))
    pending = screener.PendingClassification(paper=paper(), interested=[("a", .8)])
    results = await screener.finalize_paper(
        pending, {"a": (Label.ANSWERS, "Reason", "keyword", 80)}, screener.TickContext(Settings()),
    )
    assert results[0].result.status is screener.ScreenStatus.FLAGGED
    assert len(await store.list_flagged("a")) == 1
    assert await store.get_tenant_metrics("a") == {"screened": 1, "flagged": 1}


async def test_discard_counter_failure_keeps_terminal_decision(fake_redis, stages, monkeypatch):
    monkeypatch.setattr(rc, "incr_metric", AsyncMock(side_effect=RuntimeError("Working store unavailable")))
    pending = screener.PendingClassification(paper=paper(), interested=[("a", .8)])
    results = await screener.finalize_paper(
        pending, {"a": (Label.BACKGROUND, "Reason", "keyword", 10)}, screener.TickContext(Settings()),
    )
    assert results[0].result.status is screener.ScreenStatus.DISCARDED_LLM
    assert await store.list_flagged("a") == []
