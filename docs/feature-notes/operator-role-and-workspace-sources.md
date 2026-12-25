# Operator access and workspace monitoring

Local auth-disabled requests and the static API token have operator access. Use the token issuer's `--operator` or `--no-operator` to change a workspace role. Rotation preserves the existing role by default. Existing tenants acquire `is_operator boolean NOT NULL DEFAULT false`.

Workspace monitoring criteria live in a separate tenant-keyed JSONB row so saving source interests preserves inheritance of screening thresholds. Sending null removes only the caller's override. Each tick combines the global defaults and active workspace criteria for enabled sources. Identical source/query pairs run once. Sources without query controls keep their existing adapter. Global paper dedup and fan-out apply to all results.

Each workspace can add 12 criteria across arXiv, J-STAGE and PubMed. Twelve leaves room for several interests per source while limiting each workspace's share of the queue. The 240-character PubMed limit accommodates multi-term queries. A tick attempts at most 16 distinct source/query pairs and resumes at the next pair after reaching either cap so a broad query cannot permanently consume the paper budget. Rotation and per-query timestamps live in the scheduler process. A restart resumes from the shared last-completed window and durable dedup absorbs repeats. Provider page sizes still bound retrieval.

## Route permissions

Tenant denotes any authenticated workspace. Public documentation routes are available only outside production.

| Route | Before | Now |
|---|---|---|
| DELETE `/api/context/{item_id}/evidence/{paper_id}` | Tenant | Tenant |
| DELETE `/api/context/{item_id}` | Tenant | Tenant |
| DELETE `/api/papers/{paper_id}/save` | Tenant | Tenant |
| GET `/` | Public | Public |
| GET `/api/auth/session` | Tenant | Tenant |
| GET `/api/context/{item_id}/evidence` | Tenant | Tenant |
| GET `/api/context` | Tenant | Tenant |
| GET `/api/dev/metrics` | Tenant | Operator |
| GET `/api/dev/status` | Tenant | Operator |
| GET `/api/digests/preview` | Tenant | Tenant |
| GET `/api/first-session/criteria/{item_id}` | Tenant | Tenant |
| GET `/api/first-session/runs/{run_id}` | Tenant | Tenant |
| GET `/api/first-session/sources` | New | Tenant |
| GET `/api/health/ready` | Tenant | Operator |
| GET `/api/health` | Public | Public |
| GET `/api/metrics/activity` | Tenant | Tenant |
| GET `/api/metrics/tenant` | Tenant | Tenant |
| GET `/api/metrics` | Tenant | Operator |
| GET `/api/monitoring` | Tenant | Operator |
| GET `/api/papers/archive` | Tenant | Tenant |
| GET `/api/papers/flagged` | Tenant | Tenant |
| GET `/api/papers/{paper_id}/feedback` | Tenant | Tenant |
| GET `/api/papers/{paper_id}/note` | Tenant | Tenant |
| GET `/api/profile` | Tenant | Tenant |
| GET `/api/settings/tenant` | Tenant | Tenant |
| GET `/api/settings` | Tenant | Operator |
| GET `/api/setup/status` | Tenant | Tenant (workspace only), operator (full diagnostics) |
| GET `/dev` | Public | Public |
| POST `/api/context/pdf` | Tenant | Tenant |
| POST `/api/context/text` | Tenant | Tenant |
| POST `/api/context/{item_id}/backfill` | Tenant | Tenant |
| POST `/api/first-session/runs/{item_id}` | Tenant | Tenant |
| POST `/api/ingest/run` | Tenant | Operator |
| POST `/api/library/import` | Tenant | Tenant |
| POST `/api/library/preview` | Tenant | Tenant |
| POST `/api/papers/export` | Tenant | Tenant |
| POST `/api/papers/{paper_id}/dismiss` | Tenant | Tenant |
| POST `/api/papers/{paper_id}/restore` | Tenant | Tenant |
| POST `/api/papers/{paper_id}/save` | Tenant | Tenant |
| POST `/api/profile/memory` | Tenant | Tenant |
| POST `/api/search` | Tenant | Tenant |
| POST `/api/setup/test/{provider}` | Tenant | Operator |
| PUT `/api/context/{item_id}/evidence/{paper_id}` | Tenant | Tenant |
| PUT `/api/context/{item_id}` | Tenant | Tenant |
| PUT `/api/first-session/sources` | New | Tenant |
| PUT `/api/papers/{paper_id}/feedback` | Tenant | Tenant |
| PUT `/api/papers/{paper_id}/note` | Tenant | Tenant |
| PUT `/api/settings/tenant` | Tenant | Tenant |
| PUT `/api/settings` | Tenant | Operator |
| GET `/docs`, `/docs/oauth2-redirect`, `/redoc`, `/openapi.json` | Public in development | Public in development |
