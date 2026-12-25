"""Shared test fixtures.

Unit tests run against fakeredis (in-memory, no server) for the working layer
and an in-memory fake of the durable store (``fake_db``) for the Postgres-backed
entities. Tests needing real RediSearch vector indexes are marked
``@pytest.mark.integration`` and skip automatically when no redis-stack is
reachable; the equivalent for the real durable store is ``durable_db`` below.

Durable-store (Postgres) integration tests use the ``durable_db`` fixture, which
connects only through explicit ``TEST_DATABASE_URL`` and skips when it is
unset or unreachable. Ordinary application database URLs are never used.
There is no in-memory Postgres fake that speaks real SQL for those, so they behave like the
``redis_stack`` integration fixture: truncate before/after, inject the pool as
the ``db`` singleton.

For everything else (pipeline/API unit tests), ``fake_db`` — mirroring
``fake_redis`` — fakes the durable store in-memory and is fast. Call sites
route durable reads/writes through ``storage.store``, whose exported names are
direct references to ``db``'s functions (captured at import time), so faking
them requires patching the names on ``store`` itself, not on ``db``.
"""

from __future__ import annotations

import os

import pytest
import pytest_asyncio

# Ensure config never blocks on missing keys during tests.
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key")
os.environ.setdefault("ANTHROPIC_API_KEY", "test-anthropic-key")
# Default the suite to auth-disabled (every request resolves to the default
# tenant) so existing API tests don't need to carry tokens. test_auth.py flips
# this on explicitly to exercise the 401 / token-resolution paths.
os.environ.setdefault("AUTH_DISABLED", "true")
# Default the suite to rate-limiting OFF so API tests can hammer endpoints
# freely; test_ratelimit.py re-enables the limiter to exercise the 429 path.
os.environ.setdefault("RATE_LIMIT_ENABLED", "false")


from contextlib import asynccontextmanager
from datetime import datetime, timezone


class _FakeDurableStore:
    """In-memory stand-in for ``storage.db``'s durable entities.

    Mirrors the real CRUD semantics (settings singleton with config-seeded
    defaults, newest-first flagged/archive ordering, dedup-guard membership)
    without touching Postgres, so pipeline/API unit tests stay fast and
    hermetic. Real Postgres correctness is covered separately by ``test_db.py``
    via the ``durable_db`` fixture.
    """

    async def erasure_requested(self, tenant_id):
        return tenant_id in self.erasing

    async def workspace_writable(self, tenant_id):
        tenant = self.tenants.get(tenant_id)
        active = tenant.active if tenant else tenant_id == "default"
        return active and tenant_id not in self.erasing

    async def pending_erasures(self):
        return [{"id": t} for t in self.erasing]

    async def begin_erasure(self, tenant_id, name):
        tenant = self.tenants.get(tenant_id)
        if tenant is None or tenant.name != name:
            return False
        tenant.active = False
        tenant.token_ref = None
        self.erasing.add(tenant_id)
        return True

    async def purge_durable_workspace(self, tenant_id):
        from app.config import get_config
        from app.storage.workspace_db import scrub_batch
        if tenant_id not in self.erasing:
            return
        for key, batch in list(self.batches.items()):
            scrub_batch(batch["payload"], tenant_id)
            if not batch["payload"]["mapping"]:
                del self.batches[key]
        for (paper_id, owner), row in list(self.training_log.items()):
            if owner == tenant_id:
                if not get_config().erase_training_data_on_delete:
                    self.anonymous.append((row["label"], row["top_similarity"], row["model"]))
                del self.training_log[paper_id, owner]
        for key, (owner, content) in list(self.corpora_snapshots.items()):
            if owner == tenant_id:
                other = next((t for (_, t), r in self.training_log.items() if r["corpus_hash"] == key), None)
                if other:
                    self.corpora_snapshots[key] = other, content
                else:
                    del self.corpora_snapshots[key]
        for mapping in (self.flagged, self.archive, self.notes, self.runs, self.windows, self.metrics, self.usage, self.deferred):
            for key in list(mapping):
                if key[0] == tenant_id:
                    del mapping[key]
        self.context = {k: v for k, v in self.context.items() if v.tenant_id != tenant_id}
        self.backfill_seen = {k: v for k, v in self.backfill_seen.items() if k[1] != tenant_id}
        for mapping in (self.criteria, self.tenant_settings, self.digest_states, self.overrides):
            mapping.pop(tenant_id, None)
        if tenant_id != "default":
            del self.tenants[tenant_id]
        else:
            self.tenants[tenant_id].name = "Deleted workspace"
        self.erasing.remove(tenant_id)
        self.disclosures.discard(tenant_id)

    async def workspace_export_rows(self, tenant_id):
        import json
        from app.storage.workspace_db import WORKSPACE_EXPORT_TABLES
        tenant = self.tenants[tenant_id]
        yield "workspace", json.dumps({"id": tenant_id, "name": tenant.name})
        for table in (*WORKSPACE_EXPORT_TABLES, "references", "library", "classification_batches"):
            yield table, None
            if table == "context_items":
                items = await self.list_context(tenant_id)
            elif table == "flagged_papers":
                items = [v for (t, _), v in self.flagged.items() if t == tenant_id]
            elif table in ("archive_papers", "references", "library"):
                items = await self.list_archive(tenant_id)
            else:
                items = []
            for item in items:
                yield table, item.model_dump_json()

    async def disclosure_acknowledged(self, tenant_id):
        return tenant_id in self.disclosures

    async def acknowledge_disclosure(self, tenant_id):
        self.disclosures.add(tenant_id)

    async def create_invite(self, code_hash, note, expires_at, max_uses):
        invite_id = len(self.invites) + 1
        self.invites[code_hash] = dict(id=invite_id, note=note, expires_at=expires_at,
                                      max_uses=max_uses, uses=0, revoked=False)
        return invite_id

    async def list_invites(self):
        return list(self.invites.values())

    async def revoke_invite(self, invite_id):
        for invite in self.invites.values():
            if invite["id"] == invite_id:
                invite["revoked"] = True
                return invite_id

    async def redeem_invite(self, code_hash, tenant_id, name, token_ref):
        from app.models import Tenant
        invite = self.invites.get(code_hash)
        if not invite or invite["revoked"] or invite["expires_at"] <= datetime.now(timezone.utc) or invite["uses"] >= invite["max_uses"]:
            return False
        invite["uses"] += 1
        await self.create_tenant(Tenant(id=tenant_id, name=name, token_ref=token_ref))
        return True

    async def rotate_workspace_token(self, tenant_id, old_ref, new_ref):
        t = self.tenants.get(tenant_id)
        if t and t.active and t.token_ref == old_ref:
            t.token_ref = new_ref
            return t.id

    async def workspace_quota(self, tenant_id, metric=None, amount=0):
        from app.quotas import defaults, report
        from fastapi import HTTPException
        day = datetime.now(timezone.utc).date()
        limits = defaults() | self.overrides.get(tenant_id, {})
        used = {k: n for (t, d, k), n in self.usage.items() if t == tenant_id and d == day}
        used["monthly_classifications"] = sum(n for (t,d,k),n in self.usage.items()
            if t == tenant_id and day.replace(day=1) <= d <= day and k == "classifications")
        items = await self.list_context(tenant_id)
        used.update(context_items=len(items), context_chars=sum(len(i.text) for i in items))
        state = report(limits, used, day)
        if metric:
            keys = [metric, "monthly_classifications"] if metric == "classifications" else [metric]
            if any(used.get(k, 0) + amount > limits[k] for k in keys):
                raise HTTPException(429, "Quota reached")
            if not metric.startswith("context_"):
                self.usage[tenant_id,day,metric] = used.get(metric,0) + amount
        return state

    async def set_quota_override(self, tenant_id, metric, value):
        self.overrides.setdefault(tenant_id,{})[metric] = value
        return tenant_id

    async def defer_workspace_paper(self, tenant_id, paper):
        self.deferred[tenant_id,paper.id] = paper

    async def deferred_papers(self, tenant_id):
        return [p for (t,_),p in self.deferred.items() if t == tenant_id]

    async def count_deferred(self, tenant_id):
        return len(await self.deferred_papers(tenant_id))

    async def finish_deferred(self, tenant_id, paper_id):
        self.deferred.pop((tenant_id,paper_id), None)

    async def put_backfill_run(self, tenant_id, run_id, data):
        self.runs[tenant_id, run_id] = data

    async def get_backfill_run(self, tenant_id, run_id):
        return self.runs.get((tenant_id, run_id))

    async def record_batch(self, batch_id, model, payload):
        self.batches[batch_id] = dict(id=batch_id, model=model, payload=payload,
                                      submitted_at=datetime.now(timezone.utc))

    async def pending_batches(self):
        return list(self.batches.values())

    @asynccontextmanager
    async def finalize_batch(self, batch_id):
        import copy
        snapshot = copy.deepcopy(vars(self))
        try:
            yield batch_id in self.batches
        except BaseException:
            vars(self).update(snapshot)
            raise
        self.batches.pop(batch_id, None)

    async def reserve_digest_verification(self, workspace_hash, recipient_hash):
        return True

    async def digest_state(self, tenant_id):
        rev, data = self.digest_states.get(tenant_id, (0, {}))
        return rev, dict(data)

    async def save_digest_state(self, tenant_id, rev, data):
        if (await self.digest_state(tenant_id))[0] != rev:
            return False
        self.digest_states[tenant_id] = rev + 1, dict(data)
        return True

    async def digest_tenants(self):
        return [t for t, (_, s) in self.digest_states.items() if s.get("enabled")]

    async def claim_digest(self, tenant_id, end, revision):
        key = tenant_id, end
        if key in self.windows or (await self.digest_state(tenant_id))[0] != revision:
            return False
        self.windows[key] = dict(attempted_at=datetime.now(timezone.utc), status="uncertain")
        return True

    async def finish_digest(self, tenant_id, end, status, error=None):
        self.windows[tenant_id, end].update(status=status, error=error)

    async def last_digest(self, tenant_id):
        rows = [r for (t, _), r in self.windows.items() if t == tenant_id]
        return max(rows, key=lambda r: r["attempted_at"], default=None)

    async def list_digest_papers(self, tenant_id, start, end, limit=51, labels=None):
        rows = [p for p in self.flagged.values() if p.tenant_id == tenant_id and not p.dismissed
                and start <= p.flagged_at < end and (labels is None or p.label.value in labels)]
        return sorted(rows, key=lambda p: (-p.flagged_at.timestamp(), p.id))[:limit]

    def __init__(self) -> None:
        self.disclosures = set()
        self.erasing = set()
        self.anonymous = []
        self.digest_states = {}
        self.windows = {}
        self.invites = {}
        self.usage = {}
        self.deferred = {}
        self.overrides = {}
        self.batches = {}
        self.runs = {}
        self.settings = None
        self.notes = {}
        # Context keyed by id (globally unique); each item carries its tenant_id.
        self.context: dict[str, object] = {}
        # Flagged/archive keyed by (tenant_id, id) — the same paper flags per tenant.
        self.flagged: dict[tuple[str, str], object] = {}
        self.archive: dict[tuple[str, str], object] = {}
        # Dedup guard: dedup_key -> first_seen (mirrors the seen_dois table).
        self.seen: dict[str, object] = {}
        # Backfill guard: (dedup_key, tenant_id) -> first_seen (mirrors backfill_seen).
        self.backfill_seen: dict[tuple[str, str], object] = {}
        # Flywheel: (paper_id, tenant_id) -> log entry dict; hash -> (tenant, content).
        self.training_log: dict[tuple[str, str], dict] = {}
        self.corpora_snapshots: dict[str, tuple[str, str]] = {}
        self.tenants: dict[str, object] = {}
        self.criteria = {}
        self.tenant_settings: dict[str, object] = {}
        # Per-tenant counters keyed (tenant_id, metric) — mirrors tenant_metrics.
        self.metrics: dict[tuple[str, str], int] = {}

    async def get_settings(self):
        from app.storage.db import _default_settings

        if self.settings is None:
            self.settings = _default_settings()
        return self.settings.model_copy(deep=True)

    async def put_settings(self, settings) -> None:
        self.settings = settings.model_copy(deep=True)

    async def create_tenant(self, tenant) -> None:
        self.tenants[tenant.id] = tenant.model_copy(deep=True)

    async def get_tenant(self, tenant_id: str):
        t = self.tenants.get(tenant_id)
        return t.model_copy(deep=True) if t else None

    async def get_tenant_by_token(self, token_ref: str):
        for t in self.tenants.values():
            if t.token_ref is not None and t.token_ref == token_ref:
                return t.model_copy(deep=True)
        return None

    async def list_tenants(self) -> list:
        return [t.model_copy(deep=True) for t in self.tenants.values()]

    async def get_tenant_settings(self, tenant_id: str):
        # None = unconfigured → the tenant inherits the global Settings values.
        s = self.tenant_settings.get(tenant_id)
        return s.model_copy(deep=True) if s else None

    async def list_tenant_settings(self) -> dict:
        return {t: s.model_copy(deep=True) for t, s in self.tenant_settings.items()}

    async def get_source_criteria(self, tenant_id):
        return self.criteria.get(tenant_id)

    async def put_source_criteria(self, tenant_id, criteria):
        if criteria is None:
            self.criteria.pop(tenant_id, None)
        else:
            self.criteria[tenant_id] = criteria

    async def active_source_criteria(self):
        return [criteria for t, criteria in sorted(self.criteria.items()) if self.tenants[t].active]

    async def put_tenant_settings(self, tenant_id: str, settings) -> None:
        self.tenant_settings[tenant_id] = settings.model_copy(deep=True)

    async def incr_tenant_metric(self, tenant_id: str, metric: str, amount: int = 1) -> None:
        key = (tenant_id, metric)
        self.metrics[key] = self.metrics.get(key, 0) + amount

    async def get_tenant_metrics(self, tenant_id: str) -> dict:
        return {m: v for (t, m), v in self.metrics.items() if t == tenant_id}

    async def ensure_corpus_snapshot(self, corpus_hash: str, tenant_id: str, content: str) -> None:
        self.corpora_snapshots.setdefault(corpus_hash, (tenant_id, content))

    async def prior_classification(self, tenant_id, key):
        for (pid, tenant), row in self.training_log.items():
            if tenant == tenant_id and row.get("dedup_key") == key:
                return dict(paper_id=pid, feedback=row.get("feedback"))

    async def log_classification(
        self, paper, tenant_id, label, reason, *,
        discarded, top_similarity, corpus_hash, model,
        breakthrough_potential=None,
    ) -> None:
        prev = self.training_log.get((paper.id, tenant_id), {})
        self.training_log[(paper.id, tenant_id)] = {
            "dedup_key": paper.dedup_key(),
            "title": paper.title,
            "abstract": paper.abstract,
            "source": paper.source.value,
            "retrospective": paper.retrospective,
            "label": label.value,
            "reason": reason,
            "discarded": discarded,
            "top_similarity": top_similarity,
            "corpus_hash": corpus_hash,
            "model": model,
            "breakthrough_potential": breakthrough_potential,
            # Feedback survives re-logging, mirroring the SQL upsert.
            "feedback": prev.get("feedback"),
            "relevance": prev.get("relevance"),
            "relevance_reason": prev.get("relevance_reason"),
        }

    async def set_training_feedback(self, tenant_id: str, paper_id: str, feedback: str) -> bool:
        entry = self.training_log.get((paper_id, tenant_id))
        if entry is None:
            return False
        entry["feedback"] = feedback
        return True

    async def feedback_quality(self, tenant_id):
        rows = [v for (_, t), v in self.training_log.items() if t == tenant_id and not v["discarded"]]
        return dict(flagged=len(rows), useful=sum(v.get("relevance") == "relevant" for v in rows),
                    irrelevant=sum(v.get("relevance") == "irrelevant" for v in rows))

    async def count_training_log(self, tenant_id=None) -> int:
        if tenant_id is None:
            return len(self.training_log)
        return sum(1 for (_p, t) in self.training_log if t == tenant_id)

    async def replace_auto_context(self, tenant_id, items):
        previous = self.context.copy()
        await self.delete_auto_context(tenant_id)
        try:
            for item in items:
                await self.add_context(item)
        except Exception:
            self.context = previous
            raise

    async def add_context(self, item) -> None:
        from app.config import get_config
        previous = self.context.get(item.id)
        if not get_config().auth_disabled:
            await self.workspace_quota(item.tenant_id, "context_items", int(previous is None))
            await self.workspace_quota(item.tenant_id, "context_chars", len(item.text) - (len(previous.text) if previous else 0))
        self.context[item.id] = item.model_copy(deep=True)

    async def list_context(self, tenant_id: str) -> list:
        return [
            c.model_copy(deep=True)
            for c in self.context.values()
            if c.tenant_id == tenant_id
        ]

    async def list_all_context(self) -> list:
        return [c.model_copy(deep=True) for c in self.context.values()]

    async def get_context(self, tenant_id: str, item_id: str):
        c = self.context.get(item_id)
        return c.model_copy(deep=True) if c and c.tenant_id == tenant_id else None

    async def delete_auto_context(self, tenant_id: str) -> int:
        gone = [
            cid for cid, c in self.context.items()
            if c.tenant_id == tenant_id and getattr(c, "auto_generated", False)
        ]
        for cid in gone:
            del self.context[cid]
        return len(gone)

    async def delete_context(self, tenant_id: str, item_id: str) -> bool:
        c = self.context.get(item_id)
        if c is None or c.tenant_id != tenant_id:
            return False
        del self.context[item_id]
        return True

    async def save_flagged(self, paper) -> None:
        key = (paper.tenant_id, paper.id)
        previous = self.flagged.get(key)
        state = {"dismissed": previous.dismissed, "reviewed": previous.reviewed} if previous else {}
        self.flagged[key] = paper.model_copy(deep=True, update=state)

    async def get_flagged(self, tenant_id: str, paper_id: str):
        p = self.flagged.get((tenant_id, paper_id))
        return p.model_copy(deep=True) if p else None

    async def list_flagged(
        self, tenant_id: str, offset: int = 0, limit: int = 20,
        include_dismissed: bool = False, sort: str = "recent",
    ) -> list:
        candidates = [
            p for p in self.flagged.values()
            if p.tenant_id == tenant_id and (include_dismissed or not p.dismissed)
        ]
        if sort == "discovery":
            # Highest breakthrough_potential first (None last), recency as tiebreak.
            key = lambda p: (p.breakthrough_potential is not None,
                             p.breakthrough_potential or 0, p.flagged_at)
        else:
            key = lambda p: p.flagged_at
        items = sorted(candidates, key=key, reverse=True)
        return [p.model_copy(deep=True) for p in items[offset : offset + limit]]

    async def count_flagged(self, tenant_id: str, include_dismissed: bool = False) -> int:
        return sum(
            1 for p in self.flagged.values()
            if p.tenant_id == tenant_id and (include_dismissed or not p.dismissed)
        )

    async def dismiss_flagged(self, tenant_id: str, paper_id: str) -> bool:
        p = self.flagged.get((tenant_id, paper_id))
        if p is None:
            return False
        p.dismissed = True
        return True

    async def mark_reviewed(
        self, tenant_id: str, paper_id: str, reviewed: bool = True
    ) -> None:
        p = self.flagged.get((tenant_id, paper_id))
        if p is not None:
            p.reviewed = reviewed

    async def save_to_archive(self, tenant_id: str, paper_id: str) -> bool:
        p = self.flagged.get((tenant_id, paper_id))
        if p is None:
            return False
        self.archive[(tenant_id, paper_id)] = p.model_copy(deep=True)
        return True

    async def get_archived(self, tenant_id: str, paper_id: str):
        p = self.archive.get((tenant_id, paper_id))
        return p.model_copy(deep=True) if p else None

    async def search_paper_ids(self, tenant_id, after, limit):
        papers = self.archive | self.flagged
        return [key[1] for key in sorted(papers)
                if key[0] == tenant_id and key[1] > after][:limit]

    async def list_archive(self, tenant_id: str) -> list:
        items = sorted(
            (p for p in self.archive.values() if p.tenant_id == tenant_id),
            key=lambda p: p.flagged_at,
            reverse=True,
        )
        return [p.model_copy(deep=True) for p in items]

    async def is_seen(self, dedup_key: str) -> bool:
        return dedup_key in self.seen

    async def mark_seen(self, dedup_key: str) -> bool:
        from datetime import datetime, timezone

        if dedup_key in self.seen:
            return False
        self.seen[dedup_key] = datetime.now(timezone.utc)
        return True

    async def unmark_seen(self, dedup_key: str) -> None:
        self.seen.pop(dedup_key, None)

    async def count_seen(self) -> int:
        return len(self.seen)

    async def prune_seen(self, retention_days: int) -> int:
        from datetime import datetime, timedelta, timezone

        if retention_days <= 0:
            return 0
        cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
        stale = [k for k, first in self.seen.items() if first < cutoff]
        for k in stale:
            del self.seen[k]
        return len(stale)

    async def mark_backfill_seen(self, dedup_key: str, tenant_id: str) -> bool:
        from datetime import datetime, timezone

        key = (dedup_key, tenant_id)
        if key in self.backfill_seen:
            return False
        self.backfill_seen[key] = datetime.now(timezone.utc)
        return True

    async def unmark_backfill_seen(self, dedup_key: str, tenant_id: str) -> None:
        self.backfill_seen.pop((dedup_key, tenant_id), None)

    async def prune_backfill_seen(self, retention_days: int) -> int:
        from datetime import datetime, timedelta, timezone

        if retention_days <= 0:
            return 0
        cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
        stale = [k for k, first in self.backfill_seen.items() if first < cutoff]
        for k in stale:
            del self.backfill_seen[k]
        return len(stale)

    async def prune_flagged(self, max_per_tenant: int) -> list:
        if max_per_tenant <= 0:
            return []
        by_tenant: dict[str, list] = {}
        for p in self.flagged.values():
            by_tenant.setdefault(p.tenant_id, []).append(p)
        deleted = []
        for tenant_id, papers in by_tenant.items():
            papers.sort(key=lambda p: p.flagged_at, reverse=True)
            for p in papers[max_per_tenant:]:
                del self.flagged[(tenant_id, p.id)]
                archived = (tenant_id, p.id) in self.archive
                deleted.append((p.id, tenant_id, archived))
        return deleted

    async def delete_flagged(self, tenant_id, paper_ids):
        for paper_id in paper_ids:
            self.flagged.pop((tenant_id, paper_id), None)
        return [p for p in paper_ids if (tenant_id, p) not in self.archive]

    async def remove_from_archive(self, tenant_id, paper_id):
        self.archive.pop((tenant_id, paper_id), None)

    async def get_paper_note(self, tenant_id, paper_id):
        return self.notes.get((tenant_id, paper_id), "")

    async def put_paper_note(self, tenant_id, paper_id, note):
        self.notes[(tenant_id, paper_id)] = note

    async def update_context(self, tenant_id, item_id, text, kind):
        item = await self.get_context(tenant_id, item_id)
        if not item or item.auto_generated:
            return None
        item.text = text
        item.type = kind
        item.embedding_key = None
        await self.add_context(item)
        return item

    async def ping(self) -> bool:
        return True


# Every durable name the storage facade (storage/store.py) re-exports from db.
_DURABLE_FACADE_NAMES = (
    "workspace_export_rows", "workspace_writable", "erasure_requested", "pending_erasures", "begin_erasure",
    "disclosure_acknowledged", "acknowledge_disclosure",
    "reserve_digest_verification", "digest_state", "save_digest_state", "digest_tenants", "claim_digest",
    "finish_digest", "last_digest", "list_digest_papers",
    "create_invite", "list_invites", "revoke_invite", "redeem_invite", "rotate_workspace_token",
    "workspace_quota", "set_quota_override", "defer_workspace_paper", "deferred_papers", "finish_deferred", "count_deferred",
    "get_backfill_run", "put_backfill_run",
    "remove_from_archive", "get_paper_note", "put_paper_note", "update_context",
    "get_settings",
    "put_settings",
    "create_tenant",
    "get_tenant",
    "get_tenant_by_token",
    "search_paper_ids",
    "list_tenants",
    "get_tenant_settings",
    "get_source_criteria",
    "put_source_criteria",
    "active_source_criteria",
    "put_tenant_settings",
    "list_tenant_settings",
    "incr_tenant_metric",
    "record_batch", "pending_batches", "finalize_batch",
    "get_tenant_metrics",
    "add_context", "replace_auto_context",
    "list_context",
    "list_all_context",
    "get_context",
    "delete_context",
    "delete_auto_context",
    "save_flagged",
    "get_flagged",
    "list_flagged",
    "count_flagged",
    "mark_reviewed",
    "dismiss_flagged",
    "ensure_corpus_snapshot",
    "log_classification",
    "set_training_feedback",
    "prior_classification",
    "count_training_log",
    "feedback_quality",
    "save_to_archive",
    "get_archived",
    "list_archive",
    "is_seen",
    "mark_seen",
    "unmark_seen",
    "count_seen",
    "prune_seen",
    "prune_flagged",
    "delete_flagged",
    "mark_backfill_seen",
    "unmark_backfill_seen",
    "prune_backfill_seen",
)


@pytest_asyncio.fixture
async def fake_db(monkeypatch):
    """Fake the durable store by patching the facade's re-exported names.

    ``storage.store`` does ``get_settings = db.get_settings`` etc. — a direct
    name binding captured at import time — so patching ``db.get_settings``
    after the fact would not reach call sites that import ``store``. Patching
    the names on ``store`` itself is what actually takes effect.
    """
    from app.storage import store

    fake = _FakeDurableStore()
    from app.storage import workspace_db
    monkeypatch.setattr(workspace_db, "purge_durable_workspace", fake.purge_durable_workspace)
    for name in _DURABLE_FACADE_NAMES:
        monkeypatch.setattr(store, name, getattr(fake, name))
    monkeypatch.setattr(store, "ping_durable", fake.ping)
    yield fake


@pytest_asyncio.fixture
async def fake_redis(fake_db):
    """A fresh in-memory async Redis, injected as the app singleton.

    Depends on ``fake_db`` so any test requesting ``fake_redis`` gets the whole
    storage layer faked — durable calls (routed through ``store``) land in the
    in-memory durable fake, working-layer calls land in fakeredis.
    """
    import fakeredis.aioredis

    from app.storage import redis_client as rc

    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    rc.set_redis(client)
    try:
        yield client
    finally:
        await client.flushall()
        rc.set_redis(None)
        await client.aclose()


def _redis_stack_url() -> str | None:
    """Return a reachable redis-stack URL (RediSearch present), else None."""
    import redis as sync_redis

    url = os.environ.get("TEST_REDIS_URL")
    if not url:
        return None
    try:
        client = sync_redis.from_url(url, socket_connect_timeout=1)
        modules = {m.get(b"name", m.get("name")) for m in client.module_list()}
        client.close()
    except Exception:
        return None
    # Module name is "search" (RediSearch) — accept bytes or str.
    if any(str(name).lower().strip("b'\"") == "search" for name in modules):
        return url
    return None


@pytest_asyncio.fixture
async def redis_stack(monkeypatch):
    """Real redis-stack for vector-index tests; skips if unavailable.

    Flushes the DB before and after so vector indexes don't leak between tests.
    """
    url = _redis_stack_url()
    if url is None:
        pytest.skip("redis-stack (RediSearch) not reachable — skipping integration test")

    import redis.asyncio as aioredis

    from app.storage import redis_client as rc
    from app import vector_store as vs

    # Vector factories must use the explicitly selected disposable service.
    from app.config import get_config
    monkeypatch.setenv("REDIS_URL", url)
    get_config.cache_clear()

    # App singleton (decode_responses) for hash storage ops.
    client = aioredis.from_url(url, decode_responses=True)
    await client.flushdb()
    rc.set_redis(client)
    vs.reset_indexes()
    try:
        yield url
    finally:
        await client.flushdb()
        rc.set_redis(None)
        vs.reset_indexes()
        await client.aclose()
        get_config.cache_clear()


# ---------------------------------------------------------------------------
# Durable store (Postgres)
# ---------------------------------------------------------------------------

# Tables the durable schema owns, in an order safe to TRUNCATE (no FKs today, so
# order is irrelevant, but keep it explicit for when relations are added).
_DURABLE_TABLES = (
    "digest_verification_attempts",
    'workspace_invites',
    'classification_batches',
    "paper_notes",


    "screening_retry_queue",


    "context_evidence",


    "relevance_feedback",
    "settings",
    "tenant_settings",
    "tenant_metrics",
    "context_items",
    "flagged_papers",
    "archive_papers",
    "seen_dois",
    "backfill_seen",
    "training_log",
    "training_corpora",
    "tenant_source_criteria",
    "tenants",
    "anonymous_training_outcomes",
)


@pytest_asyncio.fixture
async def durable_db(monkeypatch):
    """Real Postgres for durable-store tests; skips if unavailable.

    Uses only explicit ``TEST_DATABASE_URL`` for a disposable test store.
    Ensures the schema, truncates all durable tables before and after each test for isolation, and injects the pool as the ``db``
    singleton so ``store`` / ``db`` calls hit it transparently.
    """
    asyncpg = pytest.importorskip("asyncpg")

    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("TEST_DATABASE_URL not set — skipping durable-store test")

    from app.storage import db

    try:
        pool = await asyncpg.create_pool(dsn=dsn, min_size=1, max_size=4)
    except Exception as exc:  # noqa: BLE001 — unreachable PG is a skip, not a failure
        pytest.skip(f"Postgres not reachable ({type(exc).__name__}) — skipping durable-store test")

    db.set_pool(pool)
    from app.storage import workspace_db
    fence_pool = await asyncpg.create_pool(dsn=dsn, min_size=0, max_size=4)
    monkeypatch.setattr(workspace_db, "_fence_pool", fence_pool)

    async def _truncate() -> None:
        async with pool.acquire() as conn:
            await conn.execute(
                "TRUNCATE " + ", ".join(_DURABLE_TABLES) + " RESTART IDENTITY CASCADE"
            )

    await db.init_db()  # idempotent — ensure tables exist
    await _truncate()
    # Real tenant parents are required by FK constraints. Individual tests
    # may rotate/update these fixtures through the normal create_tenant upsert.
    from app.models import Tenant
    for tenant_id in ("default", "lab-a", "lab-b"):
        await db.create_tenant(Tenant(id=tenant_id, name=tenant_id))
    try:
        yield pool
    finally:
        await _truncate()
        db.set_pool(None)
        await fence_pool.close()
        await pool.close()

@pytest.fixture(autouse=True)
def workspace_test_fence(request, monkeypatch):
    """Unit tests have no PostgreSQL service. Integration uses its isolated pool."""
    from contextlib import nullcontext
    from app.storage import store
    if not request.node.get_closest_marker("integration"):
        monkeypatch.setattr(store, "work_fence", lambda **kwargs: nullcontext())
        from unittest.mock import AsyncMock
        monkeypatch.setattr(store, "erasure_requested", AsyncMock(return_value=False))
        monkeypatch.setattr(store, "pending_erasures", AsyncMock(return_value=[]))
        if "fake_db" not in request.fixturenames and "fake_redis" not in request.fixturenames:
            from unittest.mock import AsyncMock
            monkeypatch.setattr(store, "workspace_writable", AsyncMock(return_value=True))
            monkeypatch.setattr(store, "get_tenant", AsyncMock(return_value=None))
