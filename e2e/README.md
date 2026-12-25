# End-to-end tests

These tests run the web client and the desktop client against two real baskr servers. Each server is its own process with its own PostgreSQL database and Redis. Nothing leaves your computer: literature sources are off, the API keys are fake, and a local stand-in answers for Ollama and Anthropic.

- [`web/`](web) serves the built web client on one origin and calls the servers on others, as a lab would.
- [`desktop/`](desktop) starts the Electron client from `client/desktop`.
- [`support/`](support) starts and stops the servers, stores, and clients.

The landing page has its own browser tests in [`frontend/user-platform/e2e`](../frontend/user-platform/e2e).

## Run them

Build both clients, and install the backend's [development requirements](../backend/requirements-dev.txt):

```sh
(cd frontend/user-platform && npm ci && npm run build)
(cd client/desktop && npm ci && npm run build)
cd e2e
npm ci
npx playwright install chromium
```

Then choose where the data goes.

**With PostgreSQL and Redis Stack, as in CI.** Start one PostgreSQL and two Redis Stack containers:

```sh
docker run -d --rm --name e2e-pg -e POSTGRES_PASSWORD=test -p 55432:5432 postgres:16-alpine
docker run -d --rm --name e2e-redis-1 -p 56379:6379 redis/redis-stack-server:latest
docker run -d --rm --name e2e-redis-2 -p 56380:6379 redis/redis-stack-server:latest
export E2E_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/postgres
export E2E_REDIS_URLS=redis://127.0.0.1:56379,redis://127.0.0.1:56380
npm test
```

The tests drop and create the databases `baskr_e2e_alpha` and `baskr_e2e_beta`. Only use throwaway stores.

**Without Docker.** Set `E2E_PG_BIN` to a folder that has `initdb` and `pg_ctl`, such as `C:\Program Files\PostgreSQL\16\bin`, and run `npm test`. The tests create a temporary PostgreSQL cluster and remove it afterwards. In place of Redis Stack they use [`redis_substitute.py`](support/redis_substitute.py), which only knows the few search commands that baskr sends. A pass this way says nothing about Redis Stack itself.

| Variable | Purpose |
| --- | --- |
| `E2E_PYTHON` | Python with the backend installed. The default is `backend/.venv`, then `python`. |
| `E2E_OUTPUT` | Folder for traces and server logs. Two runs at the same time need different ones. |

`npm run test:web` and `npm run test:desktop` run one client only. After a failure, open the report with `npx playwright show-report`. The server logs are in `test-results/`.

On Linux, run the desktop tests under `xvfb-run` if there is no display. They need a working Chromium sandbox, which [Ubuntu 24.04 and newer restrict](../installers/client/README.md#desktop-client).
