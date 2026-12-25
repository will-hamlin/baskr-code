"""
Unified storage facade — the single entry point the rest of the app should use.

baskr keeps state in two stores with different durability guarantees:

  - Postgres (``db``)          — the durable system of record. Loses nothing on
                                 restart or a Redis wipe. Backs user data:
                                 settings, research context, the flagged review
                                 feed, the saved archive, and the dedup guard.

  - Redis (``redis_client``)   — the rebuildable working layer. Safe to wipe;
                                 everything here is derived and reconstructable.
                                 Backs the embedding cache, live metrics
                                 counters, last-run marker, and (via
                                 ``vector_store``) the search indexes.

Callers import THIS module and ask for what they need — ``store.get_settings()``,
``store.save_flagged(...)``, ``store.incr_metric(...)`` — without caring which
database answers. The routing table below is the *only* place that knows the
mapping, so moving an entity between stores later is a one-file change here.

    from ..storage import store
    await store.get_settings()      # -> Postgres (durable)
    await store.incr_metric("...")  # -> Redis (working)

Lifecycle (``startup`` / ``shutdown`` / ``ping_*``) coordinates both stores.
"""

from __future__ import annotations

import logging

from . import db, workspace_db
from . import redis_client as rc

logger = logging.getLogger("baskr.store")
enqueue_failed_pair = db.enqueue_failed_pair
list_failed_pairs = db.list_failed_pairs


# ====================================================================
# Routing table
#
# Durable entities resolve to Postgres (``db``); working/derived entities
# resolve to Redis (``rc``). These are re-exports, not wrappers: ``store.X`` is
# literally the underlying function, so test injection (``db.set_pool`` /
# ``rc.set_redis``) works transparently through the facade.
# ====================================================================

# --- Durable: settings (Postgres) -----------------------------------------
# get_settings/put_settings are the GLOBAL pipeline knobs (one sentinel row).
# Per-tenant screening prefs are get_tenant_settings/put_tenant_settings below.
get_settings = db.get_settings
put_settings = db.put_settings

# --- Durable: tenants (Postgres) -------------------------------------------
# A tenant is a lab or a subscription topic — rows, not deployments. Every
# tenant-scoped entity below carries its tenant_id.
create_tenant = db.create_tenant
get_tenant = db.get_tenant
get_tenant_by_token = db.get_tenant_by_token
list_tenants = db.list_tenants
deactivate_tenant = db.deactivate_tenant

# --- Durable: per-tenant settings (Postgres) -------------------------------
# get_tenant_settings returns None for an unconfigured tenant — such tenants
# inherit the global Settings screening values (see screener.TickContext).
get_tenant_settings = db.get_tenant_settings
put_tenant_settings = db.put_tenant_settings
list_tenant_settings = db.list_tenant_settings

# --- Durable: per-tenant pipeline counters (Postgres) -----------------------
# Deliberately durable (unlike the global Redis metrics): per-tenant COGS
# tracking must survive restarts and Redis wipes.
incr_tenant_metric = db.incr_tenant_metric
get_tenant_metrics = db.get_tenant_metrics

# --- Durable: research context (Postgres) ----------------------------------
add_context = db.add_context
list_context = db.list_context
# Cross-tenant read used ONLY to rebuild the shared context vector index (each
# item's tenant_id becomes its TAG). API reads must stay on list_context.
list_all_context = db.list_all_context
get_context = db.get_context
delete_context = db.delete_context
delete_auto_context = db.delete_auto_context

# --- Durable: flagged review feed (Postgres) -------------------------------
save_flagged = db.save_flagged
get_flagged = db.get_flagged
list_flagged = db.list_flagged
count_flagged = db.count_flagged
mark_reviewed = db.mark_reviewed
dismiss_flagged = db.dismiss_flagged

# --- Durable: flywheel training data (Postgres) ------------------------------
# Every Stage-2 classification (flags AND rule-discards) plus user feedback.
# Never pruned — the accumulating dataset for the local fine-tuned classifier.
ensure_corpus_snapshot = db.ensure_corpus_snapshot
prior_classification = db.prior_classification
log_classification = db.log_classification
set_training_feedback = db.set_training_feedback
count_training_log = db.count_training_log
get_tenant_activity = db.get_tenant_activity

# --- Durable: saved archive (Postgres) -------------------------------------
save_to_archive = db.save_to_archive
get_archived = db.get_archived
list_archive = db.list_archive
search_paper_ids = db.search_paper_ids


async def existing_hashes(keys: list[str]):
    async with rc.get_redis().pipeline(transaction=False) as pipe:
        for key in keys:
            pipe.exists(key)
        return await pipe.execute()


# --- Durable: dedup guard (Postgres) ---------------------------------------
is_seen = db.is_seen
mark_seen = db.mark_seen
unmark_seen = db.unmark_seen
count_seen = db.count_seen

# --- Durable: backfill guard (Postgres) --------------------------------------
# PER-TENANT claims: backfill screens against one tenant's context, so it must
# never write the global seen_dois guard (see backfill_seen in schema.sql).
mark_backfill_seen = db.mark_backfill_seen
unmark_backfill_seen = db.unmark_backfill_seen

# --- Durable: housekeeping (Postgres) ---------------------------------------
# End-of-tick pruning (scalability-hardening step 2): age out both guards,
# ring-buffer each tenant's flagged feed. The archive is never pruned.
prune_seen = db.prune_seen
prune_flagged = db.prune_flagged
delete_flagged = db.delete_flagged
prune_backfill_seen = db.prune_backfill_seen

# --- Working: embedding cache (Redis) --------------------------------------
get_cached_embedding = rc.get_cached_embedding
set_cached_embedding = rc.set_cached_embedding

# --- Working: metrics counters (Redis) -------------------------------------
get_metrics = rc.get_metrics
incr_metric = rc.incr_metric
set_metric = rc.set_metric
incr_label = rc.incr_label
incr_source = rc.incr_source

# --- Working: last-run marker (Redis) --------------------------------------
get_last_run = rc.get_last_run
set_last_run = rc.set_last_run


# ====================================================================
# Lifecycle — coordinate both stores at boot / shutdown
# ====================================================================


async def startup() -> None:
    """Initialize storage at boot.

    The durable store is a HARD REQUIREMENT: if ``DATABASE_URL`` is unset or
    Postgres is unreachable, ``db.init_db()`` raises and boot aborts. This is
    deliberate — the system of record must be present before we accept traffic,
    so we never silently run in a mode where user data isn't being persisted.

    Redis is *not* initialized here; the redis client connects lazily on first
    use and self-heals, and the working layer degrading is survivable.
    """
    await db.init_db()
    logger.info("durable store ready")


async def shutdown() -> None:
    """Close both connection pools. Best-effort; never raises."""
    try:
        await workspace_db.close_fence_pool()
        await db.close_pool()
    except Exception:  # noqa: BLE001 — shutdown must not raise
        logger.warning("durable pool close failed", exc_info=True)
    try:
        await rc.close_redis()
    except Exception:  # noqa: BLE001
        logger.warning("redis close failed", exc_info=True)


async def ping_durable() -> bool:
    """Liveness of the durable store (Postgres)."""
    return await db.ping()


async def ping_working() -> bool:
    """Liveness of the working store (Redis)."""
    return await rc.ping()

# Academic frontend mutations (tenant-scoped, durable).
remove_from_archive = db.remove_from_archive
get_paper_note = db.get_paper_note
put_paper_note = db.put_paper_note
update_context = db.update_context


list_digest_papers = db.list_digest_papers


import_library_context = db.import_library_context


export_archive = db.export_archive


put_context_evidence = db.put_context_evidence
list_context_evidence = db.list_context_evidence
delete_context_evidence = db.delete_context_evidence


put_relevance_feedback = db.put_relevance_feedback
get_relevance_feedback = db.get_relevance_feedback


restore_flagged = db.restore_flagged

get_backfill_run = db.get_backfill_run
put_backfill_run = db.put_backfill_run
record_batch = db.record_batch
pending_batches = db.pending_batches
finalize_batch = db.finalize_batch


async def write_diagnostic(key, fields):
    await rc.get_redis().hset("baskr:diagnostics:" + key, mapping=fields)


async def read_diagnostic(key):
    return await rc.get_redis().hgetall("baskr:diagnostics:" + key)


async def search_indexes():
    return await rc.get_redis().execute_command("FT._LIST")


async def index_size(name):
    return int((await rc.get_redis().ft(name).info())["num_docs"])


async def reserve_provider_test(provider):
    return await rc.get_redis().set("baskr:test:" + provider, "1", ex=60, nx=True)

feedback_quality = db.feedback_quality
get_source_criteria = db.get_source_criteria
put_source_criteria = db.put_source_criteria
active_source_criteria = db.active_source_criteria
reserve_digest_verification = db.reserve_digest_verification
digest_state = db.digest_state
save_digest_state = db.save_digest_state
digest_tenants = db.digest_tenants
claim_digest = db.claim_digest
finish_digest = db.finish_digest
last_digest = db.last_digest
workspace_export_rows = workspace_db.workspace_export_rows
disclosure_acknowledged = workspace_db.disclosure_acknowledged
acknowledge_disclosure = workspace_db.acknowledge_disclosure
FenceTimeout = workspace_db.FenceTimeout
work_fence = workspace_db.work_fence
begin_erasure = workspace_db.begin_erasure
workspace_writable = workspace_db.workspace_writable
pending_erasures = workspace_db.pending_erasures


async def finish_erasure(tenant_id):
    async with work_fence(exclusive=True):
        if not await erasure_requested(tenant_id):
            return
        await rc.purge_workspace_vectors(tenant_id)
        await workspace_db.purge_durable_workspace(tenant_id)
erasure_counts = workspace_db.erasure_counts
erasure_requested = workspace_db.erasure_requested

create_invite = db.create_invite
list_invites = db.list_invites
revoke_invite = db.revoke_invite
redeem_invite = db.redeem_invite
rotate_workspace_token = db.rotate_workspace_token

workspace_quota = db.workspace_quota
set_quota_override = db.set_quota_override
defer_workspace_paper = db.defer_workspace_paper
deferred_papers = db.deferred_papers
finish_deferred = db.finish_deferred

replace_auto_context = db.replace_auto_context
count_deferred = db.count_deferred
