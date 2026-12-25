import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from app import main, monitoring
from app.storage import store
from scripts.monitor_once import probe


async def test_dependency_timeout_does_not_hang(monkeypatch):
    async def slow():
        await asyncio.sleep(5)
    monkeypatch.setattr(store, 'ping_durable', slow)
    monkeypatch.setattr(store, 'ping_working', AsyncMock(return_value=True))
    result = await asyncio.wait_for(monitoring.readiness(timeout=.01), timeout=.5)
    assert result == {'ready': False, 'postgres': False, 'redis': True}


async def test_api_readiness_and_request_id(monkeypatch):
    monkeypatch.setattr(store, 'ping_durable', AsyncMock(return_value=True))
    monkeypatch.setattr(store, 'ping_working', AsyncMock(return_value=False))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://localhost') as c:
        response = await c.get('/api/health/ready')
        assert response.status_code == 503 and len(response.headers['x-request-id']) == 32
        result = (await c.get('/api/monitoring')).json()
        assert result['requests_by_status']['503'] >= 1
        assert result['uptime_seconds'] >= 0


async def test_probe_does_not_forward_token_to_http_remote():
    with pytest.raises(ValueError):
        await probe('http://external.example', 'token')


@pytest.mark.integration
async def test_readiness_with_real_stores(durable_db, redis_stack):
    assert (await monitoring.readiness())['ready'] is True
