# Academic header activity

The live header now labels screened papers as `Screened · past 24h` and saved papers as `Total papers saved · all time`.

`GET /api/metrics/activity` requires tenant authentication. Both totals are scoped to the resolved workspace, never a caller-supplied tenant ID. The read-only query uses existing tables and indexes; no migrations, backfills, ingestion runs, or application data changes are required.

- `screened_24h`: unique papers first recorded in the Stage-2 training log in the rolling interval `[as_of - 24 hours, as_of)`. Includes flagged and rule-discarded outcomes. Re-screening upserts preserve the original timestamp and do not inflate this count. This measures recorded Stage-2 classifications, not all Stage-1 candidates or LLM requests; failed historical logging cannot be recovered from the lifetime counter.
- `saved_total`: papers currently retained in this workspace's archive across all save dates. Removing a saved paper reduces the total. This is not a historical count of save-button clicks or previously removed papers.
- `as_of`: database timestamp shared by both counts.

During a frontend-first rollout, the saved count falls back to the existing archive read. The screened count shows an em dash if the activity endpoint is unavailable; it never substitutes the lifetime counter or a fabricated zero.

Validation covers authentication, resolved-tenant scope, exact 24-hour boundaries, future timestamps, both outcome types, retry deduplication, old saves, removals, and cross-tenant isolation. Database integration tests run only on the explicit disposable TEST_DATABASE_URL service. Frontend tests cover summary refresh after saving and compatibility with the older backend. Browser checks use intercepted API fixtures only.
