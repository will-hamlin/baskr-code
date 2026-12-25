"""The demo scripts share their stores with real workspaces, so undoing a demo
must remove the demo's own entries and nothing else."""

import json
from unittest.mock import AsyncMock

import pytest

from app import vector_store
from app.models import DEFAULT_TENANT_ID, ContextItem, ContextType, FlaggedPaper, Label, Source
from app.storage import store
from app.pipeline.screener import ScreenResult, ScreenStatus
from scripts import demo_backfill, demo_inject_papers, demo_reset


@pytest.fixture
def index(monkeypatch):
    remove, build = AsyncMock(return_value=1), AsyncMock()
    monkeypatch.setattr(vector_store, "remove_papers", remove)
    monkeypatch.setattr(vector_store, "build_context_index", build)
    return remove, build


async def test_demo_reset_removes_its_index_entries(fake_redis, index, monkeypatch, tmp_path):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"paper_ids": ["demo-1"]}))
    monkeypatch.setattr(demo_reset, "STATE_PATH", state)
    assert await demo_reset.main() == 0
    index[0].assert_awaited_once_with([("demo-1", DEFAULT_TENANT_ID)])
    assert not state.exists()


async def test_backfill_reset_keeps_other_workspaces_searchable(fake_redis, index, monkeypatch, tmp_path):
    demo = ContextItem(text="demo", type=ContextType.QUESTION)
    other = ContextItem(text="real", type=ContextType.QUESTION, tenant_id="other-lab")
    await store.add_context(demo)
    await store.add_context(other)
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"demo_paper_ids": ["demo-1"], "context_ids": [demo.id]}))
    monkeypatch.setattr(demo_backfill, "STATE_PATH", state)
    assert await demo_backfill.reset() == 0
    index[0].assert_awaited_once_with([("demo-1", DEFAULT_TENANT_ID)])
    assert [item.id for item in index[1].await_args.args[0]] == [other.id]


async def test_replay_and_reset_leave_a_paper_the_workspace_already_had(fake_redis, index, monkeypatch, tmp_path):
    paper = {"title": "Base editing", "doi": "10.1/real"}
    real = FlaggedPaper(**paper, source=Source.OPENALEX, label=Label.ANSWERS, reason="real")
    await store.save_flagged(real)
    await store.mark_seen(real.dedup_key())
    await store.mark_backfill_seen("10.1/new", DEFAULT_TENANT_ID)
    dataset, state = tmp_path / "dataset.json", tmp_path / "state.json"
    dataset.write_text(json.dumps({"papers": [
        {**paper, "label": "CONTRADICTS", "reason": "demo"},
        {"title": "New", "doi": "10.1/new", "label": "EXTENDS", "reason": "demo"}]}))
    monkeypatch.setattr(demo_backfill, "DATASET_PATH", dataset)
    monkeypatch.setattr(demo_backfill, "STATE_PATH", state)

    assert await demo_backfill.replay() == 0
    assert (await store.get_flagged(DEFAULT_TENANT_ID, real.id)).reason == "real"
    assert await demo_backfill.reset() == 0
    removed = [paper_id for paper_id, _ in index[0].await_args.args[0]]
    assert len(removed) == 2 and real.id not in removed
    assert await store.is_seen(real.dedup_key())
    assert not await store.is_seen("10.1/new")
    # The workspace's own backfill had claimed this one.
    assert not await store.mark_backfill_seen("10.1/new", DEFAULT_TENANT_ID)
    assert [p.id for p in await store.list_flagged(DEFAULT_TENANT_ID)] == [real.id]


async def test_reset_keeps_papers_from_a_live_or_older_run(fake_redis, index, monkeypatch, tmp_path):
    real = FlaggedPaper(title="Real", doi="10.1/real", source=Source.OPENALEX, label=Label.ANSWERS, reason="real")
    await store.save_flagged(real)
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"flagged_ids": [real.id], "dedup_keys": [real.dedup_key()]}))
    monkeypatch.setattr(demo_backfill, "STATE_PATH", state)
    assert await demo_backfill.reset() == 0
    index[0].assert_not_awaited()
    assert await store.get_flagged(DEFAULT_TENANT_ID, real.id)


async def test_injected_papers_are_removed_under_the_id_screening_gave_them(fake_redis, index, monkeypatch, tmp_path):
    async def screen(paper):
        flagged = FlaggedPaper(**{**paper.model_dump(), "id": f"old-{paper.id}"}, label=Label.ANSWERS, reason="demo")
        await store.save_flagged(flagged)
        return ScreenResult(ScreenStatus.FLAGGED, flagged)

    state = tmp_path / "state.json"
    monkeypatch.setattr(demo_inject_papers.screener, "screen", screen)
    monkeypatch.setattr(demo_inject_papers, "STATE_PATH", state)
    monkeypatch.setattr(demo_reset, "STATE_PATH", state)
    assert await demo_inject_papers.main() == 0
    assert await store.list_flagged(DEFAULT_TENANT_ID)
    assert await demo_reset.main() == 0
    assert await store.list_flagged(DEFAULT_TENANT_ID) == []
    assert all(paper_id.startswith("old-") for paper_id, _ in index[0].await_args.args[0])
