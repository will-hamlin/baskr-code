import argparse
import asyncio
import secrets
from datetime import datetime, timedelta, timezone

from app.auth import hash_token
from app.storage import store


async def main():
    parser = argparse.ArgumentParser(description="Create workspace invitation codes.")
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--note", default="")
    parser.add_argument("--expires-days", type=int, default=30)
    parser.add_argument("--max-uses", type=int, default=1)
    args = parser.parse_args()
    if min(args.count, args.expires_days, args.max_uses) < 1:
        parser.error("count, expires-days and max-uses must be positive")
    expires = datetime.now(timezone.utc) + timedelta(days=args.expires_days)
    for _ in range(args.count):
        code = secrets.token_urlsafe(32)
        await store.create_invite(hash_token(code), args.note, expires, args.max_uses)
        print(code, flush=True)


if __name__ == "__main__":
    asyncio.run(main())
