"""
API rate limiting (deploy playbook Phase 1c).

Auth (`auth.py`) stops *unauthenticated* abuse; this stops an *authenticated*
trial user — accidentally or deliberately — from burning the shared OpenAI /
Anthropic budget on the endpoints that spend money (a full pipeline tick, PDF
context extraction, semantic search, backfill-triggering context writes).

slowapi is the FastAPI-native wrapper over the `limits` library. Counters are
in-process/in-memory, which is correct here: baskr runs as a single backend
instance (the APScheduler single-scheduler constraint), so there is no second
process whose counts we'd need to share via Redis.

Authenticated requests are keyed by tenant and public requests by client address.

Limits come from `Config` (`RATE_LIMIT_*`) and are passed to the per-route
decorators as callables so they're read at request time — flip or retune them
via env without touching code. Set `RATE_LIMIT_ENABLED=false` to bypass.
"""

from __future__ import annotations

from functools import partial
from limits import parse
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from .config import get_config


def _rate_limit_key(request: Request) -> str:
    tenant = getattr(request.state, "tenant_id", None)
    if tenant is not None:
        return "tenant:" + tenant
    return "ip:" + (get_remote_address(request) or "unknown")


_cfg = get_config()

# headers_enabled stays OFF: slowapi's decorator injects rate-limit headers by
# mutating the endpoint's return value, which only works when the endpoint hands
# back a starlette Response — ours return plain dicts/lists, so enabling it makes
# every *successful* call raise. Retry-After is instead attached to the 429 in
# rate_limit_handler below, which is the header a client actually needs.
limiter = Limiter(
    key_func=_rate_limit_key,
    default_limits=[_cfg.rate_limit_default],
    enabled=_cfg.rate_limit_enabled,
)


def failed_auth_budget(request: Request):
    if not limiter.enabled:
        return None
    limit = parse(get_config().rate_limit_failed_auth)
    key = ("failed-auth", _rate_limit_key(request))
    if not limiter.limiter.test(limit, *key):
        raise HTTPException(429, "Too many failed authentication attempts",
                            headers={"Retry-After": str(limit.get_expiry())})
    return partial(limiter.limiter.hit, limit, *key)


def rate_limit_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    """429 with a Retry-After derived from the tripped limit's window."""
    response = JSONResponse(
        status_code=429,
        content={"detail": "rate limit exceeded, retry shortly"},
    )
    try:
        item = request.state.view_rate_limit[0]
        response.headers["Retry-After"] = str(item.get_expiry())
    except Exception:  # noqa: BLE001 — never let header math turn a 429 into a 500
        response.headers["Retry-After"] = "60"
    return response


# Per-route limits as callables → evaluated per request, so env changes (and
# test overrides) take effect without re-importing the decorated routes.
def ingest_limit() -> str:
    return get_config().rate_limit_ingest


def expensive_limit() -> str:
    return get_config().rate_limit_expensive


def check_default_limit(request: Request):
    endpoint = request.scope["endpoint"]
    name = f"{endpoint.__module__}.{endpoint.__name__}"
    if name not in limiter._route_limits and name not in limiter._dynamic_route_limits:
        limiter._check_request_limit(request, endpoint, in_middleware=True)


def _requires_tenant(route):
    from .auth import resolve_tenant
    pending = list(route.dependant.dependencies)
    while pending:
        dep = pending.pop()
        if dep.call is resolve_tenant:
            return True
        pending.extend(dep.dependencies)
    return False


async def public_default_limit(request: Request):
    if limiter.enabled and not _requires_tenant(request.scope["route"]):
        check_default_limit(request)
