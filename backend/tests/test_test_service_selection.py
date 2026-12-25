"""The destructive integration fixtures must not select application services."""
import inspect
from unittest.mock import AsyncMock, Mock

import pytest
from tests import conftest as fixtures


async def test_postgres_fixture_never_falls_back_to_application_url(monkeypatch):
    import asyncpg
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://application.invalid/real_data")
    connect = AsyncMock(side_effect=AssertionError("Must not connect"))
    monkeypatch.setattr(asyncpg, "create_pool", connect)
    fixture = inspect.unwrap(fixtures.durable_db)(monkeypatch)
    with pytest.raises(pytest.skip.Exception, match="TEST_DATABASE_URL not set"):
        await anext(fixture)
    connect.assert_not_called()


def test_redis_fixture_never_falls_back_to_application_url(monkeypatch):
    import redis
    monkeypatch.delenv("TEST_REDIS_URL", raising=False)
    monkeypatch.setenv("REDIS_URL", "redis://application.invalid:6379")
    connect = Mock(side_effect=AssertionError("Must not connect"))
    monkeypatch.setattr(redis, "from_url", connect)
    assert fixtures._redis_stack_url() is None
    connect.assert_not_called()
