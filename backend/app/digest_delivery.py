"""Workspace digest consent, local calendar windows and at-most-once SMTP delivery."""
import asyncio
from datetime import UTC, datetime, time, timedelta
from email.headerregistry import Address
from email.message import EmailMessage
from html import escape
import hashlib
import hmac
import logging
import os
import secrets
import smtplib
import ssl
from typing import Literal
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import dotenv_values
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, field_validator

from .auth import workspace_write, TenantId
from .digests import email_message, preview
from .models import Label
from .ratelimit import limiter
from .storage import store

router = APIRouter(prefix="/api/digests")
logger = logging.getLogger(__name__)


class Preferences(BaseModel):
    enabled: bool = False
    address: str = Field(default="", max_length=254)
    frequency: Literal["daily", "weekly"] = "daily"
    weekday: int = Field(0, ge=0, le=6)
    hour: int = Field(9, ge=0, le=23)
    timezone: str = "UTC"
    send_empty: bool = False
    labels: list[Label] = Field(default_factory=lambda: list(Label))

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("Unknown time zone") from exc
        return value

    @field_validator("address")
    @classmethod
    def valid_address(cls, value):
        if value:
            try:
                parsed = Address(addr_spec=value)
                if not parsed.domain or not parsed.username or parsed.addr_spec != value:
                    raise ValueError()
            except Exception as exc:
                raise ValueError("Enter a single email address") from exc
        return value


def mail_config():
    env = {**dotenv_values(".env"), **os.environ}
    def read(key, default=""):
        return env.get("DIGEST_" + key, default) or ""
    host, sender, base = read("SMTP_HOST"), read("EMAIL_FROM"), read("PUBLIC_BASE_URL").rstrip("/")
    mode = read("SMTP_TLS", "ssl")
    try:
        parsed = urlsplit(base)
        if not host or not sender or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
            raise ValueError()
        if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1")):
            raise ValueError()
        Preferences.valid_address(sender)
        port = int(read("SMTP_PORT", "465" if mode == "ssl" else "587"))
        if mode not in ("ssl", "starttls") or not 0 < port <= 65535 or bool(read("SMTP_USER")) != bool(read("SMTP_PASSWORD")):
            raise ValueError()
    except ValueError:
        return None
    return host, port, mode, read("SMTP_USER"), read("SMTP_PASSWORD"), sender, base


def configured():
    cfg = mail_config()
    if not cfg:
        raise HTTPException(503, "Server SMTP settings or public URL are missing or invalid.")
    return cfg


def transmit(cfg, message):
    host, port, mode, user, password, _, _ = cfg
    context = ssl.create_default_context()
    connection = (smtplib.SMTP_SSL(host, port, timeout=20, context=context) if mode == "ssl"
                  else smtplib.SMTP(host, port, timeout=20))
    with connection as smtp:
        if mode == "starttls":
            smtp.starttls(context=context)
        if user:
            smtp.login(user, password)
        smtp.send_message(message)


async def send(cfg, msg):
    try:
        await asyncio.to_thread(transmit, cfg, msg)
    except Exception:
        raise HTTPException(502, "SMTP delivery could not be confirmed.") from None


async def save(tenant, rev, state):
    if not await store.save_digest_state(tenant, rev, state):
        raise HTTPException(409, "Settings changed. Reload and try again.")


@router.get("/preferences")
async def preferences(tenant_id: TenantId):
    _, state = await store.digest_state(tenant_id)
    return dict(**Preferences(**state).model_dump(), verified=bool(state.get("verified")),
                unavailable=None if mail_config() else "Server SMTP settings or public URL are missing or invalid.",
                last=await store.last_digest(tenant_id))


@router.put("/preferences")
async def update(prefs: Preferences, tenant_id: TenantId):
    async with workspace_write(tenant_id):
        rev, old = await store.digest_state(tenant_id)
        state = old.copy() if old.get("address") == prefs.address else {}
        if prefs.enabled and not state.get("verified"):
            raise HTTPException(409, "Verify your address before enabling delivery.")
        if prefs.enabled and not old.get("enabled"):
            state["since"] = datetime.now(UTC).timestamp()
        state.update(prefs.model_dump(mode="json"))
        await save(tenant_id, rev, state)
        return await preferences(tenant_id)


@router.post("/verify")
@limiter.limit("3/hour")
async def verify(request: Request, tenant_id: TenantId):
    async with workspace_write(tenant_id):
        cfg = configured()
        rev, state = await store.digest_state(tenant_id)
        if not state.get("address") or state.get("verified"):
            raise HTTPException(409, "Save an unverified address first.")
        workspace_hash = hashlib.sha256(tenant_id.encode()).hexdigest()
        recipient_hash = hashlib.sha256(state["address"].casefold().encode()).hexdigest()
        if not await store.reserve_digest_verification(workspace_hash, recipient_hash):
            raise HTTPException(429, "Verification email limit reached.")
        token = secrets.token_urlsafe(32)
        state.update(token_hash=hashlib.sha256(token.encode()).hexdigest(), expires=datetime.now(UTC).timestamp()+3600)
        await save(tenant_id, rev, state)
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = "Confirm your baskr digest address", cfg[-2], state["address"]
        msg.set_content("Confirm your email address within one hour:\n" + cfg[-1] + "/api/digests/confirm?" +
                        urlencode(dict(tenant=tenant_id, token=token)))
        await send(cfg, msg)
        return {"sent": True}


def link_form(action):
    # GET is safe for automatic email security scanners. The browser posts back
    # to the same URL, including its tenant and capability query parameters.
    return HTMLResponse(f'<meta name="referrer" content="no-referrer"><form method="post">'
                        f'<button>{action}</button></form>', headers={"Cache-Control": "no-store"})


@router.get("/confirm")
async def confirm_form():
    return link_form("Confirm my digest email")


@router.post("/confirm")
async def confirm(tenant: str, token: str):
    rev, state = await store.digest_state(tenant)
    if state.get("expires", 0) <= datetime.now(UTC).timestamp() or not hmac.compare_digest(
            state.get("token_hash", ""), hashlib.sha256(token.encode()).hexdigest()):
        raise HTTPException(400, "Expired or invalid verification link.")
    del state["token_hash"], state["expires"]
    state.update(verified=True, secret=secrets.token_hex(32))
    async with workspace_write(tenant):
        await save(tenant, rev, state)
    return "Address confirmed. Open workspace settings to enable your digest."


def signature(tenant, state):
    return hmac.new(state["secret"].encode(), tenant.encode(), "sha256").hexdigest()


@router.get("/unsubscribe")
async def unsubscribe_form():
    return link_form("Unsubscribe from workspace digests")


@router.post("/unsubscribe")
async def unsubscribe(tenant: str, token: str):
    rev, state = await store.digest_state(tenant)
    if not state.get("secret") or not hmac.compare_digest(signature(tenant, state).encode(), token.encode()):
        raise HTTPException(400, "Invalid unsubscribe link.")
    state.update(enabled=False, verified=False)
    state.pop("secret")
    async with workspace_write(tenant):
        await save(tenant, rev, state)
    return "Unsubscribed from workspace digest emails."


def window(prefs, now, upcoming=False):
    zone = ZoneInfo(prefs.timezone)
    local = now.astimezone(zone)
    date = local.date()
    days = 1 if prefs.frequency == "daily" else 7
    if days == 7:
        date -= timedelta(days=(date.weekday()-prefs.weekday) % 7)
    def boundary(day):
        return datetime.combine(day, time(prefs.hour), zone).astimezone(UTC)
    if boundary(date) > now:
        date -= timedelta(days=days)
    if upcoming:
        date += timedelta(days=days)
    return boundary(date-timedelta(days=days)), boundary(date)


async def render(tenant, prefs, start, end, cfg):
    return await preview(tenant, 1 if prefs.frequency == "daily" else 7, now=end, start=start,
                         labels=[label.value for label in prefs.labels], app_url=cfg[-1]+"/#/" if cfg else None)


@router.get("/next")
async def next_preview(tenant_id: TenantId):
    _, state = await store.digest_state(tenant_id)
    prefs = Preferences(**state)
    return await render(tenant_id, prefs, *window(prefs, datetime.now(UTC), True), mail_config())


async def deliver(tenant, state, digest, cfg):
    if await store.erasure_requested(tenant):
        return
    link = cfg[-1] + "/api/digests/unsubscribe?" + urlencode(dict(tenant=tenant, token=signature(tenant, state)))
    digest = dict(digest, text=digest["text"]+"\nUnsubscribe: "+link,
                  html=digest["html"].replace("</body>", f'<p><a href="{escape(link)}">Unsubscribe</a></p></body>'))
    msg = email_message(digest, cfg[-2], state["address"])
    msg["List-Unsubscribe"] = f"<{link}>"
    msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    await send(cfg, msg)


@router.post("/test")
@limiter.limit("3/hour")
async def test_delivery(request: Request, tenant_id: TenantId):
    async with workspace_write(tenant_id):
        cfg = configured()
        rev, state = await store.digest_state(tenant_id)
        if not state.get("verified"):
            raise HTTPException(409, "Verify your address first.")
        digest = await next_preview(tenant_id)
        if (await store.digest_state(tenant_id))[0] != rev:
            raise HTTPException(409, "Settings changed. Try again.")
        await deliver(tenant_id, state, digest, cfg)
        return {"sent": True}


async def process_window(tenant, now, cfg):
    rev, state = await store.digest_state(tenant)
    prefs = Preferences(**state)
    start, end = window(prefs, now)
    if not prefs.enabled or not state.get("verified") or end.timestamp() < state["since"]:
        return
    last = await store.last_digest(tenant)
    if last and last["attempted_at"] >= end:
        return
    digest = await render(tenant, prefs, start, end, cfg)
    if not await store.claim_digest(tenant, end, rev):
        return
    error = None
    status = "empty"
    if digest["count"] or prefs.send_empty:
        try:
            await deliver(tenant, state, digest, cfg)
            status = "sent"
        except HTTPException:
            status = "uncertain"
            error = "SMTP delivery could not be confirmed."
    await store.finish_digest(tenant, end, status, error)


async def run_due():
    async with store.work_fence():
        await _run_due()


async def _run_due():
    cfg = mail_config()
    if not cfg:
        return
    now = datetime.now(UTC)
    for tenant in await store.digest_tenants():
        try:
            await process_window(tenant, now, cfg)
        except Exception:
            logger.error("Could not process workspace digest")


def register(scheduler):
    if mail_config():
        scheduler.add_job(run_due, "interval", minutes=1, id="workspace-digests",
                          max_instances=1, coalesce=True, replace_existing=True)
