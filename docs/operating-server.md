# Operating a shared server

## Start the shared service

Use one backend process with one worker and one replica. Each process starts its own ingestion and digest scheduler. Run the backend commands below from `backend/` with its requirements installed and the deployment environment loaded.

Set `ENV=production` and `AUTH_DISABLED=false`. Production refuses to boot with authentication disabled. The installer configures a local, single-user deployment. For shared hosting, supply a reachable `DATABASE_URL` for PostgreSQL (boot aborts without it), configure `DATABASE_SSL` for your database and point `REDIS_URL` at Redis Stack with Search. An API process can answer health checks while vector search or scheduling is unavailable.

Set `ANTHROPIC_API_KEY` for classification. The default embedding provider needs `OPENAI_API_KEY`. For Ollama use the provider, model and endpoint configuration in [Compose](../compose.yml). Set `CONTACT_EMAIL` for source requests. Set `CORS_ALLOWED_ORIGINS` to the comma-separated browser origins you serve and route the frontend's API requests to this backend.

## Issue credentials

Protected requests use a bearer token. An active workspace's token resolves to its tenant ID by SHA-256 hash. The optional static `API_AUTH_TOKEN` grants operator access to the default workspace. Keep operator credentials private.

```sh
python -m scripts.issue_tenant_token --id research --name Research --kind lab
```

Deliver the printed token privately. Reissuing for the same ID rotates it. Add `--operator` to grant or `--no-operator` to remove the role. Otherwise rotation preserves the role. Operators control global settings and manual ingestion and can inspect global metrics, readiness and monitoring, and run provider tests. Ordinary workspaces can manage their own research context and source interests.

## Invite researchers

```sh
python -m scripts.create_invite --count 1 --expires-days 30 --max-uses 1
python -m scripts.manage_invites
```

The defaults are one code, one use and 30 days. Send the code privately or append `#/invite/<code>` to your frontend address. The visitor enters a workspace name, redeems the code and saves the token. Each successful redemption creates a workspace. To revoke a code, use its numeric ID from the listing, for example `python -m scripts.manage_invites --revoke 3`. Expiry, revocation or exhaustion blocks further redemption. Existing workspaces retain access.

## Manage usage

Each workspace can store 50 context items and 50,000 characters by default. Daily UTC allowances are 5 backfills, 100 PDF pages, 100 classification pairs, 100 searches and 10 question refreshes. Classifications also have a 1,500-pair UTC calendar-month allowance. See the [quota variable table](feature-notes/invites-and-usage-limits.md) for deployment defaults.

```sh
python -m scripts.workspace_usage research
python -m scripts.workspace_usage research --set monthly_classifications --limit 3000
```

Overrides and usage persist in PostgreSQL. Capacity-limited requests return HTTP 429. Remove context to free storage capacity. Timed allowances reset at the next UTC day or month. Forward screening can defer papers until classification capacity returns. Researchers can inspect limits, usage and waiting papers at `GET /api/usage`.

Request throttling is separate. Keep `RATE_LIMIT_ENABLED=true`. Rejected bearer tokens are limited per client address (`RATE_LIMIT_FAILED_AUTH`, 30 per 5 minutes) before any database lookup. The configured default (`RATE_LIMIT_DEFAULT`) is 120/minute, manual ingestion (`RATE_LIMIT_INGEST`) 6/hour and expensive operations (`RATE_LIMIT_EXPENSIVE`) 20/minute. Authenticated requests share a bucket by workspace, including after token rotation. Public requests use client IP. Verification email also has workspace and recipient caps. Invite redemption allows five requests per minute per IP.

## Deliver email digests

Set `DIGEST_SMTP_HOST`, `DIGEST_EMAIL_FROM` and `DIGEST_PUBLIC_BASE_URL` (the public HTTPS origin serving the workspace and API). Set `DIGEST_SMTP_TLS` to `ssl` (default port 465) or `starttls` (587). Override with `DIGEST_SMTP_PORT`. Configure `DIGEST_SMTP_USER` and `DIGEST_SMTP_PASSWORD` together when authentication is required. Restart the backend. The researcher must verify their address and enable scheduled delivery. See [digest settings and delivery](feature-notes/digests.md).

## Research data and retention

Publish the privacy notice and terms at `PRIVACY_URL` and `TERMS_URL`. Set `OPERATOR_NAME` and `OPERATOR_CONTACT` so researchers know who handles their data. Set `SOURCE_URL`, `APP_VERSION` and `BUILD_COMMIT` for the deployed revision. Inspect the public metadata at `GET /api/workspace/instance`. Hosted research submission requires workspace disclosure acknowledgement (HTTP 428 until acknowledged).

The authenticated ZIP export includes context, historical prompt corpora, feedback, feed and library records, preferences and usage. Download it before deletion. Confirming the exact workspace name revokes access. Startup resumes interrupted erasures. The purge removes workspace rows and search vectors. With `ERASE_TRAINING_DATA_ON_DELETE=true` (default), it also removes training outcomes. Setting it to false retains anonymous label, similarity and model only. Corpus snapshots referenced by another workspace survive. Backups, provider copies, external logs and delivered email follow separate retention policies. See the [data inventory](feature-notes/workspace-data.md).

## Request limits

The backend checks declared and streamed body size. Oversize requests return HTTP 413. `REQUEST_MAX_BYTES` defaults to 1 MiB. PDF intake allows `PDF_MAX_BYTES` (default 20 MiB) plus 65,536 bytes for multipart framing. Library preview and import allow 1,000,000 plus 65,536 bytes.

## Before you open to users

- Inspect the disclosure from a new workspace, open both policy links and verify the displayed operator and source revision.
- Test export and deletion with a disposable workspace. Check the configured training retention choice against the notice.
- Confirm proxy access logs omit query strings on digest confirmation and unsubscribe requests.

- Confirm operator readiness, Redis Search availability and a single running scheduler. Check that ordinary tokens receive 403 on global settings.
- Test a single-use invite and inspect usage from its new workspace. Verify digest confirmation and unsubscribe links through your mail relay if offering email.
- Take a PostgreSQL dump and test restoring it into a separate database. Adapt the [Compose backup commands](install.md) to your database and keep secrets separately.
- Run the lockdown probe against your intended backend, substituting its HTTPS origin below. It checks health, auth, production surfaces and CORS. The optional `--check-rate-limit` probe requires `--token` and consumes search budget.

```sh
python -m scripts.check_prod_lockdown --url "https://<your-backend>"
```
Upstream proxies must redact query strings for /api/digests/confirm and /api/digests/unsubscribe from access logs. These links contain bearer credentials.

### Client addresses behind an ingress

The bundled nginx overwrites forwarding headers with its TCP peer address. Uvicorn trusts nginx on loopback in the shared network namespace. For an additional ingress, configure nginx real_ip_header X-Forwarded-For and set_real_ip_from for only the trusted ingress addresses or CIDRs. Configure the ingress to overwrite incoming client forwarding headers. For multiple trusted hops, configure real_ip_recursive on and list each trusted hop. Keep the backend bound to loopback.
