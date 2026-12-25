# Setup diagnostics

Open the monitoring indicator in the feed footer for the checklist. The feed and checklist refresh their diagnostics every 30 seconds. Both routes below use the same bearer token as the feed.

- GET /api/setup/status reads service readiness, Redis Search and index sizes, provider observations, enabled source results, scheduling, workspace context and the latest screening counts. Provider credentials and exception messages never enter these records.
- POST /api/setup/test/embedding or /api/setup/test/classification makes a minimal provider request. A Redis reservation limits each provider to one explicit test per minute across the installation. Ordinary status reads incur no provider charges.

Last-run markers live in Redis. After Redis is cleared, the checklist shows unknown outcomes until another run. Source counts include all returned candidates. The tenant fetched count measures new papers admitted after deduplication for screening. Later counts describe that workspace's pre-filter passes, classification results, flags and errors. The papers search index is created when the first paper is indexed.

With no research context, a scheduled check records skipped_no_context and leaves both the seen guard and the source watermark untouched. A successful first context rebuild advances the scheduled job. Use the redis/redis-stack-server image for Redis Search support.

Example check from a skipped run:

```json
{"id":"tick","status":"warning","explanation":"The last check skipped screening because no context was available.","remedy":"Add research context.","outcome":"skipped_no_context","time":"2026-12-01T09:00:00+00:00"}
```
