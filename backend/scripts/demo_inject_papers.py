#!/usr/bin/env python3
"""
============================================================================
 DEMO PAPER INJECTOR  —  NOT FOR PRODUCTION
============================================================================

Throwaway helper that runs a small, fixed set of synthetic papers through
the *real* screening pipeline (embeddings, vector pre-filter, Claude
classification, Redis storage, paper vector index) so the frontend has
something live to render without waiting on real source polling.

Every synthetic paper is DOI-namespaced under ``10.9999/demo-inject.*`` and
titled with a "[DEMO]" prefix so it's obvious in the UI and trivial to find.
The run's exact side effects (paper ids, dedup keys, metric deltas) are
written to ``.demo_state.json`` next to this script so ``demo_reset.py`` can
undo precisely this run — and only this run — without touching real
ingestion data sitting in the same Redis instance.

Usage (run from backend/, with the venv active so `app` imports resolve):
  python scripts/demo_inject_papers.py
  python scripts/demo_reset.py     # undo it afterwards
============================================================================
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models import Paper, Source  # noqa: E402
from app.pipeline import screener  # noqa: E402
from app.pipeline.screener import ScreenStatus  # noqa: E402
from app.storage import redis_client as rc  # noqa: E402
from app.storage import store  # noqa: E402

STATE_PATH = Path(__file__).with_name(".demo_state.json")
DOI_PREFIX = "10.9999/demo-inject"

# On-topic papers: robot learning / RL, matching a robot-learning context
# corpus already seeded via demo_seed_context.py — these should clear the
# vector pre-filter and get classified ANSWERS/EXTENDS/CONTRADICTS.
ON_TOPIC = [
    {
        "title": "[DEMO] Language-Conditioned Guided Policy Search for Bimanual Assembly",
        "abstract": (
            "We extend guided policy search to bimanual manipulation tasks conditioned "
            "on natural-language instructions. A trajectory-centric controller supervises "
            "a deep visuomotor policy that maps raw wrist-camera images and instruction "
            "embeddings directly to joint torques. On a real dual-arm platform, the "
            "learned policy assembles small parts from novel instructions with no "
            "task-specific re-engineering of perception or control, extending prior "
            "single-arm guided policy search results to the bimanual setting."
        ),
    },
    {
        "title": "[DEMO] Off-Policy Correction for Asynchronous Robotic Reinforcement Learning at Scale",
        "abstract": (
            "Asynchronous off-policy actor-critic training lets many robots contribute "
            "experience to one replay buffer, but stale trajectories bias the value "
            "estimate. We introduce a correction term based on the KL divergence between "
            "the behavior and target policies and show it stabilizes training across a "
            "fleet of manipulators learning grasping and insertion concurrently, matching "
            "single-robot sample efficiency while running 8x faster in wall-clock time."
        ),
    },
    {
        "title": "[DEMO] Contradicting Sample Efficiency Claims in Soft Actor-Critic Manipulation Benchmarks",
        "abstract": (
            "Soft Actor-Critic is widely reported as the most sample-efficient method for "
            "continuous-control manipulation. Re-running the standard benchmark suite with "
            "matched hyperparameter budgets and five times more seeds, we find no "
            "statistically significant advantage over a well-tuned deterministic "
            "policy-gradient baseline on 6 of 8 tasks, and argue prior comparisons "
            "under-report variance across random seeds and initial states."
        ),
    },
    {
        "title": "[DEMO] Tactile-Conditioned Diffusion Policies for Deformable Object Manipulation",
        "abstract": (
            "We train a diffusion policy conditioned on multi-fingered tactile sensing to "
            "manipulate deformable, contact-rich objects such as cables and fabric. The "
            "policy is learned end-to-end from human teleoperation demonstrations, "
            "without hand-engineered contact models, and generalizes to unseen cable "
            "geometries in real-robot cable-routing trials."
        ),
    },
    {
        "title": "[DEMO] Vision-Language-Action Transformers for Long-Horizon Kitchen Tasks",
        "abstract": (
            "We scale a transformer-based vision-language-action model to long-horizon "
            "kitchen manipulation, tokenizing continuous actions with a learned discrete "
            "codebook. Trained on a large heterogeneous demonstration dataset spanning "
            "many robot embodiments, the model completes multi-step tasks such as "
            "plating and cleanup from a single language instruction, extending prior "
            "robot transformer work to substantially longer task horizons."
        ),
    },
]

# Off-topic papers: unrelated fields, expected to be discarded (either at the
# cheap vector pre-filter or as LLM-classified BACKGROUND).
OFF_TOPIC = [
    {
        "title": "[DEMO] Metallicity Gradients in Dwarf Spheroidal Galaxies from Multi-Object Spectroscopy",
        "abstract": (
            "We present multi-object spectroscopy of red giant branch stars in four "
            "dwarf spheroidal satellites of the Milky Way, deriving radial metallicity "
            "gradients and comparing them to chemical evolution models of early, bursty "
            "star formation followed by supernova-driven gas loss."
        ),
    },
    {
        "title": "[DEMO] Marginalia and Reader Annotation Practices in Fifteenth-Century Devotional Manuscripts",
        "abstract": (
            "Surveying marginal annotations across forty devotional manuscripts held in "
            "regional English archives, we characterize how lay readers personalized "
            "printed and hand-copied prayer books, arguing that annotation density "
            "correlates with manuscript provenance more strongly than with liturgical "
            "content."
        ),
    },
    {
        "title": "[DEMO] A Randomized Trial of Soil Amendment Timing on Late-Season Tomato Yield",
        "abstract": (
            "In a two-season randomized field trial, we compare early- versus "
            "late-season compost amendment timing on indeterminate tomato cultivars, "
            "finding a modest yield benefit from late-season nitrogen supplementation "
            "that does not offset the added labor cost under current commodity prices."
        ),
    },
]


@dataclass
class RunState:
    paper_ids: list[str] = field(default_factory=list)
    dedup_keys: list[str] = field(default_factory=list)
    # Top-level counters this script must increment itself (screener.screen()
    # doesn't touch these — that's normally ingestion_loop's job).
    metric_deltas: dict[str, int] = field(default_factory=dict)
    # Fine-grained counters screener.screen() ALREADY incremented directly in
    # Redis as a side effect of screening. Tracked here (not re-applied) so
    # demo_reset.py knows exactly how much to subtract back out.
    already_applied_metric_deltas: dict[str, int] = field(default_factory=dict)
    label_deltas: dict[str, int] = field(default_factory=dict)
    source_deltas: dict[str, int] = field(default_factory=dict)
    ran_at: str = ""


def _bump(d: dict[str, int], key: str, amount: int = 1) -> None:
    d[key] = d.get(key, 0) + amount


async def main() -> int:
    if STATE_PATH.exists():
        print(
            f"! {STATE_PATH.name} already exists — a prior demo run wasn't reset.\n"
            f"  Run scripts/demo_reset.py first, then re-run this script.",
            file=sys.stderr,
        )
        return 1

    papers = [
        Paper(
            title=item["title"],
            abstract=item["abstract"],
            authors=["Demo Author"],
            source=Source.ARXIV,
            doi=f"{DOI_PREFIX}.{i:03d}",
            published_at=datetime.now(timezone.utc),
            url=f"https://example.invalid/demo/{i:03d}",
        )
        for i, item in enumerate([*ON_TOPIC, *OFF_TOPIC], start=1)
    ]

    state = RunState(ran_at=datetime.now(timezone.utc).isoformat())

    print("=" * 64)
    print(" DEMO PAPER INJECTOR - running synthetic papers through the pipeline")
    print(f"   {len(papers)} papers ({len(ON_TOPIC)} on-topic, {len(OFF_TOPIC)} off-topic)")
    print("=" * 64)

    for paper in papers:
        dedup_key = paper.dedup_key()
        newly_marked = await store.mark_seen(dedup_key)
        if newly_marked:
            state.dedup_keys.append(dedup_key)

        result = await screener.screen(paper)
        # Screening can reuse the id that this paper had in an earlier run.
        state.paper_ids.append(result.paper.id if result.paper else paper.id)

        label = f" [{result.paper.label.value}]" if result.paper else ""
        print(f"  - {paper.title[:70]!r:<72} -> {result.status.value}{label}")

        if result.status is ScreenStatus.FLAGGED:
            _bump(state.metric_deltas, "papers_flagged")
            _bump(state.metric_deltas, "papers_scanned")
            if result.paper:
                # screener.screen() already called incr_label/incr_source directly.
                _bump(state.label_deltas, result.paper.label.value)
                _bump(state.source_deltas, paper.source.value)
        elif result.status in (ScreenStatus.DISCARDED_PREFILTER, ScreenStatus.DISCARDED_LLM):
            _bump(state.metric_deltas, "papers_scanned")
            _bump(state.metric_deltas, "papers_discarded")
            # screener.screen() already incremented this field directly; just
            # track it so demo_reset.py can subtract it back out.
            _bump(state.already_applied_metric_deltas, result.status.value)
        else:  # ERROR
            _bump(state.metric_deltas, "errors")
            # Let a genuinely-failed paper retry on the next real tick.
            await store.unmark_seen(dedup_key)
            if dedup_key in state.dedup_keys:
                state.dedup_keys.remove(dedup_key)

    for field_name, amount in state.metric_deltas.items():
        await rc.incr_metric(field_name, amount)

    STATE_PATH.write_text(json.dumps(asdict(state), indent=2))

    flagged = state.metric_deltas.get("papers_flagged", 0)
    print("-" * 64)
    print(f"done: {flagged}/{len(papers)} flagged, state saved -> {STATE_PATH.name}")
    print("Check the frontend (welcome / flagged / search) to see them.")
    print("Run scripts/demo_reset.py to clean up before re-running.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
