# Contributing to baskr

Create a feature branch from `dev` and open your pull request against `dev`.

## Local development

Use Python 3.13, Node.js 22.12 or later, and Docker. From the repository root, set up the backend in a Bash shell:

```sh
cd backend
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
cp .env.example .env
```

Use a local Postgres database and Redis Stack with RediSearch. Set `DATABASE_URL`, `DATABASE_SSL=disable`, and `REDIS_URL` in `backend/.env`. For local development, `AUTH_DISABLED=true` maps requests to the default tenant. See the [README](README.md) for container commands and screening API keys.

From `backend/`, run `uvicorn app.main:app --reload`. In another terminal, run `npm install` and `npm run dev` from `frontend/user-platform/`. Open http://localhost:5173. On Windows, use `.venv\Scripts\Activate.ps1` to activate the environment. After dependency installation, `.\start-dev.ps1` from the repository root starts the local services.

## Tests

With the virtual environment active, run `python -m pytest -q -m "not integration"` from `backend/`. Unit tests use fake stores.

Integration tests truncate database tables and can clear Redis. Start dedicated test containers from the repository root:

```sh
docker compose -f compose.test.yml up -d --wait
cd backend
TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/baskr_test \
DATABASE_SSL=disable TEST_REDIS_URL=redis://127.0.0.1:56379 \
REDIS_URL=redis://127.0.0.1:56379 python -m pytest -q -m integration
cd ..
docker compose -f compose.test.yml down -v
```

For frontend changes, run `npm test` and `npm run build` in `frontend/user-platform/`. For the desktop client, run the same commands in `client/desktop/`. For the server installer, run `python -m pytest -q installers/server/tests`.

The [end-to-end tests](e2e/README.md) run both clients against real servers. Run them after a change to sign-in, invites, or anything else that a client and a server do together.

## Preparing a change

Follow the naming and formatting of the surrounding code. Use the storage facade in backend API and pipeline code, and keep frontend components in TypeScript. Include a regression test when fixing a bug.

Sign off each commit with `git commit -s`. The sign-off records that you have the right to submit the contribution under the project's licence, as described in the [Developer Certificate of Origin](https://developercertificate.org/).

The [CI workflow](.github/workflows/ci.yml) runs HTTP acceptance tests against PostgreSQL and Redis Stack. The [installer workflow](.github/workflows/install-smoke.yml) exercises Linux setup, installs a baskr server and checks it from the outside, and dry-runs the Windows launcher. The [server and client workflow](.github/workflows/server-client.yml) tests the installers on Linux, Windows, and macOS, and runs the end-to-end tests. See [architecture](docs/architecture.md) and [release publication](docs/releasing.md).

Playwright covers the signed-out landing page in frontend CI and the installed workspace in Linux installer CI. See the [browser tests](frontend/user-platform/e2e) for both journeys.

## Backend dependency changes

Edit `backend/requirements.txt` to add or constrain a dependency. From `backend/`, regenerate and commit `requirements.lock` with the input change. To upgrade an existing package within its allowed range, append `--upgrade-package PACKAGE` to the compile command.

```sh
python -m pip install uv==0.13.12
uv pip compile requirements.txt --generate-hashes --python-version 3.13 --python-platform x86_64-unknown-linux-gnu --no-header --no-annotate -o requirements.lock
```
