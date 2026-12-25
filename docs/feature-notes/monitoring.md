# Readiness and bounded request telemetry

Existing /api/health remains cheap liveness. Authenticated
/api/health/ready concurrently probes Postgres and Redis with three-second
deadlines and returns 503 when either is unavailable. /api/monitoring reports
this process's uptime, status-code counts and total request duration. Every
response receives a generated X-Request-ID; 5xx logs contain that id, the route
template, status and duration, without request body/query/token values.

From backend, `python -m scripts.monitor_once https://server` reads
BASKR_MONITOR_TOKEN from the environment and returns JSON plus an exit status.
It never follows redirects with that token. No real server was probed, no
monitoring vendor account created, and no alert message sent in this branch.

Checkpoint: host/external-runner scheduling, alert destinations and durable
metrics retention remain. Process metrics reset on restart and differ by
worker. Readiness is dependency connectivity, not proof of fresh ingestion or
provider/LLM health; use existing operations status and last-run metrics for
those. A tenant token currently suffices, matching the existing dev status API;
separate operator roles remain a broader authorization project.

Unit tests cover deadlines/status/request ids and token-transport validation;
real Postgres + Redis integration verifies the healthy dependency path.
