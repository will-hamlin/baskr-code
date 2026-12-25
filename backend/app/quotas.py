from calendar import monthrange
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from .config import get_config
from .storage import store

METRICS = ("context_items", "context_chars", "backfill_runs", "pdf_pages", "classifications",
           "monthly_classifications", "searches", "question_refreshes")


def defaults():
    return {key: getattr(get_config(), "quota_" + key) for key in METRICS}


def report(limits, used, day):
    midnight = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)
    result = {}
    for key in METRICS:
        days = monthrange(day.year, day.month)[1] - day.day + 1 if key == "monthly_classifications" else 1
        reset = None if key.startswith("context_") else (midnight + timedelta(days=days)).isoformat()
        result[key] = dict(used=used.get(key, 0), limit=limits.get(key), resets_at=reset)
    return result


async def reserve(tenant_id, metric, amount=1):
    if get_config().auth_disabled:
        return
    await store.workspace_quota(tenant_id, metric, amount)


async def reserve_backfill(tenant_id):
    if get_config().auth_disabled:
        return
    state = await store.workspace_quota(tenant_id)
    for key in ("classifications", "monthly_classifications"):
        entry = state[key]
        if entry["used"] >= entry["limit"]:
            raise HTTPException(429, f"{key} limit reached. Capacity returns {entry['resets_at']}.")
    await reserve(tenant_id, "backfill_runs")
