#!/usr/bin/env python3
"""
Standalone validator for the Stage-2 classifier eval dataset.

No pytest, no third-party deps — just the stdlib. Run from anywhere:

    python backend/eval/validate.py

It loads context.json + papers.jsonl, checks every record against the schema,
verifies that gold_context_ids reference real context ids and that gold_label /
context `type` are valid enum values (mirrored from backend/app/models.py), then
prints the coverage table (gold_label x difficulty) and the count of
expected_prefilter_pass == False. Exits non-zero on any error.
"""
from __future__ import annotations

import json
import os
import sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
CONTEXT_PATH = os.path.join(HERE, "context.json")
PAPERS_PATH = os.path.join(HERE, "papers.jsonl")

# --- Enum values mirrored from backend/app/models.py (kept in sync by hand so
#     this script has zero import dependencies and runs in any environment). ---
LABELS = {"ANSWERS", "EXTENDS", "CONTRADICTS", "BACKGROUND"}
CONTEXT_TYPES = {"question", "finding", "assumption", "method", "note"}
SOURCES = {"pubmed", "arxiv", "biorxiv", "medrxiv", "openalex", "chemrxiv"}

# --- Difficulty tiers defined by this dataset (see README.md). ---
DIFFICULTIES = {"on_nose", "adjacent", "cross_domain", "buried", "negative"}

PAPER_FIELDS = {
    "id": str,
    "source": str,
    "title": str,
    "abstract": str,
    "gold_label": str,
    "gold_context_ids": list,
    "difficulty": str,
    "expected_prefilter_pass": bool,
    "rationale": str,
}


def _fail(errors: list[str], msg: str) -> None:
    errors.append(msg)


def _require_dataset() -> None:
    missing = [p for p in (CONTEXT_PATH, PAPERS_PATH) if not os.path.exists(p)]
    if missing:
        names = ", ".join(os.path.basename(p) for p in missing)
        raise SystemExit(
            f"Evaluation dataset not found ({names}). The repository ships no data: "
            "supply your own context.json and papers.jsonl in backend/eval/ "
            "(schema in backend/eval/README.md)."
        )


def load_context(errors: list[str]) -> set[str]:
    _require_dataset()
    with open(CONTEXT_PATH) as f:
        data = json.load(f)
    ids: set[str] = set()
    items = data.get("context_items")
    if not isinstance(items, list) or not items:
        _fail(errors, "context.json: 'context_items' missing or empty")
        return ids
    for i, item in enumerate(items):
        loc = f"context_items[{i}]"
        cid = item.get("id")
        if not cid or not isinstance(cid, str):
            _fail(errors, f"{loc}: missing/invalid 'id'")
            continue
        if cid in ids:
            _fail(errors, f"{loc}: duplicate context id {cid!r}")
        ids.add(cid)
        ctype = item.get("type")
        if ctype not in CONTEXT_TYPES:
            _fail(errors, f"{loc} ({cid}): type {ctype!r} not in {sorted(CONTEXT_TYPES)}")
        if not item.get("text") or not isinstance(item.get("text"), str):
            _fail(errors, f"{loc} ({cid}): missing/invalid 'text'")
    return ids


def load_papers(errors: list[str], context_ids: set[str]) -> list[dict]:
    papers: list[dict] = []
    seen_ids: set[str] = set()
    with open(PAPERS_PATH) as f:
        for lineno, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError as e:
                _fail(errors, f"papers.jsonl:{lineno}: invalid JSON ({e})")
                continue
            loc = f"papers.jsonl:{lineno}"

            # Field presence + type.
            for field, typ in PAPER_FIELDS.items():
                if field not in rec:
                    _fail(errors, f"{loc}: missing field {field!r}")
                elif not isinstance(rec[field], typ):
                    # bool is a subclass of int; guard expected_prefilter_pass explicitly.
                    _fail(errors, f"{loc}: field {field!r} should be {typ.__name__}, "
                                  f"got {type(rec[field]).__name__}")

            pid = rec.get("id")
            if isinstance(pid, str):
                if pid in seen_ids:
                    _fail(errors, f"{loc}: duplicate paper id {pid!r}")
                seen_ids.add(pid)

            # Enum-valued fields.
            if rec.get("source") not in SOURCES:
                _fail(errors, f"{loc} ({pid}): source {rec.get('source')!r} not in {sorted(SOURCES)}")
            if rec.get("gold_label") not in LABELS:
                _fail(errors, f"{loc} ({pid}): gold_label {rec.get('gold_label')!r} not in {sorted(LABELS)}")
            if rec.get("difficulty") not in DIFFICULTIES:
                _fail(errors, f"{loc} ({pid}): difficulty {rec.get('difficulty')!r} not in {sorted(DIFFICULTIES)}")

            # gold_context_ids must reference real context ids.
            gci = rec.get("gold_context_ids")
            if isinstance(gci, list):
                for cid in gci:
                    if cid not in context_ids:
                        _fail(errors, f"{loc} ({pid}): gold_context_ids references unknown id {cid!r}")

            # Non-empty text where it matters.
            for field in ("title", "abstract", "rationale"):
                if isinstance(rec.get(field), str) and not rec[field].strip():
                    _fail(errors, f"{loc} ({pid}): {field!r} is empty")

            # Semantic sanity: a relevant (non-BACKGROUND) label should attribute
            # at least one context item; a BACKGROUND/irrelevant paper may have [].
            if rec.get("gold_label") in {"ANSWERS", "EXTENDS", "CONTRADICTS"} and gci == []:
                _fail(errors, f"{loc} ({pid}): label {rec.get('gold_label')!r} but gold_context_ids is empty")

            papers.append(rec)
    return papers


def print_coverage(papers: list[dict]) -> None:
    labels_order = ["ANSWERS", "EXTENDS", "CONTRADICTS", "BACKGROUND"]
    diff_order = ["on_nose", "adjacent", "cross_domain", "buried", "negative"]
    grid: dict[tuple[str, str], int] = defaultdict(int)
    for p in papers:
        grid[(p["gold_label"], p["difficulty"])] += 1

    col_w = 13
    label_col = "label \\ difficulty"
    header = f"{label_col:<20}" + "".join(f"{d:>{col_w}}" for d in diff_order) + f"{'TOTAL':>{col_w}}"
    print("\nCoverage table (gold_label x difficulty)")
    print("=" * len(header))
    print(header)
    print("-" * len(header))
    for lab in labels_order:
        row = f"{lab:<20}"
        total = 0
        for d in diff_order:
            n = grid[(lab, d)]
            total += n
            row += f"{n:>{col_w}}"
        row += f"{total:>{col_w}}"
        print(row)
    print("-" * len(header))
    footer = f"{'TOTAL':<20}"
    for d in diff_order:
        footer += f"{sum(1 for p in papers if p['difficulty'] == d):>{col_w}}"
    footer += f"{len(papers):>{col_w}}"
    print(footer)
    print("=" * len(header))

    n_false = sum(1 for p in papers if p["expected_prefilter_pass"] is False)
    print(f"\nexpected_prefilter_pass == False : {n_false} / {len(papers)}")
    print("Source distribution:", dict(Counter(p["source"] for p in papers)))
    print("Label distribution :", dict(Counter(p["gold_label"] for p in papers)))


def main() -> int:
    errors: list[str] = []
    context_ids = load_context(errors)
    papers = load_papers(errors, context_ids)

    print(f"Loaded {len(context_ids)} context items and {len(papers)} papers.")

    # Coverage requirement sanity checks (warnings promoted to errors).
    labels_present = {p["gold_label"] for p in papers}
    for lab in LABELS:
        if lab not in labels_present:
            _fail(errors, f"coverage: gold_label {lab!r} not represented in dataset")
    # CONTRADICTS must appear at every non-negative difficulty tier.
    contradicts_tiers = {p["difficulty"] for p in papers if p["gold_label"] == "CONTRADICTS"}
    for tier in ["on_nose", "adjacent", "cross_domain", "buried"]:
        if tier not in contradicts_tiers:
            _fail(errors, f"coverage: no CONTRADICTS example at difficulty {tier!r}")

    if errors:
        print(f"\nFAILED with {len(errors)} error(s):", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1

    print_coverage(papers)
    print("\nOK: all records valid; schema, enum, and coverage checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
