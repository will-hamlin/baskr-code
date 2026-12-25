"""Revoke a tenant and stop future screening without deleting their data.

Stop the ingestion scheduler before running (an already-running tick has a
snapshot). Default is a read-only preview; --apply commits deactivation.
"""
import argparse
import asyncio
import json

from app.storage import store


async def run(tenant_id, apply=False, erase=False):
    tenant = await store.get_tenant(tenant_id)
    if tenant is None:
        raise ValueError("Tenant not found")
    if erase:
        preview = await store.erasure_counts(tenant_id)
        if apply and await store.begin_erasure(tenant_id, tenant.name):
            await store.finish_erasure(tenant_id)
        return {"tenant_id": tenant_id, "action": "erase workspace", "rows": preview, "applied": apply}
    if tenant_id == "default":
        raise ValueError("The default tenant cannot be offboarded")
    preview = {"tenant_id": tenant.id, "name": tenant.name, "active": tenant.active,
               "context_items": len(await store.list_context(tenant_id)),
               "flagged_papers": await store.count_flagged(tenant_id, include_dismissed=True),
               "training_rows": await store.count_training_log(tenant_id),
               "action": "revoke token and deactivate; retain all data", "applied": False}
    if apply:
        preview["applied"] = await store.deactivate_tenant(tenant_id)
    return preview


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tenant_id")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--erase", action="store_true", help="Permanently erase workspace data")
    parser.add_argument("--dry-run", action="store_true", help="Print affected records without changing data")
    args = parser.parse_args()
    try:
        print(json.dumps(await run(args.tenant_id, args.apply and not args.dry_run, args.erase), indent=2))
    finally:
        await store.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
