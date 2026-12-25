#!/usr/bin/env python3
"""
============================================================================
 DEMO RETROSPECTIVE BACKFILL  -  NOT FOR PRODUCTION
============================================================================

Demonstrates the "go back in time" feature: adding a piece of research context
and immediately surfacing *prior* published work that matches it - including
papers that CONTRADICT a stated finding.

The headline case is a deliberately, blatantly FALSE finding ("CRISPR-Cas9
cannot be used to edit genes in living human cells"); the pipeline flags the
decades of real literature that contradict it.

TWO MODES
---------
Replay (default) - deterministic, offline, free:
    Injects a captured dataset of the real papers a live backfill surfaced
    (``demo_backfill_dataset.json``) straight into Redis as retrospective
    flagged papers, alongside the context that produced them. No OpenAlex,
    OpenAI, or Anthropic calls - so it is reproducible any time, including in
    keyless dev mode, and is the demo data meant to be "used later".

Live (--live) - regenerates the dataset from scratch:
    Seeds the synthetic context and runs the REAL backfill (OpenAlex recall ->
    embeddings -> vector pre-filter -> Claude classification), then rewrites
    ``demo_backfill_dataset.json`` from what it flagged. Requires a live
    redis-stack plus OPENAI_API_KEY / ANTHROPIC_API_KEY. Use this to refresh
    the captured data; everyday demos should use replay.

Both modes record exactly what they wrote to ``.demo_backfill_state.json`` so
``--reset`` undoes that run (paper copies, index entries, dedup keys, context
items, metric deltas) without touching real data in the same stores. Two things
stay: papers you saved to the archive, and papers that --live flagged. The
latter are real papers under their usual ids, so the workspace may have had
them before; dismiss them in the app if you do not want them.

Usage (run from backend/, venv active):
  python scripts/demo_backfill.py            # replay captured data (offline)
  python scripts/demo_backfill.py --live     # regenerate data via real backfill
  python scripts/demo_backfill.py --reset    # undo the last run
============================================================================
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import vector_store  # noqa: E402
from app.models import (  # noqa: E402
    DEFAULT_TENANT_ID,
    ContextItem,
    ContextType,
    FlaggedPaper,
    Label,
    Source,
)
from app.pipeline import backfill  # noqa: E402
from app.storage import redis_client as rc  # noqa: E402
from app.storage import store  # noqa: E402

STATE_PATH = Path(__file__).with_name(".demo_backfill_state.json")
DATASET_PATH = Path(__file__).with_name("demo_backfill_dataset.json")
DEMO_MARKER = "[DEMO]"

# Synthetic context used by --live. The FINDING is deliberately, obviously false
# so the backfill has real literature to contradict it with. Replay reads the
# context back from the captured dataset instead.
SYNTHETIC_CONTEXT: list[dict] = [
    {
        "type": ContextType.FINDING,
        "text": (
            "CRISPR-Cas9 cannot be used to edit genes in living human cells; "
            "it only works on isolated DNA in a test tube and has no effect in "
            "vivo."
        ),
        "note": "BLATANTLY FALSE - expect CONTRADICTS from real gene-editing papers.",
    },
    {
        "type": ContextType.QUESTION,
        "text": (
            "Does base editing reduce off-target mutations compared with "
            "conventional CRISPR-Cas9 nuclease editing?"
        ),
        "note": "Open question - expect ANSWERS/EXTENDS from prior work.",
    },
    {
        "type": ContextType.ASSUMPTION,
        "text": (
            "Prime editing enables precise insertions and deletions in "
            "mammalian cells without double-strand breaks."
        ),
        "note": "True assumption - expect EXTENDS/BACKGROUND supporting work.",
    },
]


def _marked(text: str) -> str:
    return text if text.startswith(DEMO_MARKER) else f"{DEMO_MARKER} {text}"


# ---------------------------------------------------------------------------
# Metric snapshot / delta helpers (shared by --live and --reset bookkeeping)
# ---------------------------------------------------------------------------


async def _metrics_snapshot() -> dict[str, dict[str, int]]:
    """Capture the three metric hashes as int maps (for exact delta reversal)."""
    r = rc.get_redis()
    out: dict[str, dict[str, int]] = {}
    for key in (rc.K_METRICS, rc.K_METRICS_LABELS, rc.K_METRICS_SOURCES):
        raw = await r.hgetall(key)
        parsed: dict[str, int] = {}
        for k, v in raw.items():
            try:
                parsed[k] = int(v)
            except (TypeError, ValueError):
                continue  # skip non-integer gauges (e.g. last_run ISO string)
        out[key] = parsed
    return out


def _metric_deltas(
    before: dict[str, dict[str, int]], after: dict[str, dict[str, int]]
) -> dict[str, dict[str, int]]:
    deltas: dict[str, dict[str, int]] = {}
    for key, after_map in after.items():
        before_map = before.get(key, {})
        d = {
            field: after_map[field] - before_map.get(field, 0)
            for field in after_map
            if after_map[field] - before_map.get(field, 0) != 0
        }
        if d:
            deltas[key] = d
    return deltas


def _guard_no_active_run() -> bool:
    if STATE_PATH.exists():
        print(
            f"! {STATE_PATH.name} already exists - a prior demo run wasn't reset.\n"
            f"  Run: python scripts/demo_backfill.py --reset",
            file=sys.stderr,
        )
        return False
    return True


# ---------------------------------------------------------------------------
# Replay mode (default) - inject the captured dataset, no external calls
# ---------------------------------------------------------------------------


async def replay() -> int:
    if not _guard_no_active_run():
        return 1
    if not DATASET_PATH.exists():
        print(
            f"! no captured dataset at {DATASET_PATH.name}.\n"
            f"  Generate it once with: python scripts/demo_backfill.py --live",
            file=sys.stderr,
        )
        return 1

    dataset = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    ctx_specs = dataset.get("context", [])
    paper_specs = dataset.get("papers", [])

    print("=" * 70)
    print(" DEMO RETROSPECTIVE BACKFILL - replay (offline, deterministic)")
    print("=" * 70)

    metrics_before = await _metrics_snapshot()

    # 1) Seed the context that produced these results. We intentionally do NOT
    #    build the vector index here: replay injects flagged papers directly,
    #    so it needs no embeddings or RediSearch. The demo context still shows
    #    in the Context view; it just doesn't influence live screening (which
    #    is what you want for throwaway demo data anyway).
    context_ids: list[str] = []
    for spec in ctx_specs:
        item = ContextItem(text=_marked(spec["text"]), type=ContextType(spec["type"]))
        await store.add_context(item)
        context_ids.append(item.id)

    # 2) Inject the captured retrospective papers straight into the flagged feed.
    flagged_ids: list[str] = []
    dedup_keys: list[str] = []
    label_counts: dict[str, int] = {}
    source_counts: dict[str, int] = {}
    for spec in paper_specs:
        paper = _paper_from_spec(spec)
        await store.save_flagged(paper)
        # Mark seen so the forward ingestion loop won't later re-screen the same
        # DOI and duplicate it in the feed - mirroring the real backfill.
        # Only keys that are new belong to the demo and are undone by --reset.
        if await store.mark_seen(paper.dedup_key()):
            dedup_keys.append(paper.dedup_key())
        await rc.incr_label(paper.label.value)
        await rc.incr_source(paper.source.value)
        flagged_ids.append(paper.id)
        label_counts[paper.label.value] = label_counts.get(paper.label.value, 0) + 1
        source_counts[paper.source.value] = source_counts.get(paper.source.value, 0) + 1

    # Top-level counters the screener/loop would normally own.
    await rc.incr_metric("papers_scanned", len(paper_specs))
    await rc.incr_metric("papers_flagged", len(paper_specs))
    await rc.incr_metric("backfill_flagged", len(paper_specs))

    metrics_after = await _metrics_snapshot()
    _save_state(
        context_ids=context_ids,
        demo_paper_ids=flagged_ids,
        seen_keys=dedup_keys,
        metrics_before=metrics_before,
        metrics_after=metrics_after,
    )

    print(
        f"\ninjected {len(context_ids)} context item(s) and "
        f"{len(flagged_ids)} retrospective paper(s): {label_counts}"
    )
    await _print_flagged(flagged_ids)
    print("\n" + "=" * 70)
    print("Open the dashboard flagged feed to see them (retrospective=true).")
    print("Run: python scripts/demo_backfill.py --reset  to clean up.")
    return 0


def _paper_from_spec(spec: dict) -> FlaggedPaper:
    """Rebuild a retrospective FlaggedPaper from a captured dataset entry.

    A fresh id is minted per replay, because the default id comes from the DOI
    and could belong to a paper this workspace already has; the reset state file tracks the minted ids for cleanup.
    """
    published = spec.get("published_at")
    return FlaggedPaper(
        id=uuid.uuid4().hex,
        title=spec["title"],
        abstract=spec.get("abstract"),
        authors=spec.get("authors", []),
        source=Source(spec.get("source", "openalex")),
        doi=spec.get("doi"),
        published_at=datetime.fromisoformat(published) if published else None,
        url=spec.get("url"),
        pdf_url=spec.get("pdf_url"),
        retrospective=True,
        label=Label(spec["label"]),
        reason=spec.get("reason", ""),
    )


# ---------------------------------------------------------------------------
# Live mode (--live) - real backfill, then (re)capture the dataset
# ---------------------------------------------------------------------------


async def live() -> int:
    if not _guard_no_active_run():
        return 1

    print("=" * 70)
    print(" DEMO RETROSPECTIVE BACKFILL - live (real OpenAlex + screener)")
    print("=" * 70)

    metrics_before = await _metrics_snapshot()

    # 1) Seed the synthetic context, index once so every item is searchable.
    items: list[ContextItem] = []
    for spec in SYNTHETIC_CONTEXT:
        item = ContextItem(text=_marked(spec["text"]), type=spec["type"])
        await store.add_context(item)
        items.append(item)
    await vector_store.build_context_index(await store.list_all_context())
    print(f"\nseeded {len(items)} synthetic context item(s):")
    for item, spec in zip(items, SYNTHETIC_CONTEXT):
        print(f"  - ({item.type.value}) {spec['note']}")

    # 2) Run the real backfill for each item.
    all_flagged_ids: list[str] = []
    all_dedup_keys: list[str] = []
    print("\nrunning retrospective backfill (OpenAlex recall -> real screener)...")
    for item, spec in zip(items, SYNTHETIC_CONTEXT):
        print("\n" + "-" * 70)
        print(f"CONTEXT ({item.type.value}): {spec['text'][:80]}...")
        summary = await backfill.backfill_context_item(item)
        print(
            f"  queries={summary.queries}\n"
            f"  recalled={summary.recalled}  screened={summary.screened}  "
            f"flagged={summary.flagged}  by_label={summary.by_label}"
        )
        all_flagged_ids.extend(summary.flagged_ids)
        all_dedup_keys.extend(summary.dedup_keys)
        await _print_flagged(summary.flagged_ids)

    # 3) Record state (for --reset) and (re)capture the dataset (for replay).
    metrics_after = await _metrics_snapshot()
    _save_state(
        context_ids=[it.id for it in items],
        backfill_keys=all_dedup_keys,
        metrics_before=metrics_before,
        metrics_after=metrics_after,
    )
    await _capture_dataset(items, all_flagged_ids)

    print("\n" + "=" * 70)
    print(
        f"done: {len(all_flagged_ids)} prior paper(s) flagged; dataset written "
        f"-> {DATASET_PATH.name}"
    )
    print("Commit the dataset so future demos can replay it offline.")
    print("Run: python scripts/demo_backfill.py --reset  to clean up.")
    return 0


async def _capture_dataset(items: list[ContextItem], flagged_ids: list[str]) -> None:
    """Snapshot the live results into the replayable dataset file."""
    context = [{"type": it.type.value, "text": it.text} for it in items]
    papers = []
    for pid in flagged_ids:
        p = await store.get_flagged(DEFAULT_TENANT_ID, pid)
        if p is None:
            continue
        papers.append(
            {
                "title": p.title,
                "abstract": p.abstract,
                "authors": p.authors,
                "source": p.source.value,
                "doi": p.doi,
                "published_at": p.published_at.isoformat() if p.published_at else None,
                "url": p.url,
                "pdf_url": p.pdf_url,
                "label": p.label.value,
                "reason": p.reason,
            }
        )
    dataset = {
        "note": (
            "Captured retrospective-backfill demo data. Real OpenAlex papers "
            "surfaced by `demo_backfill.py --live` for the seeded context "
            "(incl. a deliberately false CRISPR finding). Replayed "
            "deterministically by `demo_backfill.py`."
        ),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "context": context,
        "papers": papers,
    }
    DATASET_PATH.write_text(
        json.dumps(dataset, indent=2, ensure_ascii=False), encoding="utf-8"
    )


# ---------------------------------------------------------------------------
# Shared: state persistence, printing, reset
# ---------------------------------------------------------------------------


def _save_state(
    *,
    context_ids: list[str],
    demo_paper_ids: list[str] = [],
    seen_keys: list[str] = [],
    backfill_keys: list[str] = [],
    metrics_before: dict,
    metrics_after: dict,
) -> None:
    STATE_PATH.write_text(
        json.dumps(
            {
                "context_ids": context_ids,
                # Only what the run itself created; reset deletes all of it.
                "demo_paper_ids": demo_paper_ids,
                "seen_keys": seen_keys,
                "backfill_keys": backfill_keys,
                "metric_deltas": _metric_deltas(metrics_before, metrics_after),
            },
            indent=2,
        )
    )


async def _print_flagged(flagged_ids: list[str]) -> None:
    if not flagged_ids:
        print("  (no prior papers flagged)")
        return
    papers = []
    for pid in flagged_ids:
        p = await store.get_flagged(DEFAULT_TENANT_ID, pid)
        if p is not None:
            papers.append(p)
    # Contradictions first - that's the headline for the wrong-finding case.
    papers.sort(key=lambda p: 0 if p.label.value == "CONTRADICTS" else 1)
    for p in papers:
        marker = "  [!] " if p.label.value == "CONTRADICTS" else "      "
        print(f"{marker}[{p.label.value}] {p.title[:74]}")
        print(f"        {p.reason[:118]}")


async def reset() -> int:
    if not STATE_PATH.exists():
        print(f"no {STATE_PATH.name} found - nothing to reset.")
        return 0

    state = json.loads(STATE_PATH.read_text())
    r = rc.get_redis()

    print("=" * 70)
    print(" DEMO BACKFILL RESET - undoing the last demo_backfill.py run")
    print("=" * 70)

    if state.get("flagged_ids") or state.get("dedup_keys"):
        print("  kept papers and dedup keys: this run's state file is from an older version,\n"
              "  which did not record whether they were the workspace's own")

    paper_ids = state.get("demo_paper_ids", [])
    if paper_ids:
        unarchived = await store.delete_flagged(DEFAULT_TENANT_ID, paper_ids)
        await vector_store.remove_papers([(pid, DEFAULT_TENANT_ID) for pid in unarchived])
        print(f"  removed {len(paper_ids)} demo paper(s) from the feed")

    seen_keys, backfill_keys = state.get("seen_keys", []), state.get("backfill_keys", [])
    for key in seen_keys:
        await store.unmark_seen(key)
    for key in backfill_keys:
        await store.unmark_backfill_seen(key, DEFAULT_TENANT_ID)
    print(f"  released {len(seen_keys) + len(backfill_keys)} dedup key(s)")

    context_ids = state.get("context_ids", [])
    for cid in context_ids:
        await store.delete_context(DEFAULT_TENANT_ID, cid)
    # Best-effort index resync: a --live run indexed the context; replay doesn't.
    # Never let this fail the cleanup.
    try:
        await vector_store.build_context_index(await store.list_all_context())
        rebuilt = " and rebuilt the index"
    except Exception as exc:  # noqa: BLE001 - index resync is non-essential
        rebuilt = f" (index resync skipped: {type(exc).__name__})"
    print(f"  removed {len(context_ids)} context item(s){rebuilt}")

    for key, fields in state.get("metric_deltas", {}).items():
        for field, amount in fields.items():
            await r.hincrby(key, field, -amount)
    print(f"  reversed metric deltas: {state.get('metric_deltas', {})}")

    STATE_PATH.unlink()
    print("-" * 70)
    print("done. Ready to run demo_backfill.py again.")
    return 0


async def _amain() -> int:
    parser = argparse.ArgumentParser(description="DEMO: retrospective backfill.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--reset", action="store_true", help="undo the last run")
    group.add_argument(
        "--live",
        action="store_true",
        help="regenerate the dataset via a real backfill (needs API keys)",
    )
    args = parser.parse_args()
    try:
        if args.reset:
            return await reset()
        if args.live:
            return await live()
        return await replay()
    finally:
        await rc.close_redis()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_amain()))
