"""Tests for the retry/backoff helper and transient-error classification."""

import asyncio

import pytest

from app import resilience
from app.resilience import _is_transient, with_retry


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    """Make backoff instantaneous so retry tests don't actually wait."""

    async def _instant(_seconds):
        return None

    monkeypatch.setattr(resilience.asyncio, "sleep", _instant)


# --- classification -------------------------------------------------------


def _exc(name, **attrs):
    cls = type(name, (Exception,), {})
    e = cls("boom")
    for k, v in attrs.items():
        setattr(e, k, v)
    return e


def test_transient_by_name():
    assert _is_transient(_exc("RateLimitError"))
    assert _is_transient(_exc("APIConnectionError"))
    assert _is_transient(_exc("ReadTimeout"))


def test_transient_by_status_code():
    assert _is_transient(_exc("HTTPStatusError", status_code=503))
    assert _is_transient(_exc("HTTPStatusError", status_code=429))
    assert not _is_transient(_exc("HTTPStatusError", status_code=400))
    assert not _is_transient(_exc("HTTPStatusError", status_code=404))


def test_terminal_errors_not_transient():
    assert not _is_transient(ValueError("bad input"))
    assert not _is_transient(KeyError("missing"))


def test_builtin_connection_error_transient():
    assert _is_transient(ConnectionError())
    assert _is_transient(asyncio.TimeoutError())


# --- with_retry -----------------------------------------------------------


async def test_succeeds_first_try():
    calls = []

    async def fn():
        calls.append(1)
        return "ok"

    assert await with_retry(fn) == "ok"
    assert len(calls) == 1


async def test_retries_then_succeeds():
    calls = []

    async def fn():
        calls.append(1)
        if len(calls) < 3:
            raise _exc("APITimeoutError")
        return "recovered"

    assert await with_retry(fn, retries=5) == "recovered"
    assert len(calls) == 3


async def test_gives_up_after_budget():
    calls = []

    async def fn():
        calls.append(1)
        raise _exc("RateLimitError")

    with pytest.raises(Exception):
        await with_retry(fn, retries=2)
    assert len(calls) == 3  # initial + 2 retries


async def test_terminal_error_fails_fast():
    calls = []

    async def fn():
        calls.append(1)
        raise ValueError("nope")

    with pytest.raises(ValueError):
        await with_retry(fn, retries=5)
    assert len(calls) == 1  # no retries on a terminal error
