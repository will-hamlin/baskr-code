from unittest.mock import AsyncMock

import pytest

from app.dev import checks


@pytest.mark.parametrize("limit,used,policy,status,detail", [
    (100, 20, "volatile-lru", "ok", "bounded"),
    (0, 20, "volatile-lru", "degraded", "no maxmemory"),
    (100, 80, "volatile-lru", "degraded", "80%"),
    (100, 20, "allkeys-lru", "degraded", "cache-only"),
    (100, 20, "noeviction", "degraded", "cache-only"),
])
async def test_memory_health(monkeypatch, limit, used, policy, status, detail):
    redis = AsyncMock()
    redis.execute_command.return_value = [[b"name", b"search"]]
    redis.info.return_value = dict(maxmemory=limit, used_memory=used, maxmemory_policy=policy)
    monkeypatch.setattr(checks, "get_redis", lambda: redis)
    result = await checks.check_redis()
    assert result["status"] == status
    assert detail in result["detail"]
    assert result["memory"]["limit_bytes"] == limit


async def test_managed_redis_without_info_is_visible(monkeypatch):
    redis = AsyncMock()
    redis.execute_command.return_value = [[b"name", b"search"]]
    redis.info.side_effect = PermissionError("restricted")
    monkeypatch.setattr(checks, "get_redis", lambda: redis)
    assert (await checks.check_redis())["status"] == "degraded"
