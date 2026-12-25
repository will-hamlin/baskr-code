import pytest
from fastapi import HTTPException

from app import config, quotas
from app.storage import store


@pytest.mark.parametrize("metric", ["classifications", "backfill_runs", "pdf_pages", "searches", "question_refreshes"])
async def test_daily_reservations(fake_db, monkeypatch, metric):
    monkeypatch.setattr(config.get_config(), "auth_disabled", False)
    await store.set_quota_override("a", metric, 2)
    await quotas.reserve("a", metric)
    await quotas.reserve("a", metric)
    with pytest.raises(HTTPException) as exc:
        await quotas.reserve("a", metric)
    assert exc.value.status_code == 429
    await quotas.reserve("b", metric)
    assert (await store.workspace_quota("b"))[metric]["used"] == 1
    monkeypatch.setattr(config.get_config(), "auth_disabled", True)
    await quotas.reserve("a", metric)
    assert (await store.workspace_quota("a"))[metric]["used"] == 2


@pytest.mark.integration
async def test_calendar_windows(durable_db, monkeypatch):
    monkeypatch.setattr(config.get_config(), "auth_disabled", False)
    await store.set_quota_override("lab-a", "monthly_classifications", 1)
    await quotas.reserve("lab-a", "classifications")
    with pytest.raises(HTTPException, match="monthly_classifications"):
        await quotas.reserve("lab-a", "classifications")
    await durable_db.execute("UPDATE workspace_usage SET day=(date_trunc('month',day)-interval '1 day')::date")
    await quotas.reserve("lab-a", "classifications")
    assert (await store.workspace_quota("lab-a"))["classifications"]["used"] == 1


@pytest.mark.parametrize(("metric", "limit"), [("context_items", 2), ("context_chars", 4)])
async def test_context_capacity_released_on_delete(fake_db, monkeypatch, metric, limit):
    from app.models import ContextItem
    monkeypatch.setattr(config.get_config(), "auth_disabled", False)
    await store.set_quota_override("a", metric, limit)
    first = ContextItem(text="ab", tenant_id="a")
    await store.add_context(first)
    await store.add_context(ContextItem(text="cd", tenant_id="a"))
    with pytest.raises(HTTPException):
        await store.add_context(ContextItem(text="e", tenant_id="a"))
    await store.add_context(ContextItem(text="other", tenant_id="b"))
    await store.delete_context("a", first.id)
    await store.add_context(ContextItem(text="ef", tenant_id="a"))
    monkeypatch.setattr(config.get_config(), "auth_disabled", True)
    await store.add_context(ContextItem(text="local", tenant_id="a"))


@pytest.mark.parametrize("metric", ["backfill_runs", "pdf_pages", "searches", "question_refreshes", "classifications"])
async def test_daily_reset_keeps_month_total(fake_db, metric):
    from datetime import datetime, timedelta, timezone
    today = datetime.now(timezone.utc).date()
    yesterday = today - timedelta(days=1)
    fake_db.usage["a", yesterday, metric] = 10
    state = await store.workspace_quota("a")
    assert state[metric]["used"] == 0
    if metric == "classifications":
        assert state["monthly_classifications"]["used"] == (10 if yesterday.month == today.month else 0)


async def test_monthly_limit_spans_days_and_resets(fake_db, monkeypatch):
    from datetime import datetime, timedelta, timezone
    today = datetime.now(timezone.utc).date()
    monkeypatch.setattr(config.get_config(), "auth_disabled", False)
    await store.set_quota_override("a", "monthly_classifications", 1)
    fake_db.usage["a", today.replace(day=1) - timedelta(days=1), "classifications"] = 20
    await quotas.reserve("a", "classifications")
    with pytest.raises(HTTPException):
        await quotas.reserve("a", "classifications")
    await quotas.reserve("b", "classifications")
    monkeypatch.setattr(config.get_config(), "auth_disabled", True)
    await quotas.reserve("a", "classifications")


@pytest.mark.integration
async def test_concurrent_context_writes_respect_capacity(durable_db, monkeypatch):
    import asyncio
    from app.models import ContextItem
    monkeypatch.setattr(config.get_config(), "auth_disabled", False)
    await store.set_quota_override("lab-a", "context_items", 1)
    results = await asyncio.gather(*(
        store.add_context(ContextItem(tenant_id="lab-a", text="new context"))
        for _ in range(4)
    ), return_exceptions=True)
    assert results.count(None) == 1
    assert sum(isinstance(r, HTTPException) and r.status_code == 429 for r in results) == 3
    assert len(await store.list_context("lab-a")) == 1
