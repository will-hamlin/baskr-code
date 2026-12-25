# Tenant offboarding and parent constraints

Offboarding deactivates a
tenant and clears its token hash while retaining context, archive and training
data. Active context alone enters new shared screening/index snapshots. Token
lookup rejects inactive rows; ordinary token rotation cannot reactivate them.
Default tenant is protected because it anchors migration and dev/static auth.

Operator CLI: `python -m scripts.offboard_tenant TENANT` previews row counts;
`--apply` performs deactivation. **Stop the scheduler first and restart it after
the command**, so no already-running tick/backfill can finish using an old
snapshot and the vector index rebuild excludes inactive context. This is an
operator workflow, not a destructive tenant-delete API or a data-erasure feature.
No tenant was offboarded in this run.

Eight tenant-owned tables get idempotent foreign keys with ON DELETE RESTRICT.
NOT VALID enforces new writes immediately without deleting or blocking boot on
legacy orphan rows. Inspect legacy orphans before `VALIDATE CONSTRAINT`; full
historical validation is deliberately not silently claimed. Tests create real
tenant parents and cover orphan rejection, deletion restriction, retained data,
token revocation, schema restart and token-rotation refusal.

For permanent erasure use the Account page or the operator CLI with `--erase`. See [Workspace data](workspace-data.md) for training retention, concurrency, and backup boundaries.
