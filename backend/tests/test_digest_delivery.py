from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock

import httpx
import pytest

from app import digest_delivery as delivery
from app.main import app
from app.storage import store


def test_dst_boundaries():
    prefs = delivery.Preferences(timezone="America/New_York", hour=2)
    start, end = delivery.window(prefs, datetime(2025, 3, 9, 12, tzinfo=UTC))
    assert end.hour == 7 and start.hour == 7  # nonexistent 02:00 moves to 03:00
    prefs.hour = 1
    _, end = delivery.window(prefs, datetime(2025, 11, 2, 12, tzinfo=UTC))
    assert end.hour == 5  # first occurrence
    prefs.frequency, prefs.weekday = "weekly", 0
    start, end = delivery.window(prefs, datetime(2025, 3, 11, tzinfo=UTC))
    assert (end-start).total_seconds() == 167*3600


async def test_unconfigured(fake_db, monkeypatch):
    monkeypatch.setenv("DIGEST_SMTP_HOST", "")
    scheduler = Mock()
    delivery.register(scheduler)
    scheduler.add_job.assert_not_called()
    assert (await delivery.preferences("a"))["unavailable"]


@pytest.mark.parametrize("failed", [False, True])
async def test_consent_and_delivery(fake_db, monkeypatch, failed):
    monkeypatch.setattr(delivery, "mail_config", lambda: ("smtp", 465, "ssl", "", "", "sender@example.org", "http://localhost"))
    transport = Mock()
    monkeypatch.setattr(delivery, "transmit", transport)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        base = "/api/digests/"
        prefs = (await client.get(base+"preferences")).json()
        assert not prefs["enabled"] and not prefs["verified"] and not prefs["send_empty"]
        prefs.update(address="recipient@example.org", send_empty=True)
        assert (await client.put(base+"preferences", json=prefs)).is_success
        assert (await client.post(base+"test")).status_code == 409
        assert (await client.post(base+"verify")).is_success
        link = transport.call_args.args[1].get_content().splitlines()[-1]
        token = parse_qs(urlsplit(link).query)["token"][0]
        rev, state = await store.digest_state("default")
        assert token not in str(state)
        assert (await client.post(link.replace("tenant=default", "tenant=other"))).status_code == 400
        await store.save_digest_state("default", rev, dict(state, expires=0))
        assert (await client.post(link)).status_code == 400
        await client.post(base+"verify")
        link = transport.call_args.args[1].get_content().splitlines()[-1]
        assert (await client.post(link)).is_success
        assert (await client.post(link)).status_code == 400
        prefs["enabled"] = True
        assert (await client.put(base+"preferences", json=prefs)).is_success
        rev, state = await store.digest_state("default")
        await store.save_digest_state("default", rev, dict(state, since=0))
        transport.reset_mock()
        if failed:
            transport.side_effect = TimeoutError()
        await delivery.run_due()
        await delivery.run_due()
        assert transport.call_count == 1
        assert (await store.last_digest("default"))["status"] == ("uncertain" if failed else "sent")
        msg = transport.call_args.args[1]
        unsubscribe = str(msg["List-Unsubscribe"])[1:-1]
        from app import auth
        from types import SimpleNamespace
        monkeypatch.setattr(auth, "get_config", lambda: SimpleNamespace(auth_disabled=False, api_auth_token=""))
        assert (await client.get(base+"preferences")).status_code == 401
        assert (await client.post(unsubscribe.replace("tenant=default", "tenant=other"))).status_code == 400
        assert (await client.post(unsubscribe)).is_success
        assert not (await delivery.preferences("default"))["enabled"]


@pytest.mark.integration
async def test_postgres_digest_claim(durable_db):
    import asyncio
    from app.models import Tenant
    from app.storage import db

    tenant = Tenant(name="digest test")
    await db.create_tenant(tenant)
    assert await db.save_digest_state(tenant.id, 0, {"enabled": True})
    assert await db.digest_state(tenant.id) == (1, {"enabled": True})
    assert not await db.save_digest_state(tenant.id, 0, {})
    end = datetime.now(UTC)
    claims = await asyncio.gather(*(db.claim_digest(tenant.id, end, 1) for _ in range(2)))
    assert sorted(claims) == [False, True]
    assert (await db.last_digest(tenant.id))["status"] == "uncertain"
    await db.finish_digest(tenant.id, end, "sent")
    assert (await db.last_digest(tenant.id))["status"] == "sent"


@pytest.mark.integration
async def test_verification_cap_workspace_and_recipient(durable_db):
    import asyncio
    from app.storage import db

    reserve = db.reserve_digest_verification
    claims = await asyncio.gather(*(reserve("workspace", "recipient") for _ in range(6)))
    assert claims.count(True) == 3
    assert not await reserve("workspace", "other-recipient")
    assert not await reserve("other-workspace", "recipient")
    assert await reserve("other-workspace", "other-recipient")
