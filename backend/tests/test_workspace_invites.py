import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.storage import store


@pytest.mark.integration
@pytest.mark.asyncio
async def test_single_use_invite_concurrent_redemption(durable_db):
    await store.create_invite("test-hash", "pilot", datetime.now(timezone.utc) + timedelta(days=1), 1)
    outcomes = await asyncio.gather(*(
        store.redeem_invite("test-hash", f"invite-{i}", "Same name", f"hash-{i}")
        for i in range(8)
    ))
    assert sum(outcomes) == 1
    assert await durable_db.fetchval("SELECT count(*) FROM tenants WHERE name='Same name'") == 1
    assert (await store.list_invites())[0]["uses"] == 1


async def test_invite_lifecycle(fake_db, monkeypatch):
    import httpx
    from app import main, config
    from app.auth import hash_token

    monkeypatch.setenv("AUTH_DISABLED", "false")
    config.get_config.cache_clear()
    now = datetime.now(timezone.utc)
    try:
        for code, days in [("active", 1), ("expired", -1), ("revoked", 1)]:
            invite = await store.create_invite(hash_token(code), "pilot", now + timedelta(days=days), 1)
        await store.revoke_invite(invite)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://localhost") as client:
            async def redeem(code):
                return await client.post("/api/invites/redeem", json={"code": code, "workspace_name": "Research"})
            results = await asyncio.gather(redeem("active"), redeem("active"))
            assert sorted(r.status_code for r in results) == [200, 400]
            token = next(r.json()["token"] for r in results if r.status_code == 200)
            for code in ["missing", "expired", "revoked"]:
                assert (await redeem(code)).json() == {"detail": "This invite cannot be redeemed."}
            headers = {"Authorization": "Bearer " + token}
            rotated = await client.post("/api/auth/rotate", headers=headers)
            assert rotated.status_code == 200
            assert (await client.get("/api/auth/session", headers=headers)).status_code == 401
            assert await store.get_tenant_by_token(hash_token(rotated.json()["token"]))
    finally:
        config.get_config.cache_clear()
