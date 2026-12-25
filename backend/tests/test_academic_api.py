"""Live academic UI contracts: durable actions and tenant boundaries."""
import httpx
import pytest_asyncio

from app import main
from app.auth import resolve_tenant
from app.models import Tenant, ContextItem, ContextType, FlaggedPaper, Label, Source
from app.storage import store


@pytest_asyncio.fixture
async def client(fake_redis, monkeypatch):
    async def noop(*args):
        pass
    monkeypatch.setattr(main, "rebuild_context_index", noop)
    monkeypatch.setattr(main, "_maybe_refresh_questions", lambda *args: None)
    await store.create_tenant(Tenant(id="lab-a", name="lab-a"))
    main.app.dependency_overrides[resolve_tenant] = lambda: "lab-a"
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://localhost") as c:
            yield c
    finally:
        main.app.dependency_overrides.clear()


def paper(tenant="lab-a"):
    return FlaggedPaper(id="same-paper", title="Paper", source=Source.ARXIV,
                        tenant_id=tenant, label=Label.ANSWERS, reason="Reason")


async def test_save_remove_and_note_survive_separate_reads(client):
    await store.save_flagged(paper())
    assert (await client.post("/api/papers/same-paper/save")).status_code == 200
    assert len((await client.get("/api/papers/archive")).json()["items"]) == 1
    assert (await client.put("/api/papers/same-paper/note", json={"note": "Read figures"})).status_code == 200
    assert (await client.get("/api/papers/same-paper/note")).json() == {"note": "Read figures"}
    assert (await client.delete("/api/papers/same-paper/save")).status_code == 200
    assert (await client.delete("/api/papers/same-paper/save")).status_code == 200
    assert (await client.get("/api/papers/archive")).json() == {"items": []}
    assert (await client.get("/api/papers/same-paper/note")).json()["note"] == "Read figures"


async def test_other_tenant_paper_and_context_cannot_be_read_or_mutated(client):
    await store.save_flagged(paper("lab-b"))
    await store.save_to_archive("lab-b", "same-paper")
    await store.put_paper_note("lab-b", "same-paper", "Private")
    context = ContextItem(id="other-context", tenant_id="lab-b", text="Private question")
    await store.add_context(context)
    assert (await client.get("/api/papers/same-paper/note")).status_code == 404
    assert (await client.put("/api/papers/same-paper/note", json={"note": "Overwrite"})).status_code == 404
    await client.delete("/api/papers/same-paper/save")
    assert len(await store.list_archive("lab-b")) == 1
    assert await store.get_paper_note("lab-b", "same-paper") == "Private"
    assert (await client.put("/api/context/other-context", json={"text": "Overwrite", "type": "note"})).status_code == 404
    assert (await store.get_context("lab-b", "other-context")).text == "Private question"


async def test_context_edit_preserves_identity_and_rejects_generated_and_empty(client):
    context = ContextItem(id="context", tenant_id="lab-a", text="Old", type=ContextType.QUESTION)
    await store.add_context(context)
    response = await client.put("/api/context/context", json={"text": " Revised ", "type": "finding"})
    assert response.status_code == 200
    assert response.json()["id"] == context.id
    assert (await store.get_context("lab-a", "context")).text == "Revised"
    assert (await client.put("/api/context/context", json={"text": "  "})).status_code == 400
    context.auto_generated = True
    await store.add_context(context)
    assert (await client.put("/api/context/context", json={"text": "Manual"})).status_code == 404


async def test_preferences_change_only_current_tenant_and_control_feed(client):
    settings = (await client.get("/api/settings/tenant")).json()
    settings.update(vector_threshold=.7, label_filter=["CONTRADICTS"])
    assert (await client.put("/api/settings/tenant", json=settings)).status_code == 200
    assert (await client.get("/api/settings/tenant")).json()["vector_threshold"] == .7
    assert await store.get_tenant_settings("lab-b") is None
    assert (await store.get_settings()).vector_threshold != .7
    await store.save_flagged(paper())
    assert (await client.get("/api/papers/flagged")).json()["items"] == []
    settings["vector_threshold"] = 2
    assert (await client.put("/api/settings/tenant", json=settings)).status_code == 422


async def test_notes_validate_size_and_can_be_cleared(client):
    await store.save_flagged(paper())
    assert (await client.put("/api/papers/same-paper/note", json={"note": "x" * 10001})).status_code == 422
    assert (await client.put("/api/papers/same-paper/note", json={"note": ""})).status_code == 200


async def test_activity_uses_resolved_tenant_and_returns_counts(client, monkeypatch):
    from unittest.mock import AsyncMock
    read = AsyncMock(return_value={"screened_24h": 12, "saved_total": 81,
                                   "as_of": "2026-09-08T12:00:00Z"})
    monkeypatch.setattr(store, "get_tenant_activity", read)
    response = await client.get("/api/metrics/activity?tenant_id=lab-b")
    assert response.status_code == 200
    assert response.json()["screened_24h"] == 12
    assert response.json()["saved_total"] == 81
    read.assert_awaited_once_with("lab-a")
