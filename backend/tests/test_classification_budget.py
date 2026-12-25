from unittest.mock import AsyncMock

import pytest

from app import llm
from app.models import Label
from tests.test_llm import _Msg, _Block, _ctx, _paper, _use


@pytest.fixture(autouse=True)
def cleanup(monkeypatch):
    monkeypatch.setattr("app.resilience.asyncio.sleep", AsyncMock())
    yield
    llm.set_client(None)


async def test_mixed_failures_share_three_attempt_budget():
    client = _use()
    client.messages.create = AsyncMock(side_effect=[
        ConnectionError("temporary"), _Msg([_Block("not json")]),
        ConnectionError("still unavailable"),
    ])
    with pytest.raises(ConnectionError):
        await llm.classify(_paper(), _ctx())
    assert client.messages.create.await_count == 3


async def test_mixed_failures_can_recover_on_final_attempt():
    client = _use()
    client.messages.create = AsyncMock(side_effect=[
        _Msg([_Block("[]")]), ConnectionError("temporary"),
        _Msg([_Block('{"label":"ANSWERS","reason":"r"}')]),
    ])
    result = await llm.classify(_paper(), _ctx())
    assert result[0] == Label.ANSWERS
    assert client.messages.create.await_count == 3


async def test_terminal_error_does_not_retry():
    client = _use()
    client.messages.create = AsyncMock(side_effect=PermissionError("denied"))
    with pytest.raises(PermissionError):
        await llm.classify(_paper(), _ctx())
    assert client.messages.create.await_count == 1


def test_sdk_does_not_add_hidden_retries(monkeypatch):
    factory = __import__("unittest.mock", fromlist=["Mock"]).Mock()
    monkeypatch.setattr(llm, "AsyncAnthropic", factory)
    llm.set_client(None)
    llm.get_client()
    assert factory.call_args.kwargs["max_retries"] == 0
