import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from slowapi.util import get_remote_address

from .auth import workspace_write, TenantId, hash_token, require_operator
from .config import get_config
from .quotas import report
from .ratelimit import limiter
from .storage import store

router = APIRouter(prefix="/api")


class Redemption(BaseModel):
    code: str = Field(max_length=256)
    workspace_name: str = Field(min_length=1, max_length=120)


class CreateInviteIn(BaseModel):
    note: str = Field(default="", max_length=200)
    expires_days: int = Field(default=30, ge=1, le=365)
    max_uses: int = Field(default=1, ge=1, le=100)


def build_connect_uri(server_url: str, invite_code: str | None = None) -> str:
    """Link that opens the baskr client on this server, or "" without a URL."""
    server = server_url.strip().rstrip("/")
    if not server:
        return ""
    uri = "baskr://connect?server=" + quote(server, safe="")
    if invite_code:
        uri += "&invite=" + quote(invite_code, safe="")
    return uri


async def require_invites_enabled() -> None:
    if get_config().auth_disabled:
        raise HTTPException(409, "Invites are disabled while authentication is disabled.")


def token_response(token):
    return JSONResponse({"token": token}, headers={"Cache-Control": "no-store"})


@router.post("/invites/redeem", dependencies=[Depends(require_invites_enabled)])
@limiter.limit("5/minute", key_func=get_remote_address)
async def redeem(request: Request, body: Redemption):
    name = body.workspace_name.strip()
    if not name:
        raise HTTPException(422, "Enter a workspace name.")
    token = secrets.token_urlsafe(32)
    if not await store.redeem_invite(hash_token(body.code.strip()), str(uuid4()), name, hash_token(token)):
        raise HTTPException(400, "This invite cannot be redeemed.")
    return token_response(token)


@router.get("/operator/invites", dependencies=[Depends(require_invites_enabled), Depends(require_operator)])
async def list_invites():
    now = datetime.now(timezone.utc)
    invites = []
    for row in await store.list_invites():
        expires_at = row["expires_at"]
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        # Fields are named one by one so a stored hash can never pass through.
        invites.append({
            "id": row["id"],
            "note": row["note"],
            "expires_at": expires_at.isoformat(),
            "max_uses": row["max_uses"],
            "uses": row["uses"],
            "revoked": row["revoked"],
            "active": not row["revoked"] and row["uses"] < row["max_uses"] and expires_at > now,
        })
    return {"invites": invites}


@router.post("/operator/invites", dependencies=[Depends(require_invites_enabled), Depends(require_operator)])
async def create_invite(body: CreateInviteIn):
    code = secrets.token_urlsafe(32)
    note = body.note.strip()
    expires_at = datetime.now(timezone.utc) + timedelta(days=body.expires_days)
    invite_id = await store.create_invite(hash_token(code), note, expires_at, body.max_uses)
    # The code is shown once: only its hash is stored.
    return JSONResponse({
        "id": invite_id,
        "code": code,
        "note": note,
        "expires_at": expires_at.isoformat(),
        "max_uses": body.max_uses,
        "connect_uri": build_connect_uri(get_config().public_server_url, code),
    }, headers={"Cache-Control": "no-store"})


@router.post("/operator/invites/{invite_id}/revoke",
             dependencies=[Depends(require_invites_enabled), Depends(require_operator)])
async def revoke_invite(invite_id: int):
    if await store.revoke_invite(invite_id) is None:
        raise HTTPException(404, "Invite not found.")
    return {"id": invite_id, "revoked": True}


@router.post("/auth/rotate")
async def rotate(request: Request, tenant_id: TenantId):
    async with workspace_write(tenant_id):
        old = request.headers.get("authorization", "").partition(" ")[2].strip()
        cfg = get_config()
        token = secrets.token_urlsafe(32)
        if cfg.auth_disabled or not old or old == cfg.api_auth_token or not await store.rotate_workspace_token(
            tenant_id, hash_token(old), hash_token(token)
        ):
            raise HTTPException(409, "This credential cannot be rotated here.")
        return token_response(token)


@router.get("/usage")
async def usage(tenant_id: TenantId):
    if get_config().auth_disabled:
        items = await store.list_context(tenant_id)
        return report({}, {"context_items": len(items), "context_chars": sum(len(item.text) for item in items)},
                      datetime.now(timezone.utc).date())
    state = await store.workspace_quota(tenant_id)
    state["waiting_papers"] = dict(used=await store.count_deferred(tenant_id), limit=None, resets_at=None)
    return state
