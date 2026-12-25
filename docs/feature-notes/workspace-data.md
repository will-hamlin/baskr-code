# Workspace data on a hosted instance

| PostgreSQL records | Contents and use |
| --- | --- |
| tenants | Workspace name, kind, status, operator privilege and bearer-token digest. The token digest is credential material. |
| context_items, context_evidence | Submitted research text, generated questions and human attributions with paper excerpts and explanations. |
| tenant_source_criteria, tenant_settings | Workspace monitoring searches and screening preferences. Missing preferences inherit global settings. |
| flagged_papers, archive_papers | Per-workspace copies of paper metadata, assessments, matched context, review and save state. A paper ID can belong to multiple workspaces. |
| paper_notes, relevance_feedback | Research notes and human assessments. |
| training_log, training_corpora | Classification history including discards, feedback, reasons and a hash referencing the exact rendered prompt corpus. Snapshots can outlive edited or deleted context items. Identical corpora share a content hash. |
| screening_retry_queue, backfill_seen, backfill_runs | Failed paper/workspace pairs, retrospective deduplication claims and serialized run reports. |
| classification_batches | Shared provider job checkpoint. The payload contains the tick snapshot (including corpora), paper evidence and the opaque request-to-workspace mapping. Even a workspace absent from the mapping can occur in the tick snapshot. |
| digest_settings, digest_windows | Recipient and consent preferences, scheduling timezone, delivery attempt, status and errors. |
| workspace_usage, quota_deferred | Daily quota counters and papers queued until the next quota window. Workspace-specific quota overrides live on tenants. |
| workspace_invites | Operator-created invitations and redemption totals. These global records have no recipient workspace linkage. |
| tenant_metrics | Durable per-workspace usage counters. |
| settings, seen_dois | Shared defaults and global paper deduplication keys. |

Redis Stack holds context vectors under baskr:ctxvec and per-paper/workspace vectors under baskr:papervec, indexed by baskr:idx:context and baskr:idx:papers. Both indexes span workspaces. Content-addressed embedding cache entries hold derived vectors with a configurable expiry (default seven days). Redis also holds aggregate counters by label/source and the shared last-run time. The browser keeps the bearer token in session storage or, if the user chooses to remember it, local storage. Onboarding flags use local storage. SlowAPI uses the authenticated workspace ID or client IP for rate-limit buckets. The workspace-specific Redis hash baskr:diagnostics:tenant:{id} holds last-tick counts and time. Export includes these counters and erasure deletes the hash. Redis also holds service diagnostics and provider-test cooldown keys. The scheduler holds per-source query watermarks in process memory.

The configured embedding provider (OpenAI or loopback Ollama) processes submitted text and paper/search text. Anthropic receives paper information and rendered research context for classification, including batch requests and synchronous recovery. Generated questions also send the workspace corpus to Anthropic. The classifier prompt cache includes the corpus. Provider-side retention is independent of the local database. PDF intake parses the document temporarily and sends extracted text for candidate generation. Abstract recovery can download publisher PDFs and send extracted text for summarization. Extracted context or abstract metadata may persist. Current intake creates no retained PDF or thumbnail. Historical installations may have legacy files.

Backfill sends context-derived search terms to OpenAlex. Configured source filters can reach the corresponding scholarly source. SMTP delivery sends the recipient and rendered digest to the configured mail provider. Runtime logs can record tenant, paper, context and batch identifiers and exception details. Infrastructure logs, backups, submitted provider jobs and already delivered mail have separate operator/provider retention lifecycles.

## User-requested erasure

The default ERASE_TRAINING_DATA_ON_DELETE=true deletes training outcomes and corpus snapshots. With false, the server first copies just the label, similarity and model to anonymous_training_outcomes. Both modes delete free-text reasons, corpus links, feedback and workspace-linked training rows. Identical rendered snapshots still referenced by a surviving workspace transfer to that workspace.

Submitting the exact workspace name revokes its token and commits an inactive, pending-erasure marker. The purge takes an exclusive PostgreSQL advisory lock that drains workspace writes, scheduled ticks and digest jobs. HTTP writers acquire the shared lock inside the authenticated handler, after input parsing and rate limiting, then check tenant activity. Background jobs acquire their own shared lock and repeat the check. Ordinary reads and response delivery hold no lock. Multi-tenant ticks use the same global key so a purge waits for any existing tick. Fence pool checkout and lock acquisition share a five-second deadline. HTTP lock contention returns 503 and interrupted purges retain the pending marker. Redis removal precedes transactional database cleanup. Startup resumes pending erasures before starting either scheduler. A deleted default workspace retains an inactive migration-anchor row to disable static-token and local bypass access.

Operators can preview erasure with python -m scripts.offboard_tenant TENANT --erase --dry-run and carry it out with --erase --apply. Without --erase the command retains its previous suspension behavior.

The shared embedding cache expires independently. The global deduplication guard, aggregate metrics, surviving workspaces and their paper metadata stay intact. Previously dispatched provider jobs, delivered email, external logs and backup copies are outside this purge.

The public instance endpoint exposes configured policy links, operator contact, embedding provider and classifier model. Set PRIVACY_URL and TERMS_URL to published documents, OPERATOR_NAME and OPERATOR_CONTACT to the server operator, and SOURCE_URL, APP_VERSION and BUILD_COMMIT to the deployed source and revision.
