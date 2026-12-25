# Academic pipeline verification — 2026-09-08

## Findings and fixes

- A failed tenant write entered an error handler that referenced an undefined
  `paper`. Use the pending paper identity so the error remains isolated to its
  tenant and remaining tenants can finish.
- Per-pair result envelopes reported the global maximum similarity even when
  the stored paper had the correct tenant-specific score. Flag and discard
  envelopes now report the interested tenant's own score.
- Reject unrequested tenant resolutions before any training, metrics, or paper
  writes. Single-tenant searches also validate returned ownership before the
  title gate or screening threshold is evaluated.
- Select prompt matches after filtering by owner, then apply the three-hit cap.
  Copy evidence at prefilter time so later in-memory changes cannot rewrite it.
- Redis counter failures after a durable paper write no longer turn that write
  into an error/retry. Discard decisions also remain terminal when the working
  counter is unavailable; lost counter updates are logged.
- Destructive test fixtures no longer fall back to application service URLs.
  Real integration tests require explicit `TEST_DATABASE_URL` and
  `TEST_REDIS_URL`; the CI workflow provides disposable service containers.

## Verification design

New unit cases reproduce the former failures before fixes and cover ownership,
top-three selection, threshold equality, stable snapshots, per-tenant scores,
unknown resolutions, partial writes, and counter/index failures. Additional
tests prove the fixtures cannot connect via ordinary application URLs.

Real Postgres/Redis gate tests exercise source ingestion, vector matching,
tenant-filtered classifier inputs, durable paper/evidence storage, authenticated
feed/archive reads, preservation after context edits, partial tenant failure,
and avoidance of rescreening after an auxiliary counter failure. External paper,
embedding, and LLM providers are stubbed; only disposable stores receive writes.

Run unit tests from `backend`: `python -m pytest -m 'not integration' -q`.
The CI suite includes real Postgres and Redis Stack. Local integration runs must explicitly point both test
URLs at disposable services; never use an application database for these tests.

Automatic replay after ambiguous durable-write outcomes remains outside this
change. This does not claim exactly-once execution for transport failures whose
commit outcome cannot be determined.
