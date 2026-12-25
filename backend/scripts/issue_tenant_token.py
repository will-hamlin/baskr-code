"""
Issue (or rotate) a tenant's API bearer token.

Central processing model, Step 2: tenants authenticate with a bearer token that
resolves to their tenant_id. This CLI creates a tenant (or updates an existing
one) and prints a freshly generated token ONCE — only its SHA-256 hash is stored
in tenants.token_ref, so the raw token cannot be recovered later. Re-running for
the same tenant rotates the token (old one stops working).

Usage:
    python -m scripts.issue_tenant_token --name "Example Lab" --kind lab
    python -m scripts.issue_tenant_token --id topic-crispr --name "CRISPR" --kind topic

Requires DATABASE_URL (the durable store) in the environment / .env.
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.auth import hash_token  # noqa: E402
from app.models import Tenant, TenantKind  # noqa: E402
from app.storage import store  # noqa: E402


def _slugify(name: str) -> str:
    slug = "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug or "tenant"


async def _issue(tenant_id: str, name: str, kind: TenantKind, operator: bool | None = None) -> tuple[Tenant, str]:
    # token_urlsafe(32) → ~43 chars, 256 bits of entropy.
    token = secrets.token_urlsafe(32)
    existing = await store.get_tenant(tenant_id)
    if existing is not None and not existing.active:
        raise ValueError("Tenant is inactive; token rotation cannot reactivate an offboarded tenant")
    tenant = Tenant(
        id=tenant_id,
        name=name,
        kind=kind,
        is_operator=operator if operator is not None else bool(existing and existing.is_operator),
        token_ref=hash_token(token),
        # Preserve original creation time when rotating an existing tenant.
        created_at=existing.created_at if existing else Tenant(name=name).created_at,
    )
    await store.create_tenant(tenant)
    return tenant, token


async def _main() -> None:
    parser = argparse.ArgumentParser(description="Issue/rotate a tenant API token.")
    parser.add_argument("--name", required=True, help="Human-readable tenant name.")
    parser.add_argument(
        "--kind",
        choices=[k.value for k in TenantKind],
        default=TenantKind.LAB.value,
        help="lab (researcher/pilot) or topic (subscription feed).",
    )
    parser.add_argument(
        "--id",
        default=None,
        help="Tenant id (defaults to a slug of --name). Reuse to rotate the token.",
    )
    parser.add_argument('--operator', action=argparse.BooleanOptionalAction, default=None)
    args = parser.parse_args()

    tenant_id = args.id or _slugify(args.name)
    try:
        tenant, token = await _issue(tenant_id, args.name, TenantKind(args.kind), args.operator)
    finally:
        await store.shutdown()

    print(f"tenant id : {tenant.id}")
    print(f"kind      : {tenant.kind.value}")
    print(f"name      : {tenant.name}")
    print(f"token     : {token}")
    print("\nStore this token now — only its hash is persisted; it cannot be shown again.")
    print('Use it as:  Authorization: Bearer <token>')


if __name__ == "__main__":
    asyncio.run(_main())
