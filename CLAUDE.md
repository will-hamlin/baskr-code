# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Is

**baskr** is a passive literature-monitoring engine, run as a **self-hosted multi-tenant server** that desktop and web clients connect to. There is no central hosted service; the public site is a static landing page. It polls academic sources on a schedule, screens every new paper against **every tenant's** research context in one pass (cheap vector pre-filter → batched LLM classification), and serves each tenant its own flagged feed. It never answers user queries — it only watches. (One nuance: `POST /api/search` searches *already-flagged* papers — baskr's own output, not the literature.)

A **tenant is rows, not a deployment**: a research lab or a subscription topic, stored in the `tenants` table. Requests authenticate with a bearer token that resolves to a `tenant_id`; every tenant-scoped table carries that id. Papers are fetched, deduped, and embedded **once** for everyone — only Stage-2 classification scales with tenant matches.


## Running the Project

**Backend** (Python, FastAPI):
```bash
cd backend
pip install -r requirements.txt  # local development, including Windows and macOS
# Set env (see .env.example): DATABASE_URL is a HARD boot requirement.
uvicorn app.main:app --reload     # serves on :8000
```

**Dependencies:**
- **Postgres** — the durable system of record. Boot **aborts** without a reachable `DATABASE_URL`.
- **Redis Stack** — plain Redis won't work; the vector indexes need RediSearch:
  `docker run -p 6379:6379 redis/redis-stack-server:latest`

**Frontend:** `frontend/user-platform/` is the single Vite project: `npm install && npm run dev` → :5173, proxying `/api` to :8000. React hash routes are `#/`, `#/search`, `#/lab-context`, and `#/saved`. The standalone operations dashboard is `public/dev/index.html`; Vercel serves it at `/dev`, and the backend serves the same artifact at `/dev` locally. Its authenticated API routes live in `backend/app/dev/`.

**Local dev auth:** set `AUTH_DISABLED=true` (all requests resolve to the `default` tenant). Auth is **fail-closed** by default — see Multi-tenancy below.

## Environment Variables (key ones — full list in `app/config.py` / `.env.example`)

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | *(required)* | Postgres system of record; boot aborts if unset/unreachable |
| `DATABASE_SSL` | `require` | `require` \| `verify-full` \| `verify-ca` \| `disable` (local) |
| `REDIS_URL` | `redis://localhost:6379` | Redis Stack (RediSearch required) |
| `AUTH_DISABLED` | `false` | `true` = dev only; every request → default tenant |
| `API_AUTH_TOKEN` | *(empty)* | Optional static token → default tenant (single-tenant bridge) |
| `ENV` | `development` | `production` disables auto-docs (`/docs`, `/redoc`, `/openapi.json`) and makes `GET /` return a banner instead of redirecting to `/dev`; authenticated `/api/dev/*` remains available to the separately deployed operations dashboard |
| `CORS_ALLOWED_ORIGINS` | `http://localhost:5173` | Comma-separated browser origins; no wildcard |
| `RATE_LIMIT_ENABLED` / `RATE_LIMIT_DEFAULT` / `RATE_LIMIT_INGEST` / `RATE_LIMIT_EXPENSIVE` | `true` / `120/minute` / `6/hour` / `20/minute` | slowapi limits on the spend endpoints, keyed by workspace or client IP |
| `CONTACT_EMAIL` | *(empty)* | ToS identity → User-Agent mailto (all sources), PubMed `email`, OpenAlex `mailto`. Set in production |
| `OPENAI_API_KEY` | *(required for OpenAI embeddings)* | Embeddings (`text-embedding-3-small`, native 1536 dims) |
| `ANTHROPIC_API_KEY` | *(required for pipeline)* | Claude classification |
| `CLASSIFY_MODEL` | `claude-haiku-4-5` | Stage-2 classification ONLY — Batch API + prompt caching |
| `CLASSIFICATION_MODEL` | `claude-sonnet-4-6` | Quality-sensitive aux calls (PDF extraction, abstract summaries). NOT used by `classify()` |
| `SOURCES_ENABLED` | pubmed, arxiv, biorxiv, medrxiv, openalex | `pubmed,arxiv,biorxiv,medrxiv,openalex,chemrxiv` (chemrxiv is Cloudflare-blocked) |
| `MAX_PAPERS_PER_TICK` | `200` | Per-tick paper cap (overflow re-fetches next tick). NOTE: does not cap (paper, tenant) *pairs* |
| `SEEN_RETENTION_DAYS` | `90` | Housekeeping age-out for both dedup guards (0 disables) |
| `MAX_FLAGGED_PER_TENANT` | `1000` | Per-tenant feed ring buffer (0 disables) |
| `BACKFILL_ENABLED` / `BACKFILL_ON_ADD` | `true` | Retrospective backfill master/auto-trigger switches |
| `PDF_MAX_BYTES` / `PDF_MAX_PAGES` | `20971520` / `200` | Temporary PDF processing limits; no retained documents |

## Multi-tenancy (central processing model)

- **Auth → tenant** (`app/auth.py`): `resolve_tenant` HTTPBearer dependency. Order: `AUTH_DISABLED` → default tenant; token == `API_AUTH_TOKEN` → default; SHA-256 of token matches `tenants.token_ref` → that tenant; else **401**. `/api/health` stays open. Fail-closed: a deploy with no tokens configured rejects requests rather than running open.
- **Issue/rotate tenant tokens:** `python -m scripts.issue_tenant_token --name "Example Lab" --kind lab` (prints the token once; only its hash is stored).
- **Settings split:** global `Settings` (sources, poll interval, thresholds seed) via `GET/PUT /api/settings`; per-tenant `TenantSettings` (`vector_threshold`, `discard_labels`, `label_filter`) stored per tenant. **A tenant with no stored row inherits the global values** at screening time — do not "default" tenant settings, `None` is meaningful.
- **Metrics:** global counters in Redis (lossy, working layer); **per-tenant counters are durable** in Postgres `tenant_metrics` (`GET /api/metrics/tenant`). Units: global `papers_*` are paper-level; `by_label`/`by_source` are pair-level — they deliberately don't reconcile.

## Core Pipeline (`backend/app/pipeline/`) — multi-tenant fan-out

Each tick (`ingestion_loop.run_once`, APScheduler, one instance only):
1. **TickContext snapshot** (3 queries flat): global settings + stored per-tenant prefs + every tenant's context corpus (one `list_all_context` grouped by owner).
2. **Fetch + dedup once for everyone**: enabled sources → `store.mark_seen(dedup_key)` against the **global** `seen_dois` guard (DOI, else title hash). Capped by `MAX_PAPERS_PER_TICK`; overflow is not marked seen, so it retries.
3. **Phase A per paper** (`screener.screen_prefilter`): Stage 0 title-gate for abstract-less papers (vs best match across *any* tenant → abstract resolver: Europe PMC, else PDF + LLM summary); Stage 1 embeds once and by default runs **one shared KNN** (`k = max(10, 5×tenants-with-context)`) across the shared context index, grouped by owner — each tenant's top similarity vs **that tenant's** threshold → interested tenants. Set `CONTEXT_SEARCH_MODE=per_tenant` to query each populated corpus separately.
4. **Stage 2**: ONE Anthropic **Batch API** submission covering every (paper, tenant) pair (`llm.classify_batch`; opaque `custom_id`s). Prompt caching is split: the rubric block caches across ALL tenants, each tenant's full corpus block caches per tenant. Labels: `ANSWERS | EXTENDS | CONTRADICTS | BACKGROUND`; parse failures fall back to bounded synchronous `classify()`.
5. **Phase B per paper** (`screener.finalize_paper`): per-pair discard rule (tenant's `discard_labels`, default `[BACKGROUND]`), per-pair `FlaggedPaper` rows + papers-index entries + durable tenant counters. **Flywheel logging happens here for every pair, discards included.**
6. **Partial-failure story**: a paper is unmarked (retried next tick) ONLY if *no* tenant reached a terminal outcome. If some pairs resolved and others didn't, resolved pairs stand; each dropped pair logs + counts in that tenant's durable `errors` counter.
7. **Housekeeping** (best-effort, never fails the tick): age out `seen_dois` + `backfill_seen`, ring-buffer each tenant's feed to `MAX_FLAGGED_PER_TENANT`, drop pruned pairs' vector entries (except archived pairs — they stay searchable).

## Retrospective Backfill (`pipeline/backfill.py`) — per tenant

When a tenant adds context, backfill derives OpenAlex queries (no LLM), recalls prior work, and screens candidates **for that tenant only** (`screener.screen(paper, tenant_id)` — TAG-filtered KNN + that tenant's corpus). Dedup is two-layered and deliberately asymmetric: the global `seen_dois` guard is **read-only** to backfill (writing it would hide papers from other tenants' forward screening — the "poisoning" bug); per-tenant claims live in `backfill_seen (dedup_key, tenant_id)`. Errors release the claim. Bounded by `BACKFILL_*` caps (per run = per tenant). Demo: `scripts/demo_backfill.py` (`--reset` to undo).

## Flywheel Training Data (Step 6 — the future local-classifier dataset)

- **`training_log`** (PK `(paper_id, tenant_id)`, **never pruned**): every Stage-2 outcome — flags AND rule-discards — with label/reason, per-tenant Stage-1 similarity, model, and `corpus_hash`.
- **`training_corpora`**: content-hashed snapshots of each tenant's rendered corpus (`llm.render_corpus`, byte-identical to the prompt block), written once per distinct corpus version.
- **Feedback**: `POST /api/papers/{id}/dismiss` (hides from feed + `feedback='dismissed'`); save/archive records `'saved'`. Feedback lives on the log row → survives feed pruning; re-screens upsert the classification but preserve feedback. The legacy paper-card component also supports undo.

## Storage (`backend/app/storage/`) — always go through `store.py`

The **`store` facade** is the single entry point; it routes each entity to the right backend. Never import `db`/`redis_client` directly from pipeline/API code.

- **Postgres (durable system of record)** — `db.py`, schema in `db/schema.sql` (idempotent, applied at every boot; handles fresh installs AND in-place upgrades via additive `ALTER ... IF NOT EXISTS` + guarded `DO` blocks): `tenants`, `settings` (global sentinel row), `tenant_settings`, `tenant_metrics`, `context_items`, `flagged_papers` + `archive_papers` (composite PK `(id, tenant_id)` — the same paper flagged for N tenants is N rows; archive is never pruned), `seen_dois` (global), `backfill_seen` (per-tenant), `training_log`, `training_corpora`.
- **Redis (rebuildable working layer)** — `redis_client.py`: embedding cache (`baskr:emb:{sha256}`, 7-day TTL), global metrics hashes (`baskr:metrics`, `:by_label`, `:by_source`), last-run marker, and (via `vector_store.py`) both vector indexes. Wiping Redis loses nothing durable — proven by the verification gate.

## Vector Indexes (`app/vector_store.py`, RedisVL HNSW cosine, 1536 dims)

Both indexes are **shared and multi-tenant** (entries carry a `tenant_id` TAG):
- `baskr:idx:context` (prefix `baskr:ctxvec`) — every tenant's context; **rebuilt from Postgres** at boot and on any context change. `search_context(embedding, k, tenant_id=None)`: filtered to one tenant, or unfiltered = "which tenants care?" (matches carry owners).
- `baskr:idx:papers` (prefix `baskr:papervec`) — one entry per (paper, tenant), keyed `"{paper_id}:{tenant_id}"`; incrementally upserted and repaired in the background at boot from tenant-scoped flagged and archive pages. Recovery checks hash existence in batches, embeds missing records through the shared cache without charging workspace quota, and retries failures. Search coverage can be partial during recovery; read by `POST /api/search` with the caller's tenant TAG filter. A pre-tenancy index is migrated once (drop/recreate) on first use.

Changing `embedding_dims` invalidates both indexes + the embedding cache.

## Backend API (`app/main.py`) — all `/api/*` routes require a bearer token except `/api/health`

Tenant-scoped: `GET /papers/flagged` (excludes dismissed), `POST /papers/{id}/save`, `POST /papers/{id}/dismiss`, `GET /papers/archive`, `GET|POST /context*` (+ `POST /context/{id}/backfill`, `POST /context/pdf`), `POST /search`, `GET /profile`, `POST /profile/memory`, `GET /metrics/tenant`.
Global (any valid token): `GET /metrics`, `GET|PUT /settings`, `POST /ingest/run`.
Public surfaces include health, workspace instance metadata, invite redemption and digest confirmation/unsubscribe links, plus the `/dev` page (a data-less static shell that 404s where not bundled). The dashboard's `/api/dev/status` + `/api/dev/metrics` are **bearer-token gated** and mounted in every environment (the authenticated status view — the dashboard attaches an operator token). Production (`ENV=production`) drops the auto-docs (`/docs`, `/redoc`, `/openapi.json`) and makes `GET /` a service banner. CORS is restricted to `CORS_ALLOWED_ORIGINS` (no wildcard); the spend endpoints (`/ingest/run`, `/search`, `/context/pdf`, `/context/text`, `/context/{id}/backfill`, `/profile/memory`) are rate-limited via `app/ratelimit.py` (slowapi, per workspace or client IP). Verify a deploy with `scripts/check_prod_lockdown.py --url <url>`.

## Testing

```bash
cd backend
./.venv/Scripts/python.exe -m pytest -q -m "not integration"   # unit: fakeredis + in-memory durable fake
# Integration (real stores) — spin ephemeral infra, then:
docker run -d --name pg -e POSTGRES_PASSWORD=test -e POSTGRES_DB=baskr_test -p 55432:5432 postgres:16-alpine
docker run -d --name rs -p 56379:6379 redis/redis-stack-server:latest
TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/baskr_test DATABASE_SSL=disable \
TEST_REDIS_URL=redis://localhost:56379 ./.venv/Scripts/python.exe -m pytest -q -m integration
```
- The `durable_db` fixture **TRUNCATEs all tables** — point `TEST_DATABASE_URL` at a throwaway DB, never production.
- Unit tests fake the durable store by patching names **on `store`** (re-exports bind at import time) — see `conftest.py`'s `_FakeDurableStore`; keep it in sync with `db.py` signatures.
- **`tests/test_verification_gate.py`** is the multi-tenant acceptance gate (leakage, independent flags, metrics reconciliation, restart + Redis-wipe recovery). Re-run it green before onboarding any new tenant.
- Offline classifier eval harness: `backend/eval/` (`run_eval.py`).

## Key Constraints and Decisions

- **Postgres is the system of record; Redis is disposable.** `DATABASE_URL` unset = refuse to boot.
- **One scheduler instance only** (APScheduler is in-process) — never run two backends against one DB.
- **Errors self-heal per paper**, but per-(paper, tenant) partial failures drop the pair (visible in tenant `errors`) — see the partial-failure story above.
- **LLM output is structured JSON** `{label, reason}`; parse retried, then batch results fall back to sync calls (bounded).
- **Thresholds**: Stage-1 `vector_threshold` default 0.35 (per-tenant override; global inherited otherwise); Stage-0 `title_gate_threshold` 0.25 (global).
- **Embeddings at native 1536 dims** — `Config.embedding_dims` sizes the indexes and is passed to OpenAI's `dimensions` param.
- **PDF work is best-effort and once per paper**; failures never block flagging.
- Newly discovered papers use a UUIDv5 of the normalized DOI or title hash. Screening reuses the historical training-log ID in that workspace for the same key, including after feed pruning.
- **The training log is sacred**: never prune `training_log`/`training_corpora`; never let a re-screen erase `feedback`.

## PDF lifecycle policy

PDF context initialization and PDF-based abstract recovery are required. Both
process documents temporarily through `app/pdf_processing.py`; only context and
abstract results persist. Local PDF/thumbnail hosting is suspended. Legacy
storage environment variables are ignored. See [docs/pdf-lifecycle.md](docs/pdf-lifecycle.md)
for limits, compatibility, tests, and the restoration checkpoint at `5f90e89`.

See the [architecture overview](docs/architecture.md) for contributor entry points and the [release guide](docs/releasing.md) for snapshot publication.
