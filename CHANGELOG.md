# Changelog

## 0.2.0 (unreleased)

baskr is now a server that you install once and clients that connect to it.

### Added

- A standalone server stack, `compose.server.yml`, with PostgreSQL, Redis Stack, optional local Ollama, and optional automatic HTTPS through Caddy.
- A server installer for Windows, macOS, and Linux with a five-step Setup Wizard, terminal prompts (`--cli`), and unattended setup (`--non-interactive`).
- An Electron desktop client for Windows, macOS, and Linux, a local web client launcher, and a workflow that builds `.exe`, `.dmg`, `.AppImage`, and `.deb` installers for every version tag.
- A connect screen that tests a server before sign-in, saves several servers, and switches between them.
- `baskr://connect` links that fill in the server address and invite code.
- Public server discovery at `GET /api/server/info`, with protocol version 1.
- Operators create, list, and revoke invites on the Team & access page, with a connection link for each.
- End-to-end tests that run both clients against real servers, and a smoke test that installs a real server, in CI.
- Setup guides with screenshots for the server, the clients, and connecting them.

### Removed

- The hosted service. The web client no longer defaults to a central server, and the public site is a static page. In development, `/api` goes to `http://127.0.0.1:8000` unless `BACKEND_ORIGIN` is set.

### Changed

- The landing page is shorter. It explains how baskr works, how to set it up, and links to GitHub and the guides.
- The landing page, README, and installation guide lead with the server and client installers. `setup.sh` and `setup.cmd` still run everything on one computer.
- API requests from the browser and the desktop client share one transport, and each stays pinned to the server and session it started in.

### Fixed

- The desktop client no longer stops behind an error dialog when a page opens a link that is not a web address.
- Monitoring status finds the search indexes of a server that uses local embeddings. It used to report that they needed a rebuild.

### Security

- The desktop client encrypts access tokens with the system keychain and binds each to its server and origin. Without a keychain, tokens stay in memory only.
- Desktop API requests run in the main process, reach `/api/` paths only, and never follow a redirect to another origin. Browser API requests refuse redirects and omit credentials.
- Tokens and invite codes typed for one server are cleared when another server is chosen.
- A server without sign-in answers loopback hosts only, blocks writes from unlisted origins, turns off invites, and refuses to start with a web client origin that is not loopback.
- Server and web client addresses must be plain origins. Wildcard CORS origins are rejected.
- The Setup Wizard listens on 127.0.0.1, requires a launch code for every request, and clears credentials 10 minutes after an installation.
- The installer saves the operator token and first invite in one transaction, and refuses to run without sign-in on Docker Engine older than 28.0.0.
- Caddy has its own network and a fixed address. The server trusts forwarded client addresses from that address only.
- `setup.sh` and `setup.cmd` now need Docker Engine 28.0.0 or newer, because that setup has no sign-in and older versions can expose its port to other devices.

## 0.1.0 (unreleased)

### Added

- Public landing page, invite redemption, and guided first-session screening.
- Feed reasons and matched context, workspace relevance feedback, and saved-paper export.
- Workspace source criteria, setup diagnostics, and verified daily or weekly email digests.
- Workspace disclosure acknowledgement, ZIP export, and resumable erasure with configurable training retention.

### Changed

- The frontend defaults to the hosted service. The Docker installer runs local Ollama embeddings and opens a single-user workspace.
- Screening persists in-flight classification batches for reconciliation after restart. Setup diagnostics show pending classifications.
- Stable paper identity preserves feedback across screening runs.
- Paper search recovers after Redis loss.
- New visitors see the landing page when the backend is unreachable. Empty searches skip the server request.
- The identity backfill at first boot commits in pages, so an interrupted upgrade resumes.

### Security

- Operator permissions guard shared controls. Production startup rejects disabled authentication.
- Invite expiry, revocation, and workspace token rotation support controlled onboarding.
- Durable workspace quotas bound stored context and metered requests.
- Rate limits are keyed by workspace. Rejected bearer tokens are limited per client address. Verification mail is capped per workspace and recipient.
- Request bodies are capped before parsing. Library import parses in linear time with limits while reading.
- Metadata-supplied PDF downloads reach public destinations only, checked at connection time and on every redirect.
- Links built from paper metadata and operator settings allow http and https only.
- The workspace erasure lock is taken only around authenticated writes, with a bounded wait.
- Source failures log no API keys or search terms. Digest confirmation and unsubscribe tokens stay out of access logs.
- Classifier output must carry one of the four labels and a bounded, non-empty reason. Duplicate batch result ids are discarded and retried.
- The bundled nginx forwards the client address it observed and sends anti-framing, no-sniff, and no-referrer headers.

### Release engineering

- Backend dependencies install from a hash-pinned lock in the image and in CI, on the same Python version, with a vulnerability audit.
- Linux installer smoke coverage, HTTP acceptance tests with PostgreSQL and Redis Stack, and an in-place upgrade test from the previous schema.
- Playwright exercises the landing page and installed workspace in Chromium.
- A scanned single-commit public snapshot.
