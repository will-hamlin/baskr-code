from unittest.mock import AsyncMock

import pytest

from app.models import Tenant, ContextItem, FlaggedPaper, Source, Label
from app.storage import db, store
from scripts.offboard_tenant import run


async def test_preview_does_not_mutate(monkeypatch):
    monkeypatch.setattr(store, "get_tenant", AsyncMock(return_value=Tenant(id="lab", name="Lab")))
    monkeypatch.setattr(store, "list_context", AsyncMock(return_value=[]))
    monkeypatch.setattr(store, "count_flagged", AsyncMock(return_value=2))
    monkeypatch.setattr(store, "count_training_log", AsyncMock(return_value=3))
    deactivate = AsyncMock(return_value=True)
    monkeypatch.setattr(store, "deactivate_tenant", deactivate)
    assert (await run("lab"))["applied"] is False
    deactivate.assert_not_awaited()
    assert (await run("lab", apply=True))["applied"] is True


@pytest.mark.integration
async def test_offboarding_revokes_auth_excludes_context_and_retains_data(durable_db):
    await db.create_tenant(Tenant(id="lab-a", name="Lab", token_ref="hash"))
    await db.add_context(ContextItem(tenant_id="lab-a", text="Research"))
    paper = FlaggedPaper(tenant_id="lab-a", title="T", source=Source.ARXIV, label=Label.ANSWERS, reason="r")
    await db.save_flagged(paper)
    assert await db.deactivate_tenant("lab-a")
    assert (await db.get_tenant("lab-a")).active is False
    assert await db.get_tenant_by_token("hash") is None
    assert all(c.tenant_id != "lab-a" for c in await db.list_all_context())
    assert len(await db.list_context("lab-a")) == 1
    assert await db.get_flagged("lab-a", paper.id) is not None
    await db.init_db()
    assert not (await db.get_tenant("lab-a")).active


@pytest.mark.integration
async def test_foreign_keys_reject_orphans_and_parent_deletion(durable_db):
    import asyncpg
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await db.add_context(ContextItem(tenant_id="never-created", text="orphan"))
    await db.add_context(ContextItem(tenant_id="lab-a", text="retained"))
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await durable_db.execute("DELETE FROM tenants WHERE id = 'lab-a'")
    with pytest.raises(ValueError):
        await db.deactivate_tenant("default")


@pytest.mark.integration
async def test_token_rotation_cannot_reactivate(durable_db):
    from scripts.issue_tenant_token import _issue
    from app.models import TenantKind
    await db.deactivate_tenant("lab-a")
    with pytest.raises(ValueError, match="inactive"):
        await _issue("lab-a", "Lab", TenantKind.LAB)
