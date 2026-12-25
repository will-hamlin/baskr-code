# Failed-pair checkpoint — partial implementation

Set
CAPTURE_FAILED_PAIRS=true to save unresolved classifications and caught
finalization failures in a durable Postgres queue, keyed by paper/tenant. Repeated
failures increment an occurrence count rather than creating duplicate entries.
Paper payload and failure stage survive restarts; reads are tenant-filtered.
Capture is best-effort if the database itself remains unavailable.

**Checkpoint, not completed automatic recovery.** Investigation found finalization
updates screened/discarded/flagged counters, training logs, feed rows and vectors
in separate operations. Automatic replay after a partial write could double-count
metrics, and an acknowledgement failure could replay a completed discard. A
correct worker needs a transactional durable per-pair completion marker and
idempotent metrics before it can safely replay/acknowledge. That is the remaining
work; no automatic replay loop is enabled or claimed here. Queue entries may also
remain after a later successful ordinary re-screen; reconcile before replay.

No queue pruning (captured research payloads must not silently disappear).
Operational retention/export and a manual review interface remain follow-ups.
Tests cover opt-in capture failure isolation and actual Postgres durability,
deduplication and tenant scoping. Saved this bounded implementation and moved to
the next feature as requested.
