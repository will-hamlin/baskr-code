# Workspace invites and usage limits

From the backend environment, create five single-use invitations valid for 30 days.

~~~sh
python -m scripts.create_invite --count 5 --note pilot --expires-days 30
python -m scripts.manage_invites
python -m scripts.manage_invites --revoke 3
~~~

Send the printed code privately, or append `#/invite/<code>` to the frontend URL. To allow a cohort to use one code, pass `--max-uses N`. Each redemption creates a separate workspace, even when names match. PostgreSQL increments uses and inserts the tenant in one transaction. Revocation prevents future redemptions. Existing workspaces retain their credentials.

The recipient copies the token and confirms saving it. Closing the tab ends the default browser session. Keeping the session on the device stores the credential in local storage. The account menu offers token rotation. Rotating signs out other clients using the previous token. The database stores SHA-256 hashes of invite codes and access tokens.

## Hosted limits

| Environment variable | Default | Unit |
|---|---:|---|
| QUOTA_CONTEXT_ITEMS | 50 | Current items, including generated questions |
| QUOTA_CONTEXT_CHARS | 50000 | Total stored Unicode characters |
| QUOTA_BACKFILL_RUNS | 5 | Runs per UTC day |
| QUOTA_PDF_PAGES | 100 | Uploaded pages per UTC day |
| QUOTA_CLASSIFICATIONS | 100 | Paper/workspace pairs per UTC day |
| QUOTA_MONTHLY_CLASSIFICATIONS | 1500 | Pairs per UTC calendar month |
| QUOTA_SEARCHES | 100 | Search requests per UTC day |
| QUOTA_QUESTION_REFRESHES | 10 | Question-generation runs per UTC day |

These pilot defaults allow a researcher to import a small reading list and screen bursts of matches. The monthly allowance averages about 50 matches per day. Corpus capacity bounds prompt size. Reservations count attempted work even if the provider fails. Classifications count logical decisions, including the existing bounded retry policy within a decision. Source polling, shared paper embeddings and shared abstract recovery remain deployment costs. Existing per-run backfill caps and per-token HTTP rate limits still apply. AUTH_DISABLED bypasses quota enforcement.

~~~sh
python -m scripts.workspace_usage lab-a
python -m scripts.workspace_usage lab-a --set monthly_classifications --limit 3000
~~~

Inspect the current workspace at `GET /api/usage` or in the account menu. Context additions, profile memory, generated questions and library imports share the same database capacity checks. Reducing corpus size frees capacity. Automatic and manual backfills use the same run allowance and share classification capacity with forward screening.

When a workspace reaches its classification allowance, the scheduler saves each over-limit match in `quota_deferred` before submitting eligible pairs. A global seen key cannot represent one workspace waiting while another has finished. Deferring the pair lets the other workspace finish immediately. Later ticks revisit up to 50 waiting papers per workspace with capacity, using its current corpus. Errors retain the waiting pair. Existing partial-failure handling applies to admitted batch pairs. Daily usage is stored in `workspace_usage`, per-workspace overrides in `tenants.quota_overrides`, and invite state in `workspace_invites`.
