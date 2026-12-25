# Architecture

baskr is a server and a set of clients. The server fetches, screens, and stores papers. Clients hold no research data of their own: they save a list of servers and an access token for each.

```text
Academic sources ──> baskr Server (Docker) <──> baskr Clients
PubMed, arXiv,       FastAPI and scheduler      Desktop app: Windows, macOS, and Linux
bioRxiv, medRxiv,    PostgreSQL, Redis Stack    Web client: any browser
and OpenAlex         Ollama or OpenAI, Claude
```

## Server

The scheduler polls academic sources, deduplicates papers, and embeds them once across workspaces. Vector similarity selects candidate workspace contexts. Anthropic classifies those pairs. Workspace settings determine which assessments enter the feed. Feedback attaches to a stable workspace paper identity across re-screening.

[FastAPI](../backend/app/main.py) serves the API. Bearer credentials resolve to a workspace. Shared ingestion reads multiple workspaces, while user reads and writes are scoped to the authenticated tenant. [Workspace data handling](../backend/app/workspace_data.py) implements disclosure, export, and erasure.

PostgreSQL holds research context, paper assessments, feedback, settings, and pending work. Redis Stack serves vector searches and caches embeddings. The paper index can be reconstructed from PostgreSQL after Redis loss.

Run one server per database, because the scheduler is in-process.

## Protocol

`GET /api/server/info` is public and describes a server before sign-in: its name, version, sign-in mode, AI providers, and operator details. It returns only what the operator publishes. `protocol_version` is `1` there and in `/api/health`. For an older server without this endpoint, the client falls back to `/api/workspace/instance`.

`baskr://connect?server=<origin>&invite=<code>` carries a server address and an optional invite. The web client accepts the same query at `#/connect`. A link only fills in the connect screen. Nothing is sent until the person continues.

Operators create, list, and revoke invites through `/api/operator/invites`. New invites include a connection link when `PUBLIC_SERVER_URL` is set.

## Clients

Both clients are the same [React app](../frontend/user-platform). All API calls go through `apiFetch` in [clientConfig.ts](../frontend/user-platform/src/clientConfig.ts), which picks the transport:

| | Web client | [Desktop app](../client/desktop) |
| --- | --- | --- |
| Request path | The browser calls the server directly. | The page asks Electron's main process over IPC, and the main process calls the server. |
| CORS | The server must list the client's origin in `CORS_ALLOWED_ORIGINS`. | Not involved. |
| Redirects | Refused for API calls. | Followed only within the same origin and under `/api/`. |
| Tokens | Web storage, one entry per server. Cleared with the tab unless the person stays signed in. | Encrypted with Electron `safeStorage`. Kept in memory only if the system has no keychain. |

Each desktop token is sealed with its server ID and origin, and a lookup that does not match both returns nothing. Requests that span several steps stay pinned to the server and session they started in, so a late reply cannot affect another server.

## Server network

The [server stack](../compose.server.yml) uses two Docker networks:

- `baskr-net` connects the server to PostgreSQL, Redis, and Ollama. None of those publish a port.
- `baskr-proxy` (172.31.240.0/28) connects the server to the optional Caddy container, which has the fixed address `172.31.240.10`. The server accepts forwarded client addresses from that address only, and Caddy cannot reach the data stores.

The server port is published on 127.0.0.1 unless the operator chooses LAN mode.

## Open mode

`AUTH_DISABLED=true` runs the server without sign-in, for one person on one computer. Because any web page in that person's browser could try to reach it, the server:

- refuses to start with `ENV=production`, with an allowed origin that is not loopback, or with an origin regex;
- answers only requests addressed to `localhost`, `127.0.0.1`, or `[::1]`, which blocks DNS rebinding;
- rejects writes from origins that are not listed;
- turns off invites.

The server installer also requires Docker Engine 28.0.0 or newer for this mode, because older versions can expose a loopback port to the local network.

The [single-computer stack](../compose.yml) that `setup.sh` and `setup.cmd` start always runs in open mode.

## Tests

Run `python -m pytest -q -m "not integration"` from backend for [unit tests](../backend/tests). The [HTTP acceptance suite](../backend/tests/test_http_acceptance.py) requires disposable PostgreSQL and Redis Stack. The [server installer](../installers/server/README.md#tests) and the [desktop app](../client/desktop/src/desktop.test.ts) have their own tests. The [end-to-end tests](../e2e/README.md) run the web and desktop clients against two real servers. Follow the [contributor guide](../CONTRIBUTING.md) for setup and frontend tests.
