"""
API authentication → tenant resolution (central processing model, Step 2).

baskr serves many tenants from one deployment; a request authenticates with a
bearer token that resolves to exactly one ``tenant_id``. This module owns that
resolution and exposes ``resolve_tenant`` — the single FastAPI dependency every
``/api/*`` data route uses to learn which tenant is asking.

Fail-closed: with auth enabled (the default), a request without a valid token is
rejected with 401. Set ``AUTH_DISABLED=true`` only for local dev — then every
request resolves to the default tenant, preserving single-tenant behavior.

Token storage: ``tenants.token_ref`` holds a SHA-256 hash of the tenant's bearer
token, never the raw token. Issue tokens with ``scripts/issue_tenant_token.py``.
"""

from __future__ import annotations
from contextlib import asynccontextmanager

import hashlib
import hmac
from typing import Annotated

from fastapi import Depends, Request, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import get_config
from .models import DEFAULT_TENANT_ID
from .storage import store

# auto_error=False so we emit our own 401 (with a WWW-Authenticate header) and so
# the AUTH_DISABLED dev path still runs when no Authorization header is present.
_bearer = HTTPBearer(auto_error=False)

_UNAUTHENTICATED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="missing or invalid bearer token",
    headers={"WWW-Authenticate": "Bearer"},
)


def hash_token(token: str) -> str:
    """Hash a raw bearer token for storage/lookup in ``tenants.token_ref``.

    Only the hash is ever persisted or compared against the database, so a leaked
    dump does not expose usable tokens.
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def resolve_tenant(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)] = None,
) -> str:
    """Resolve the request's bearer token to a ``tenant_id``.

    Resolution order:
      1. ``AUTH_DISABLED`` (dev)        → default tenant, no token required.
      2. token == ``API_AUTH_TOKEN``    → default tenant (single-tenant bridge).
      3. token matches a tenant row     → that tenant.
      4. otherwise                      → 401.
    """
    from .ratelimit import check_default_limit
    tenant = await _authenticate(request, credentials)
    request.state.tenant_id = tenant
    check_default_limit(request)
    return tenant


async def _authenticate(request, credentials):
    cfg = get_config()
    if cfg.auth_disabled:
        default = await store.get_tenant(DEFAULT_TENANT_ID)
        if default and not default.active:
            raise _UNAUTHENTICATED
        return DEFAULT_TENANT_ID

    token = credentials.credentials.strip() if credentials else ""
    if not token:
        raise _UNAUTHENTICATED

    # Constant-time compare for the static token so a match can't be timed out.
    if cfg.api_auth_token and hmac.compare_digest(token, cfg.api_auth_token):
        default = await store.get_tenant(DEFAULT_TENANT_ID)
        if default and not default.active:
            raise _UNAUTHENTICATED
        return DEFAULT_TENANT_ID

    from .ratelimit import failed_auth_budget
    budget = failed_auth_budget(request)
    tenant = await store.get_tenant_by_token(hash_token(token))
    if tenant is None or not tenant.active:
        if budget:
            budget()
        raise _UNAUTHENTICATED
    return tenant.id


# Convenience alias for route signatures: ``tenant_id: TenantId``.
TenantId = Annotated[str, Depends(resolve_tenant)]

async def is_operator(tenant_id: TenantId, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)] = None) -> bool:
    cfg = get_config()
    if cfg.auth_disabled or (credentials and cfg.api_auth_token and
                             hmac.compare_digest(credentials.credentials.strip(), cfg.api_auth_token)):
        return True
    tenant = await store.get_tenant(tenant_id)
    return bool(tenant and tenant.active and tenant.is_operator)


async def require_operator(operator: Annotated[bool, Depends(is_operator)]) -> None:
    if not operator:
        raise HTTPException(403, "Operator access required")

@asynccontextmanager
async def workspace_write(tenant_id):
    async with store.work_fence():
        if not await store.workspace_writable(tenant_id):
            raise _UNAUTHENTICATED
        yield


async def workspace_background(tenant_id, operation, *args, **kwargs):
    try:
        async with workspace_write(tenant_id):
            await operation(*args, **kwargs)
    except HTTPException as exc:
        if exc is not _UNAUTHENTICATED:
            raise
