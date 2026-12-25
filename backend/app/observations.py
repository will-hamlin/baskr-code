import asyncio
import json
from datetime import datetime, timezone
from functools import wraps

from .storage import store


def now():
    return datetime.now(timezone.utc).isoformat()


def cause(exc):
    code = getattr(exc, "status_code", None) or getattr(
        getattr(exc, "response", None), "status_code", None
    )
    if (
        getattr(exc, "code", "") == "insufficient_quota"
        or "credit balance" in str(exc).lower()
    ):
        return "quota"
    return {401: "auth", 403: "auth", 402: "quota", 429: "rate limit"}.get(
        code, "network" if code is None else "service"
    )


async def record(key, **values):
    try:
        async with asyncio.timeout(0.5):
            await store.write_diagnostic(
                key, {k: json.dumps(v) for k, v in values.items()}
            )
    except Exception:
        pass  # Disposable observations must never affect screening.


async def read(key):
    try:
        async with asyncio.timeout(0.5):
            return {
                k: json.loads(v) for k, v in (await store.read_diagnostic(key)).items()
            }
    except Exception:
        return {}


def observed(provider, *, batch=False):
    def decorate(fn):
        @wraps(fn)
        async def wrapped(*args, **kwargs):
            try:
                result = await fn(*args, **kwargs)
            except Exception as exc:
                await record(
                    provider, outcome="error", last_error=now(), cause=cause(exc)
                )
                raise
            if batch and len(result) != len(args[0] if args else kwargs["items"]):
                previous = await read(provider)
                if previous.get("outcome") != "error":
                    await record(
                        provider, outcome="error", last_error=now(), cause="service"
                    )
            elif not batch or result:
                await record(provider, outcome="ok", last_success=now())
            return result

        return wrapped

    return decorate
