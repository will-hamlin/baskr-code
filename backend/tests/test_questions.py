"""Auto-question surface (pipeline/questions.py)."""
import pytest

from app import llm, vector_store
from app.models import ContextItem, ContextType
from app.pipeline import questions
from app.storage import store

T = "lab-x"


@pytest.fixture(autouse=True)
def _stub_index(monkeypatch):
    async def noop_build(items):
        _stub_index.built = items
    _stub_index.built = None
    monkeypatch.setattr(vector_store, "build_context_index", noop_build)


async def test_refresh_replaces_prior_auto_questions(fake_db, monkeypatch):
    # A real user item plus a stale auto-question from a previous run.
    await store.add_context(ContextItem(tenant_id=T, text="we study X", type=ContextType.NOTE))
    await store.add_context(ContextItem(
        tenant_id=T, text="stale question?", type=ContextType.QUESTION, auto_generated=True))

    async def fake_gen(corpus, n=4):
        # refresh passes the full corpus; generate_questions does the seed
        # filtering (covered in test_llm). Here we just return fresh questions.
        return ["fresh Q1?", "fresh Q2?"]

    monkeypatch.setattr(llm, "generate_questions", fake_gen)

    new_items = await questions.refresh_questions(T)

    assert [i.text for i in new_items] == ["fresh Q1?", "fresh Q2?"]
    assert all(i.auto_generated and i.type is ContextType.QUESTION for i in new_items)

    ctx = await store.list_context(T)
    texts = {c.text for c in ctx}
    # Stale auto-question gone; user item kept; fresh questions present.
    assert "stale question?" not in texts
    assert "we study X" in texts
    assert {"fresh Q1?", "fresh Q2?"} <= texts
    # Exactly one real item + two auto-questions.
    assert sum(1 for c in ctx if c.auto_generated) == 2


async def test_refresh_noop_when_no_questions(fake_db, monkeypatch):
    await store.add_context(ContextItem(tenant_id=T, text="c", type=ContextType.NOTE))

    async def fake_gen(corpus, n=4):
        return []

    monkeypatch.setattr(llm, "generate_questions", fake_gen)
    out = await questions.refresh_questions(T)
    assert out == []
    # Nothing added beyond the original user item.
    assert len(await store.list_context(T)) == 1


async def test_run_safe_swallows_errors(fake_db, monkeypatch):
    async def boom(tenant_id):
        raise RuntimeError("boom")

    monkeypatch.setattr(questions, "refresh_questions", boom)
    # Must not raise.
    await questions.run_safe(T)
