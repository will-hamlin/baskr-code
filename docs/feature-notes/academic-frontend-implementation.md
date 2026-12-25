# Academic frontend integration

## Acceptance

- Sign in, review real papers, save/remove, and reload with server state intact.
- Search/filter, detailed/condensed library views, relevance sort, source links,
  paper dialogs, and durable notes work without sample-data imports.
- Context mutations retain tenant ownership and rebuild the context index.
- Missing match evidence, dates, URLs, or metrics never produce fabricated values.
- Auth failures clear the authenticated UI; no browser-local paper/context cache.
- The application works at the existing root hash routes and builds for Vercel.

## Progress

- Root application switched to the academic React interface. Static `/academic/`
  remains unchanged as the approved fictional reference.
- Implemented API-backed feed/archive, source links, save/remove, notes,
  context CRUD, PDF review, and tenant screening preferences.
- Stored Stage-1 context snapshots on new flagged/archive rows. Both synchronous
  and batched classifier inputs now filter shared KNN matches by tenant before
  selecting the top three. Old rows show unavailable context alongside their
  recorded top similarity when present.
- Removed mock account identity, mock activity figures, and local-only paper
  state from the live app. Team/notification/profile editing remains unavailable.
- Preserved the legacy `#/search?q=...` semantic-search route.

## Run the live application

Run the backend from `backend` using the repository's documented environment and
Postgres/Redis services: `python -m uvicorn app.main:app --port 8000`.
From `frontend/user-platform`, run `npm ci` then `npm run dev`. Open
`http://localhost:5173/` and use your workspace access token. Vite proxies `/api`
to port 8000. The static Python server described in the original handoff runs
only the fictional preview; it does not run this authenticated application.

The frontend and backend changes belong together. Backend startup applies the
existing idempotent `db/schema.sql`, adding `matched_context` to both paper
tables and the independent tenant-keyed `paper_notes` table. This uses the
repository's existing schema-at-boot mechanism; no production schema was changed
during development. Notes are kept separately so rescreening does not overwrite
them. The backend database role must retain its existing schema-owner access;
the notes table has RLS enabled and grants no browser Data API access.

## Verification

- `python -m pytest -m 'not integration' -q` from `backend`.
- `npm test` and `npm run build` from `frontend/user-platform`.
- `scripts/verify-academic.cjs`: Playwright browser contract checks against a
  running frontend, using controlled API fixtures with no live account writes.
  Requires Playwright resolvable by Node (`NODE_PATH` can point at the bundled
  runtime modules). `BASKR_BROWSER_URL` overrides the default port 5185;
  `BASKR_BROWSER_EXECUTABLE` optionally selects an installed Chromium binary;
  `BASKR_BROWSER_OUTPUT` selects the screenshot directory (default: OS temp).
  Covers login, save/reload/remove, notes, context add/edit, sort, settings,
  logout, and 1569/1000/372px layouts.

## Boundaries

Historical match snapshots are not backfilled. Current context is never attached
to an older score as though it were original screening evidence. Header counters
are workspace lifetime screening and current saved counts; refresh time is the
UI data-fetch time. They are not the preview's fictional 24-hour/global totals.

Personal accounts, membership management, and notification delivery need their
own backend contracts. The live pages state their availability and do not pretend
to save those settings. Source schedules remain central; the new settings form
changes only this tenant's screening and feed preferences.
