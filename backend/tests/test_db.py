"""
Durable-store (Postgres) tests.

Mirrors test_storage.py for the entities Postgres owns — settings, context, the
flagged feed, the archive, and the dedup guard. Requires a real Postgres via the
``durable_db`` fixture; skips automatically when TEST_DATABASE_URL
is unset or unreachable (there is no faithful in-memory Postgres fake).

The working layer (metrics, embedding cache, last-run) stays in Redis and is
covered by test_storage.py — not repeated here.
"""

import asyncio

import pytest
from datetime import timedelta

# db.py imports asyncpg at module load; skip the whole module (rather than error
# at collection) when the driver isn't installed. Must precede the `db` import.
pytest.importorskip("asyncpg")

from app.models import (
    DEFAULT_TENANT_ID,
    ContextItem,
    ContextType,
    FlaggedPaper,
    Label,
    Paper,
    Source,
    Tenant,
    TenantKind,
    TenantSettings,
)
from app.storage import db

pytestmark = pytest.mark.integration

T = DEFAULT_TENANT_ID


async def test_academic_persistence_and_ownership(durable_db):
    from app.models import ContextEvidence
    p = _flagged()
    p.matched_context = [ContextEvidence(id="c", type="question", text="Historical text", score=.8)]
    await db.save_flagged(p)
    await db.save_to_archive(T, p.id)
    archived = await db.get_archived(T, p.id)
    assert archived.saved_at is not None
    assert archived.matched_context[0].text == "Historical text"
    await db.put_paper_note(T, p.id, "My note")
    assert await db.get_paper_note(T, p.id) == "My note"
    assert await db.get_paper_note("other", p.id) == ""
    await db.remove_from_archive("other", p.id)
    assert await db.get_archived(T, p.id) is not None
    await db.remove_from_archive(T, p.id)
    assert await db.get_archived(T, p.id) is None
    assert await db.get_paper_note(T, p.id) == "My note"
    context = ContextItem(text="Old", tenant_id=T)
    await db.add_context(context)
    assert await db.update_context("other", context.id, "Bad", ContextType.NOTE) is None
    updated = await db.update_context(T, context.id, "New", ContextType.QUESTION)
    assert updated.id == context.id and updated.text == "New"
    assert (await db.get_flagged(T, p.id)).matched_context[0].text == "Historical text"


def _flagged(title="P", doi="10.1/x", label=Label.ANSWERS, tenant_id=T):
    p = Paper(title=title, source=Source.ARXIV, doi=doi, abstract="abstract text")
    return FlaggedPaper(
        **p.model_dump(),
        label=label,
        reason="relevant",
        tenant_id=tenant_id,
        keyword="a keyword",
        top_similarity=0.62,
    )


async def test_flagged_roundtrip_preserves_fields(durable_db):
    fp = _flagged()
    await db.save_flagged(fp)
    got = await db.get_flagged(T, fp.id)
    assert got is not None
    assert got.id == fp.id
    assert got.tenant_id == T
    assert got.title == "P"
    assert got.label is Label.ANSWERS
    assert got.source is Source.ARXIV
    assert got.reviewed is False
    assert got.keyword == "a keyword"
    assert got.top_similarity == pytest.approx(0.62)


async def test_flagged_top_similarity_defaults_to_none(durable_db):
    """Rows saved without an explicit top_similarity (pre-field data, or a
    caller that never set it) round-trip as None, not 0 — the frontend tells
    those apart from a real 0% match."""
    p = Paper(title="Q", source=Source.ARXIV, doi="10.1/none", abstract="x")
    fp = FlaggedPaper(**p.model_dump(), label=Label.ANSWERS, reason="r", tenant_id=T)
    await db.save_flagged(fp)
    got = await db.get_flagged(T, fp.id)
    assert got.top_similarity is None


async def test_seen_dois_dedup(durable_db):
    assert await db.mark_seen("10.1/abc") is True
    assert await db.mark_seen("10.1/abc") is False
    assert await db.is_seen("10.1/abc") is True
    assert await db.is_seen("10.1/other") is False
    await db.unmark_seen("10.1/abc")
    assert await db.is_seen("10.1/abc") is False


async def test_flagged_queue_newest_first(durable_db):
    a = _flagged(title="old", doi="10.1/a")
    b = _flagged(title="new", doi="10.1/b")
    a.flagged_at = a.flagged_at.replace(year=2020)
    await db.save_flagged(a)
    await db.save_flagged(b)
    feed = await db.list_flagged(T)
    assert [p.title for p in feed] == ["new", "old"]
    assert await db.count_flagged(T) == 2


async def test_flagged_pagination(durable_db):
    for i in range(5):
        await db.save_flagged(_flagged(title=f"p{i}", doi=f"10.1/{i}"))
    page = await db.list_flagged(T, offset=0, limit=2)
    assert len(page) == 2
    assert await db.count_flagged(T) == 5


async def test_mark_reviewed(durable_db):
    fp = _flagged()
    await db.save_flagged(fp)
    await db.mark_reviewed(T, fp.id, True)
    got = await db.get_flagged(T, fp.id)
    assert got is not None and got.reviewed is True


async def test_save_to_archive(durable_db):
    fp = _flagged()
    await db.save_flagged(fp)
    assert await db.save_to_archive(T, fp.id) is True
    archive = await db.list_archive(T)
    assert len(archive) == 1 and archive[0].id == fp.id


async def test_archive_missing_paper(durable_db):
    assert await db.save_to_archive(T, "nope") is False


async def test_context_crud(durable_db):
    item = ContextItem(text="we study protein folding", type=ContextType.QUESTION)
    await db.add_context(item)
    items = await db.list_context(T)
    assert len(items) == 1 and items[0].type is ContextType.QUESTION
    assert await db.get_context(T, item.id) is not None
    assert await db.delete_context(T, item.id) is True
    assert await db.list_context(T) == []


async def test_context_insertion_order(durable_db):
    first = ContextItem(text="first", type=ContextType.NOTE)
    second = ContextItem(text="second", type=ContextType.NOTE)
    await db.add_context(first)
    await db.add_context(second)
    items = await db.list_context(T)
    assert [c.text for c in items] == ["first", "second"]


async def test_settings_seed_and_update(durable_db):
    s = await db.get_settings()  # seeds from config on first access
    assert s.vector_threshold == 0.35
    s.vector_threshold = 0.5
    await db.put_settings(s)
    again = await db.get_settings()
    assert again.vector_threshold == 0.5


async def test_facade_routes_to_durable(durable_db):
    """The store facade must resolve durable entities to Postgres (db)."""
    from app.storage import store

    # Same underlying callables — the facade is a thin re-export, not a wrapper.
    assert store.save_flagged is db.save_flagged
    assert store.get_settings is db.get_settings
    assert store.mark_seen is db.mark_seen
    assert store.create_tenant is db.create_tenant
    assert store.get_tenant_settings is db.get_tenant_settings

    fp = _flagged()
    await store.save_flagged(fp)
    assert await db.get_flagged(T, fp.id) is not None


# ---------------------------------------------------------------------------
# Multi-tenancy (central processing model, Step 1)
# ---------------------------------------------------------------------------


async def test_tenant_crud(durable_db):
    lab = Tenant(id="lab-a", kind=TenantKind.LAB, name="Lab A")
    topic = Tenant(id="topic-x", kind=TenantKind.TOPIC, name="Topic X")
    await db.create_tenant(lab)
    await db.create_tenant(topic)

    got = await db.get_tenant("lab-a")
    assert got is not None and got.kind is TenantKind.LAB and got.name == "Lab A"

    ids = {t.id for t in await db.list_tenants()}
    # The schema seeds a 'default' tenant at init; both created tenants are present.
    assert {"lab-a", "topic-x"} <= ids


async def test_get_tenant_by_token(durable_db):
    # Several tenants without tokens (token_ref NULL) must coexist under the
    # partial-unique index; the one with a token resolves by it.
    await db.create_tenant(Tenant(id="lab-a", kind=TenantKind.LAB, name="Lab A"))
    await db.create_tenant(
        Tenant(id="lab-b", kind=TenantKind.LAB, name="Lab B", token_ref="hash-b")
    )
    got = await db.get_tenant_by_token("hash-b")
    assert got is not None and got.id == "lab-b"
    assert await db.get_tenant_by_token("no-such-hash") is None


async def test_same_paper_flagged_independently_per_tenant(durable_db):
    """The same fetched paper (same id) flags as two independent rows — one per
    tenant — with its own label. This is the core Step 1 guarantee."""
    paper = Paper(title="shared", source=Source.ARXIV, doi="10.1/shared")
    for_a = FlaggedPaper(
        **paper.model_dump(), label=Label.ANSWERS, reason="a", tenant_id="lab-a"
    )
    for_b = FlaggedPaper(
        **paper.model_dump(), label=Label.CONTRADICTS, reason="b", tenant_id="lab-b"
    )
    await db.save_flagged(for_a)
    await db.save_flagged(for_b)

    a = await db.get_flagged("lab-a", paper.id)
    b = await db.get_flagged("lab-b", paper.id)
    assert a is not None and a.label is Label.ANSWERS
    assert b is not None and b.label is Label.CONTRADICTS
    # Each tenant sees exactly its own single row — no cross-tenant leakage.
    assert await db.count_flagged("lab-a") == 1
    assert await db.count_flagged("lab-b") == 1


async def test_context_is_scoped_by_tenant(durable_db):
    await db.add_context(ContextItem(text="a-only", tenant_id="lab-a"))
    await db.add_context(ContextItem(text="b-only", tenant_id="lab-b"))

    a_items = await db.list_context("lab-a")
    assert [c.text for c in a_items] == ["a-only"]
    # A tenant cannot read another tenant's item even by id.
    b_item_id = (await db.list_context("lab-b"))[0].id
    assert await db.get_context("lab-a", b_item_id) is None
    assert await db.delete_context("lab-a", b_item_id) is False


async def test_dismiss_excludes_from_feed_by_default(durable_db):
    fp = _flagged()
    await db.save_flagged(fp)
    assert await db.dismiss_flagged(T, fp.id) is True
    assert await db.dismiss_flagged(T, "nope") is False

    assert await db.list_flagged(T) == []
    assert await db.count_flagged(T) == 0
    # Still reachable when explicitly asked for (and by direct get).
    assert len(await db.list_flagged(T, include_dismissed=True)) == 1
    assert await db.count_flagged(T, include_dismissed=True) == 1
    got = await db.get_flagged(T, fp.id)
    assert got is not None and got.dismissed is True


async def test_training_log_upsert_preserves_feedback(durable_db):
    p = Paper(title="T", source=Source.ARXIV, doi="10.1/t", abstract="a")
    await db.log_classification(
        p, T, Label.ANSWERS, "r1",
        discarded=False, top_similarity=0.8, corpus_hash="h1", model="m",
    )
    assert await db.set_training_feedback(T, p.id, "dismissed") is True

    # A re-screen updates the classification but must NOT erase the feedback.
    await db.log_classification(
        p, T, Label.EXTENDS, "r2",
        discarded=False, top_similarity=0.9, corpus_hash="h2", model="m",
    )
    row = await durable_db.fetchrow(
        "SELECT label, reason, feedback FROM training_log "
        "WHERE paper_id = $1 AND tenant_id = $2", p.id, T,
    )
    assert row["label"] == "EXTENDS" and row["reason"] == "r2"
    assert row["feedback"] == "dismissed"

    # Discards are logged too — they're training data.
    p2 = Paper(title="T2", source=Source.ARXIV, doi="10.1/t2", abstract="a")
    await db.log_classification(
        p2, "lab-b", Label.BACKGROUND, "bg",
        discarded=True, top_similarity=0.4, corpus_hash="h1", model="m",
    )
    assert await db.count_training_log() == 2
    assert await db.count_training_log("lab-b") == 1
    # Feedback on a pair with no log row is non-fatal (False).
    assert await db.set_training_feedback(T, "unknown", "saved") is False


async def test_corpus_snapshot_write_once(durable_db):
    await db.ensure_corpus_snapshot("hash-1", "lab-a", "- (note) original")
    await db.ensure_corpus_snapshot("hash-1", "lab-a", "- (note) SHOULD NOT REPLACE")
    content = await durable_db.fetchval(
        "SELECT content FROM training_corpora WHERE corpus_hash = 'hash-1'"
    )
    assert content == "- (note) original"


async def test_backfill_seen_claims_are_per_tenant(durable_db):
    # First claim wins; the same tenant can't claim twice; another tenant can.
    assert await db.mark_backfill_seen("10.1/x", "lab-a") is True
    assert await db.mark_backfill_seen("10.1/x", "lab-a") is False
    assert await db.mark_backfill_seen("10.1/x", "lab-b") is True
    # Releasing one tenant's claim doesn't touch the other's.
    await db.unmark_backfill_seen("10.1/x", "lab-a")
    assert await db.mark_backfill_seen("10.1/x", "lab-a") is True
    assert await db.mark_backfill_seen("10.1/x", "lab-b") is False
    # The GLOBAL guard is a separate namespace entirely.
    assert await db.is_seen("10.1/x") is False


async def test_prune_backfill_seen_ages_out(durable_db):
    await db.mark_backfill_seen("10.1/old", "lab-a")
    await db.mark_backfill_seen("10.1/new", "lab-a")
    await durable_db.execute(
        "UPDATE backfill_seen SET first_seen = now() - interval '100 days' "
        "WHERE dedup_key = '10.1/old'"
    )
    assert await db.prune_backfill_seen(90) == 1
    # The aged-out claim can be re-made; the fresh one cannot.
    assert await db.mark_backfill_seen("10.1/old", "lab-a") is True
    assert await db.mark_backfill_seen("10.1/new", "lab-a") is False
    assert await db.prune_backfill_seen(0) == 0


async def test_prune_seen_ages_out_only_old_rows(durable_db):
    await db.mark_seen("10.1/old")
    await db.mark_seen("10.1/new")
    # Backdate one row past the retention window.
    await durable_db.execute(
        "UPDATE seen_dois SET first_seen = now() - interval '100 days' "
        "WHERE dedup_key = '10.1/old'"
    )
    assert await db.prune_seen(90) == 1
    assert await db.is_seen("10.1/old") is False
    assert await db.is_seen("10.1/new") is True
    # 0 disables the age-out entirely.
    assert await db.prune_seen(0) == 0


async def test_prune_flagged_ring_buffers_per_tenant(durable_db):
    # lab-a: 3 rows (cap 2 → oldest pruned); lab-b: 1 row (under cap → kept).
    for i in range(3):
        fp = _flagged(title=f"a{i}", doi=f"10.1/a{i}", tenant_id="lab-a")
        fp.flagged_at = fp.flagged_at.replace(year=2020 + i)
        await db.save_flagged(fp)
    await db.save_flagged(_flagged(title="b0", doi="10.1/b0", tenant_id="lab-b"))

    deleted = await db.prune_flagged(2)
    # Exactly lab-a's oldest row went; not archived.
    assert [(t, a) for _p, t, a in deleted] == [("lab-a", False)]
    assert [p.title for p in await db.list_flagged("lab-a")] == ["a2", "a1"]
    assert await db.count_flagged("lab-b") == 1


async def test_prune_flagged_marks_archived_pairs(durable_db):
    old = _flagged(title="old", doi="10.1/old")
    old.flagged_at = old.flagged_at.replace(year=2020)
    new = _flagged(title="new", doi="10.1/new")
    await db.save_flagged(old)
    await db.save_flagged(new)
    # Archive the old one before it gets pruned.
    assert await db.save_to_archive(T, old.id) is True

    deleted = await db.prune_flagged(1)
    assert deleted == [(old.id, T, True)]  # archived=True → keep its vector entry
    # The archive copy is untouched by pruning.
    assert await db.get_archived(T, old.id) is not None


async def test_delete_flagged_is_tenant_scoped_and_reports_unarchived(durable_db):
    kept, gone = _flagged(title="kept", doi="10.1/kept"), _flagged(title="gone", doi="10.1/gone")
    other = _flagged(title="gone", doi="10.1/gone", tenant_id="lab-b")
    for paper in (kept, gone, other):
        await db.save_flagged(paper)
    assert await db.save_to_archive(T, kept.id) is True

    assert await db.delete_flagged(T, [kept.id, gone.id]) == [gone.id]
    assert await db.count_flagged(T) == 0
    assert await db.get_archived(T, kept.id) is not None
    assert await db.count_flagged("lab-b") == 1
    assert await db.delete_flagged(T, []) == []


async def test_delete_flagged_sees_an_archive_save_in_progress(durable_db):
    paper = _flagged(title="saving", doi="10.1/saving")
    await db.save_flagged(paper)
    pool = await db.get_pool()
    async with pool.acquire() as blocker, blocker.transaction():
        # Holds the save after it has read the feed row, before it commits.
        await blocker.execute("LOCK TABLE archive_papers IN EXCLUSIVE MODE")
        save = asyncio.create_task(db.save_to_archive(T, paper.id))
        await asyncio.sleep(0.3)
        delete = asyncio.create_task(db.delete_flagged(T, [paper.id]))
        await asyncio.sleep(0.3)
        assert not save.done() and not delete.done()
    assert await save is True
    assert await delete == []  # archived, so its search entry stays
    assert await db.get_archived(T, paper.id) is not None


async def test_tenant_metrics_incr_and_read(durable_db):
    await db.incr_tenant_metric("lab-a", "flagged")
    await db.incr_tenant_metric("lab-a", "flagged", 2)
    await db.incr_tenant_metric("lab-a", "screened", 5)
    await db.incr_tenant_metric("lab-b", "flagged", 7)

    assert await db.get_tenant_metrics("lab-a") == {"flagged": 3, "screened": 5}
    # Counters are tenant-isolated.
    assert await db.get_tenant_metrics("lab-b") == {"flagged": 7}
    assert await db.get_tenant_metrics("lab-c") == {}


async def test_list_all_context_spans_tenants(durable_db):
    await db.add_context(ContextItem(text="a-item", tenant_id="lab-a"))
    await db.add_context(ContextItem(text="b-item", tenant_id="lab-b"))
    everything = await db.list_all_context()
    # Insertion order preserved across tenants; each item keeps its owner.
    assert [(c.text, c.tenant_id) for c in everything] == [
        ("a-item", "lab-a"),
        ("b-item", "lab-b"),
    ]


async def test_tenant_settings_roundtrip(durable_db):
    # Unconfigured tenant → None (it inherits the GLOBAL settings at screening
    # time; returning defaults here would disconnect it from PUT /api/settings).
    assert await db.get_tenant_settings("lab-a") is None

    await db.put_tenant_settings(
        "lab-a", TenantSettings(vector_threshold=0.5, discard_labels=[])
    )
    again = await db.get_tenant_settings("lab-a")
    assert again is not None
    assert again.vector_threshold == 0.5
    assert again.discard_labels == []
    # A different tenant is unaffected (still unconfigured).
    assert await db.get_tenant_settings("lab-b") is None


async def test_list_tenant_settings_returns_only_stored_rows(durable_db):
    await db.put_tenant_settings("lab-a", TenantSettings(vector_threshold=0.5))
    await db.put_tenant_settings("lab-b", TenantSettings(vector_threshold=0.7))
    stored = await db.list_tenant_settings()
    assert set(stored) == {"lab-a", "lab-b"}
    assert stored["lab-a"].vector_threshold == 0.5
    assert stored["lab-b"].vector_threshold == 0.7


async def test_activity_rolling_window_saved_all_dates_and_tenant_isolation(durable_db, monkeypatch):
    await db.create_tenant(Tenant(id="other", name="Other lab"))
    assert (await db.get_tenant_activity(T))["screened_24h"] == 0
    assert (await db.get_tenant_activity(T))["saved_total"] == 0
    for tenant, doi in [(T, "saved-old"), (T, "saved-new"), ("other", "private")]:
        p = _flagged(doi=doi, tenant_id=tenant)
        await db.save_flagged(p)
        await db.save_to_archive(tenant, p.id)
    # Keep now() fixed across inserts and reads, exercising exact SQL boundaries.
    async with durable_db.acquire() as conn:
        async with conn.transaction():
            async def pool():
                return conn
            monkeypatch.setattr(db, "get_pool", pool)
            for paper_id, tenant, offset, discarded in [
                ("recent", T, timedelta(hours=-1), False),
                ("discard", T, timedelta(hours=-2), True),
                ("boundary", T, timedelta(hours=-24), False),
                ("old", T, timedelta(hours=-24, microseconds=-1), False),
                ("future", T, timedelta(hours=1), False),
                ("now", T, timedelta(0), False),
                ("recent", "other", timedelta(hours=-1), False),
            ]:
                await conn.execute(
                    "INSERT INTO training_log (paper_id, tenant_id, title, source, label, reason, discarded, created_at) "
                    "VALUES ($1, $2, 'Paper', 'arxiv', 'ANSWERS', 'reason', $4, now() + $3::interval)",
                    paper_id, tenant, offset, discarded,
                )
            # Retry preserves the original time and does not inflate the count.
            await db.log_classification(
                Paper(id="recent", title="Retry", source=Source.ARXIV), T,
                Label.ANSWERS, "Reason", discarded=False, top_similarity=.7,
                corpus_hash=None, model=None,
            )
            await conn.execute("UPDATE archive_papers SET archived_at = now() - interval '1 year' WHERE doi = 'saved-old'")
            result = await db.get_tenant_activity(T)
            assert result == {"screened_24h": 3, "saved_total": 2,
                              "as_of": await conn.fetchval("SELECT now()")}
            assert (await db.get_tenant_activity("other"))["saved_total"] == 1
            await db.remove_from_archive(T, p.id)  # Other tenant's paper is untouched.
            assert (await db.get_tenant_activity(T))["saved_total"] == 2
            own = (await db.list_archive(T))[0]
            await db.remove_from_archive(T, own.id)
            assert (await db.get_tenant_activity(T))["saved_total"] == 1


async def test_batch_rollback_and_replay(durable_db):
    await db.record_batch("batch", "model", {"mapping": {"p0": ["paper", T]}})
    with pytest.raises(RuntimeError):
        async with db.finalize_batch("batch") as claimed:
            assert claimed
            await db.incr_tenant_metric(T, "flagged")
            raise RuntimeError("interrupted")
    assert [row["id"] for row in await db.pending_batches()] == ["batch"]
    assert not (await db.get_tenant_metrics(T)).get("flagged")
    async with db.finalize_batch("batch") as claimed:
        assert claimed
        await db.incr_tenant_metric(T, "flagged")
    async with db.finalize_batch("batch") as claimed:
        assert not claimed
    assert (await db.get_tenant_metrics(T))["flagged"] == 1
    assert not await db.pending_batches()
