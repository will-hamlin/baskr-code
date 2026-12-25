# Resuming Stage-2 batches

Forward ingestion records the Anthropic batch ID before its first status poll. The classification_batches table stores the submission time, model, lifecycle status, opaque request mapping and a JSON snapshot of the paper, Stage-1 evidence, screening settings, corpus and corpus fingerprint. A completed transaction releases the payload.

The scheduler reconciles at startup. Every tick also checks outstanding jobs before source deduplication. Active papers retain their seen guard and the fetch cursor stays open. Ended batches use the original snapshot for bounded fallback and finalization. Dropped pairs increment tenant errors. Only papers with no successful flag or discard release their seen guard.

A conditional update claims the batch inside the same Postgres transaction as all flag, training, tenant-counter and dedup writes. Interruption rolls back the claim and writes together. Existing training-log upserts preserve feedback. Redis writes run after commit and remain best effort. An interruption after commit can lose working-layer updates.

Anthropic expires unfinished requests after 24 hours and provides results for 29 days from creation. Metadata can outlive the results. A missing batch or unavailable results after retention drop outstanding pairs. A still-processing job or repeated retrieval failure gets a one-hour grace period beyond expiry. Ended jobs can be recovered after a laptop has been offline longer than 25 hours. See the [provider documentation](https://platform.claude.com/docs/en/build-with-claude/batch-processing).

Provider creation and the first local database write cannot commit atomically. A crash between them can still orphan a remote job. Papers marked seen before submission share the original pre-submission crash window. Production continues to require one scheduler instance.
