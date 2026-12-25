"""
Production lockdown check (deploy playbook Phase 1 verification).

Run this against a *running* backend deployed in production mode to prove the
Phase 1 hardening is live — rather than eyeballing it once by hand. It asserts:

  1. Auth (1a):  every /api/* route except /api/health returns 401 without a
                 valid bearer token; /api/health stays open.
  2. Surface (1d): auto-docs (/docs, /openapi.json) are gone (404), GET / does
                 not redirect to /dev, and the /api/dev/* endpoints require a
                 bearer token.
  3. CORS (1b):  a browser preflight from a foreign origin gets no
                 access-control-allow-origin header.
  4. Rate limit (1c): hammering /api/search trips a 429 within the budget.
                 Skipped unless a valid token is supplied (the endpoint 401s
                 first without one) and --check-rate-limit is passed.

Usage:
    python -m scripts.check_prod_lockdown --url https://baskr.example.com \
        [--token <valid-bearer-token> --check-rate-limit]

Exit code 0 = all checks passed; 1 = one or more failed (details printed).
The rate-limit probe intentionally consumes part of the token's budget, so run
it against staging or accept the brief throttling on the probed token.
"""

from __future__ import annotations

import argparse
import sys

import httpx

# Representative protected routes across verbs; none should answer without auth.
# Includes the dev dashboard's JSON endpoints — they're bearer-gated (the
# authenticated status view), not removed, so they must 401 without a token.
PROTECTED = [
    ("GET", "/api/auth/session"),
    ("GET", "/api/papers/flagged"),
    ("GET", "/api/papers/archive"),
    ("GET", "/api/context"),
    ("POST", "/api/search"),
    ("POST", "/api/ingest/run"),
    ("GET", "/api/settings"),
    ("GET", "/api/metrics"),
    ("GET", "/api/profile"),
    ("GET", "/api/dev/status"),
    ("GET", "/api/dev/metrics"),
]

# Surface that must be absent in production: the auto-docs. (The /dev page is a
# data-less static shell that 404s in prod images anyway; the /api/dev/* data
# endpoints are auth-gated above, not removed.)
TRIMMED = ["/docs", "/openapi.json"]

FOREIGN_ORIGIN = "https://evil.example.com"


class Checker:
    def __init__(self, base_url: str) -> None:
        self.base = base_url.rstrip("/")
        self.failures: list[str] = []

    def _fail(self, msg: str) -> None:
        self.failures.append(msg)
        print(f"  FAIL  {msg}")

    def _ok(self, msg: str) -> None:
        print(f"  ok    {msg}")

    def check_health_open(self, client: httpx.Client) -> None:
        print("[health] /api/health must answer without a token")
        r = client.get(f"{self.base}/api/health")
        if r.status_code == 200:
            self._ok(f"/api/health → 200 ({r.json().get('status')})")
        else:
            self._fail(f"/api/health → {r.status_code}, expected 200")

    def check_auth(self, client: httpx.Client) -> None:
        print("[auth] protected routes must return 401 without a token")
        for method, path in PROTECTED:
            r = client.request(method, f"{self.base}{path}")
            if r.status_code == 401:
                self._ok(f"{method} {path} → 401")
            else:
                self._fail(f"{method} {path} → {r.status_code}, expected 401")

    def check_surface(self, client: httpx.Client) -> None:
        print("[surface] auto-docs must be gone and root must not redirect")
        for path in TRIMMED:
            r = client.get(f"{self.base}{path}")
            if r.status_code == 404:
                self._ok(f"{path} → 404")
            else:
                self._fail(f"{path} → {r.status_code}, expected 404")
        # GET / must not bounce to /dev.
        r = client.get(f"{self.base}/", follow_redirects=False)
        location = r.headers.get("location", "")
        if r.is_redirect and "/dev" in location:
            self._fail(f"/ redirects to {location}, expected no /dev redirect")
        else:
            self._ok("/ does not redirect to /dev")

    def check_cors(self, client: httpx.Client) -> None:
        print("[cors] foreign-origin preflight must be refused")
        r = client.request(
            "OPTIONS",
            f"{self.base}/api/search",
            headers={
                "Origin": FOREIGN_ORIGIN,
                "Access-Control-Request-Method": "POST",
            },
        )
        allow = r.headers.get("access-control-allow-origin")
        if allow in (None, ""):
            self._ok(f"no access-control-allow-origin for {FOREIGN_ORIGIN}")
        else:
            self._fail(f"access-control-allow-origin={allow!r} for {FOREIGN_ORIGIN}")

    def check_rate_limit(self, client: httpx.Client, token: str) -> None:
        print("[rate-limit] /api/search must trip 429 within budget")
        headers = {"Authorization": f"Bearer {token}"}
        tripped = False
        for i in range(40):
            r = client.post(
                f"{self.base}/api/search",
                json={"question": "lockdown probe", "limit": 1},
                headers=headers,
            )
            if r.status_code == 429:
                tripped = True
                self._ok(f"429 after {i + 1} requests (Retry-After={r.headers.get('Retry-After')})")
                break
        if not tripped:
            self._fail("no 429 after 40 requests — is rate limiting enabled?")


def main() -> int:
    ap = argparse.ArgumentParser(description="Baskr production lockdown check")
    ap.add_argument("--url", required=True, help="Base URL of the running backend")
    ap.add_argument("--token", default=None, help="Valid bearer token (enables the rate-limit probe)")
    ap.add_argument(
        "--check-rate-limit",
        action="store_true",
        help="Consume part of --token's budget to prove the 429 path",
    )
    args = ap.parse_args()

    checker = Checker(args.url)
    with httpx.Client(timeout=30.0) as client:
        checker.check_health_open(client)
        checker.check_auth(client)
        checker.check_surface(client)
        checker.check_cors(client)
        if args.check_rate_limit:
            if not args.token:
                checker.failures.append("--check-rate-limit requires --token")
                print("  FAIL  --check-rate-limit requires --token")
            else:
                checker.check_rate_limit(client, args.token)

    print()
    if checker.failures:
        print(f"LOCKDOWN CHECK FAILED — {len(checker.failures)} problem(s)")
        return 1
    print("LOCKDOWN CHECK PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
