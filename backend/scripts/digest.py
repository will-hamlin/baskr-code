"""Run from backend: python -m scripts.digest TENANT --output digest.json.

Preview is the default. --send-slack posts the preview. --send-email processes
the latest due workspace window using the same consent and ledger as the scheduler.
"""
import argparse
import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from app.digests import preview, send_slack_once
from app.storage import store


async def run(args):
    try:
        tenant = await store.get_tenant(args.tenant)
        if tenant is None or not tenant.active:
            raise ValueError("Unknown or inactive tenant")
        digest = await preview(args.tenant, args.days)
        Path(args.output).write_text(json.dumps(digest, ensure_ascii=False, indent=2), encoding="utf-8")
        if args.send_slack:
            await send_slack_once(digest, os.environ["DIGEST_SLACK_WEBHOOK"])
        if args.send_email:
            from app.digest_delivery import configured, process_window
            await process_window(args.tenant, datetime.now(UTC), configured())
    finally:
        await store.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tenant")
    parser.add_argument("--days", type=int, choices=(1, 7), default=1)
    parser.add_argument("--output", required=True)
    channel = parser.add_mutually_exclusive_group()
    channel.add_argument("--send-slack", action="store_true")
    channel.add_argument("--send-email", action="store_true")
    asyncio.run(run(parser.parse_args()))
