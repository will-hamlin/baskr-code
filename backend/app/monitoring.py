"""Bounded process telemetry and dependency readiness; no payload logging."""
import asyncio
from collections import Counter
import logging
import time
import uuid

from .storage import store

logger = logging.getLogger('baskr.requests')
_started = time.monotonic()
_counts = Counter()
_duration_seconds = 0.0


class _RedactLinkQuery(logging.Filter):
    def filter(self, record):
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            path, _, query = args[2].partition("?")
            if query and path.rstrip("/").endswith(("/digests/confirm", "/digests/unsubscribe")):
                record.args = (*args[:2], path, *args[3:])
        return True


logging.getLogger("uvicorn.access").addFilter(_RedactLinkQuery())


async def observe(request, call_next):
    global _duration_seconds
    started = time.monotonic()
    request_id = uuid.uuid4().hex
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers['X-Request-ID'] = request_id
        return response
    finally:
        duration = time.monotonic() - started
        _counts[str(status)] += 1
        _duration_seconds += duration
        if status >= 500:
            route = request.scope.get('route')
            logger.error('request_failed request_id=%s route=%s status=%d duration_ms=%.1f',
                         request_id, getattr(route, 'path', 'unmatched'), status, duration * 1000)


def snapshot() -> dict:
    return {'uptime_seconds': round(time.monotonic() - _started, 3),
            'requests_by_status': dict(_counts),
            'request_duration_seconds_total': round(_duration_seconds, 6),
            'scope': 'this process since startup'}


async def readiness(timeout: float = 3.0) -> dict:
    async def check(fn):
        try:
            return bool(await asyncio.wait_for(fn(), timeout=timeout))
        except Exception:
            return False
    durable, working = await asyncio.gather(check(store.ping_durable), check(store.ping_working))
    return {'ready': durable and working, 'postgres': durable, 'redis': working}
