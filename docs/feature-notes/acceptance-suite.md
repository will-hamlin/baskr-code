# HTTP acceptance suite

Run `python -m pytest -q -rx -m integration tests/test_http_acceptance.py`
from `backend/` after installing both requirements files. Set
`TEST_DATABASE_URL` and `TEST_REDIS_URL` to disposable Postgres and Redis Stack
instances. The fixtures truncate tables and flush Redis before and after tests.
CI provides Postgres 17 and Redis Stack and includes these stories in the full
pytest run. Without reachable test stores the integration fixtures skip.

The tests issue workspace tokens and drive the FastAPI routes with an ASGI
client. They cover operator permissions, tenant isolation, workspace criteria,
guided backfill and source errors, shared forward ingestion, feedback and
pruning, interrupted classification and synchronous fallback, digest consent
and delivery, Redis loss, and local mode. Provider clients and literature HTTP
responses are scripted. Delivery tests capture outgoing mail and drive the
scheduled job across a controlled window boundary.

Two expectations track data recovery across operations. A previously flagged
paper should remain searchable after Redis is flushed, and a reader judgment
should remain associated with the same DOI when it is recalled after pruning.
Use pytest's `-rx` output to see the exact failure when either story reaches
its known broken state.
