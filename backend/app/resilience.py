"""
Shared resilience primitives: async retry with exponential backoff, and
transient-error classification for the external clients (OpenAI, Anthropic,
httpx, Redis).

The goal is "self-healing connections, minimal knock-on effects":
  - Transient faults (timeouts, dropped connections, rate limits, 5xx) are
    retried with jittered backoff so a blip doesn't fail the whole operation.
  - Terminal faults (bad request, auth, parse) fail fast — retrying won't help.
  - Callers decide what a failure *means* (skip one paper, degrade a route),
    so a failure never cascades past its blast radius.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, TypeVar

logger = logging.getLogger("baskr.resilience")

T = TypeVar("T")

# Deterministic per-attempt jitter fractions (no RNG — keeps behavior reproducible
# and avoids Math.random-style nondeterminism). Multiplied into the backoff delay.
_JITTER = (1.0, 0.85, 1.15, 0.9, 1.1, 0.95)


def _is_transient(exc: BaseException) -> bool:
    """Heuristic: is this exception worth retrying?

    We classify by exception *type name* and HTTP status where available, so we
    don't have to hard-import every SDK's exception hierarchy (and so it keeps
    working if those hierarchies shift between versions).
    """
    name = type(exc).__name__

    # httpx / network layer.
    transient_names = {
        "ConnectError",
        "ConnectTimeout",
        "ReadTimeout",
        "WriteTimeout",
        "PoolTimeout",
        "TimeoutException",
        "ReadError",
        "WriteError",
        "RemoteProtocolError",
        "ConnectionError",  # redis / generic
        "TimeoutError",  # asyncio / redis
        # OpenAI / Anthropic SDKs.
        "APIConnectionError",
        "APITimeoutError",
        "RateLimitError",
        "InternalServerError",
        "ServiceUnavailableError",
        "OverloadedError",
    }
    if name in transient_names:
        return True

    # Builtin asyncio timeout.
    if isinstance(exc, (asyncio.TimeoutError, ConnectionError)):
        return True

    # HTTP status: retry 408/429 and 5xx, treat 4xx (else) as terminal.
    status = _status_code(exc)
    if status is not None:
        return status in (408, 425, 429) or 500 <= status < 600

    return False


def _status_code(exc: BaseException) -> int | None:
    """Best-effort extraction of an HTTP status code from common SDK errors."""
    for attr in ("status_code", "status"):
        val = getattr(exc, attr, None)
        if isinstance(val, int):
            return val
    resp = getattr(exc, "response", None)
    code = getattr(resp, "status_code", None)
    return code if isinstance(code, int) else None


async def with_retry(
    fn: Callable[[], Awaitable[T]],
    *,
    retries: int = 3,
    base_delay: float = 0.5,
    max_delay: float = 8.0,
    label: str = "operation",
    is_transient: Callable[[BaseException], bool] = _is_transient,
) -> T:
    """Run ``fn`` with exponential backoff on transient failures.

    Retries up to ``retries`` times (so ``retries + 1`` total attempts). Terminal
    errors (per ``is_transient``) raise immediately. The final transient error is
    re-raised after the budget is exhausted — the caller decides the fallback.
    """
    attempt = 0
    while True:
        try:
            return await fn()
        except BaseException as exc:  # noqa: BLE001 — re-raised below
            if not is_transient(exc):
                raise
            attempt += 1
            if attempt > retries:
                logger.warning(
                    "%s: giving up after %d transient failures (%s)",
                    label,
                    attempt,
                    type(exc).__name__,
                )
                raise
            jitter = _JITTER[attempt % len(_JITTER)]
            delay = min(max_delay, base_delay * (2 ** (attempt - 1))) * jitter
            logger.info(
                "%s: transient failure (%s), retry %d/%d in %.2fs",
                label,
                type(exc).__name__,
                attempt,
                retries,
                delay,
            )
            await asyncio.sleep(delay)
