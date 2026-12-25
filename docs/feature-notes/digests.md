# Daily and weekly digests

Open Notifications / Email digest. Save an address, request a confirmation email,
follow the one-hour link, refresh verification and enable delivery. Changing the
address clears consent. Unsubscribe links work without signing in and revoke
verification. Empty digests and scheduled delivery are off by default.

Set DIGEST_SMTP_HOST, DIGEST_SMTP_PORT, DIGEST_EMAIL_FROM and DIGEST_PUBLIC_BASE_URL
in the backend environment. The public URL must route both the workspace and
/api to this installation. Use HTTPS in hosted deployments. DIGEST_SMTP_TLS
selects ssl or starttls. Provide DIGEST_SMTP_USER and DIGEST_SMTP_PASSWORD
together if the relay requires login. Restart the single backend scheduler.
Configure the relay to sign outgoing mail with DKIM for mailbox one-click support.

The minute job handles the latest completed calendar window per workspace.
Windows start and end at the chosen local hour. Spring gaps move forward and
fall overlaps use the first occurrence. Offline windows before the latest
completed window are skipped. Only windows ending after opt-in are eligible.
Postgres stores revisioned consent and preferences in digest_settings. A unique
digest_windows row reserves each tenant and UTC window end before SMTP.
A crash after reservation leaves an uncertain result. SMTP errors and uncertain
attempts are never retried, since acceptance can precede a lost acknowledgement.

Authenticated /api/digests routes include GET/PUT preferences, POST verify,
GET next (partial upcoming window, HTML and text), POST test, and the legacy
GET preview?days=1 or 7. Public confirm and unsubscribe links carry scoped
tokens. Configure reverse proxies to omit query strings for these two URLs.
Email scanners may open the landing pages safely. Confirmation and unsubscribe
actions use POST. Only the verification token hash is stored. Test and verification sends
are rate limited. Results exclude dismissed papers and show at most 50 selected
matches. Research context in a preview or email is private to the workspace.

The operator CLI can export a preview or send Slack to a configured Slack
incoming webhook. Use the scheduler for automatic email.
