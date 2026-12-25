#!/usr/bin/env python3
"""
============================================================================
 DEMO RESET  —  NOT FOR PRODUCTION
============================================================================

Undoes exactly one demo_inject_papers.py run: removes the synthetic flagged
papers it created (copies saved to the archive stay), the
paper-vector-index entries for them, the dedup keys it marked, and reverses
the metric deltas it applied — all scoped to the ids recorded in
``.demo_state.json`` at injection time. Real ingestion data sitting in the
same Redis instance is left untouched.

Usage (run from backend/, with the venv active):
  python scripts/demo_reset.py
============================================================================
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import vector_store  # noqa: E402
from app.models import DEFAULT_TENANT_ID  # noqa: E402
from app.storage import redis_client as rc  # noqa: E402
from app.storage import store  # noqa: E402

STATE_PATH = Path(__file__).with_name(".demo_state.json")


async def main() -> int:
    if not STATE_PATH.exists():
        print(f"no {STATE_PATH.name} found — nothing to reset.")
        return 0

    state = json.loads(STATE_PATH.read_text())
    r = rc.get_redis()

    print("=" * 64)
    print(" DEMO RESET - undoing the last demo_inject_papers.py run")
    print(f"   run at {state.get('ran_at', '?')}")
    print("=" * 64)

    # Every id here comes from a synthetic DOI, so none belongs to a real paper.
    paper_ids = state.get("paper_ids", [])
    unarchived = await store.delete_flagged(DEFAULT_TENANT_ID, paper_ids)
    await vector_store.remove_papers([(pid, DEFAULT_TENANT_ID) for pid in unarchived])
    print(f"  removed {len(paper_ids)} synthetic paper(s) from the feed")

    dedup_keys = state.get("dedup_keys", [])
    if dedup_keys:
        for key in dedup_keys:
            await store.unmark_seen(key)
        print(f"  unmarked {len(dedup_keys)} dedup key(s)")

    for field_name, amount in {
        **state.get("metric_deltas", {}),
        **state.get("already_applied_metric_deltas", {}),
    }.items():
        await rc.incr_metric(field_name, -amount)
    label_deltas = state.get("label_deltas", {})
    for label, amount in label_deltas.items():
        await r.hincrby(rc.K_METRICS_LABELS, label, -amount)
    source_deltas = state.get("source_deltas", {})
    for src, amount in source_deltas.items():
        await r.hincrby(rc.K_METRICS_SOURCES, src, -amount)
    print(
        f"  reversed metric deltas: {state.get('metric_deltas', {})}, "
        f"{state.get('already_applied_metric_deltas', {})}, labels={label_deltas}, sources={source_deltas}"
    )

    STATE_PATH.unlink()
    print("-" * 64)
    print("done. Ready to run demo_inject_papers.py again.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
