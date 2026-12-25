import argparse
import asyncio

from app.storage import store


async def main():
    parser = argparse.ArgumentParser(description="List or revoke workspace invites.")
    parser.add_argument("--revoke", metavar="ID", type=int)
    args = parser.parse_args()
    if args.revoke is not None:
        if await store.revoke_invite(args.revoke) is None:
            parser.error("Unknown invite ID")
    else:
        for row in await store.list_invites():
            print(dict(row))


if __name__ == "__main__":
    asyncio.run(main())
