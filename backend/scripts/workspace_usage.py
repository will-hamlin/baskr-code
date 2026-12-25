import argparse
import asyncio

from app.quotas import METRICS
from app.storage import store


async def main():
    parser = argparse.ArgumentParser(description="Inspect hosted workspace quotas or set a limit.")
    parser.add_argument("tenant")
    parser.add_argument("--set", choices=METRICS)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if bool(args.set) != (args.limit is not None) or (args.limit is not None and args.limit < 0):
        parser.error("Supply --set and a nonnegative --limit together")
    if await store.get_tenant(args.tenant) is None:
        parser.error("Unknown tenant")
    if args.set:
        await store.set_quota_override(args.tenant, args.set, args.limit)
    for key, entry in (await store.workspace_quota(args.tenant)).items():
        print(key, entry)


if __name__ == "__main__":
    asyncio.run(main())
