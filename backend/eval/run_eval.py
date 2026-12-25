#!/usr/bin/env python3
"""
Offline evaluation harness for Baskr's two-stage screening pipeline.

This is a *standalone* async CLI. It is deliberately decoupled from RediSearch /
`vector_store` / redis: Stage 1 is reproduced by embedding the context corpus and
each paper abstract with the real OpenAI embedding model and computing cosine
similarity in numpy, then applying `VECTOR_THRESHOLD` directly. Stage 2 calls the
real async `AsyncAnthropic` client via `app.llm.get_client()`.

It answers three questions against the labeled set in this directory
(`context.json` + `papers.jsonl`, 91 papers / 9 context items):

  1. Stage-1 threshold sweep (embeddings only): at each threshold, what fraction
     of should-flag papers survive the pre-filter -- overall and within the
     `buried` tier -- and how that compares to the `expected_prefilter_pass`
     hypotheses. The near-free, high-value part.
  2. Stage-2 quality: precision / recall / F1 per Label and per difficulty tier,
     across context strategies x models.
  3. Attribution accuracy: does the model name the right context item(s).

Cheap pre-run checks (no billable classification):
  * `--estimate`    : NO API calls at all. Assembles every prompt, counts tokens
                      with a len//4 char heuristic, multiplies by the pricing
                      table, prints projected cost + call counts, exits.
  * `--stage1-only` : embeddings + sweep only (embedding API calls only, no
                      classification). Cheap: ~100 embedding inputs.

A full sweep (both models x all three strategies, attribution on) is ~$1.5.

Enum / name parity with production is intentional: Label / ContextType come from
`app.models`, the classify rubric reuses `app.llm._CLASSIFY_SYSTEM`, JSON parsing
reuses `app.llm._parse_json`, and the embedding + classify model ids come from
`app.config`.

---------------------------------------------------------------------------------
Pricing table (hardcoded, USD per 1M tokens; current as of 2026-07):
  claude-haiku-4-5   : $1  in  / $5  out
  claude-sonnet-4-6  : $3  in  / $15 out
  text-embedding-3-small : $0.02 in
---------------------------------------------------------------------------------
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections import defaultdict
from dataclasses import dataclass, field

# Make `import app...` work when run as `python backend/eval/run_eval.py`.
_HERE = os.path.dirname(os.path.abspath(__file__))
_BACKEND = os.path.dirname(_HERE)
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

import numpy as np  # noqa: E402

from app import llm  # noqa: E402  (real AsyncAnthropic client + rubric + parser)
from app.config import get_config  # noqa: E402
from app.models import ContextItem, ContextType, Label  # noqa: E402

CONTEXT_PATH = os.path.join(_HERE, "context.json")
PAPERS_PATH = os.path.join(_HERE, "papers.jsonl")

# --- Pricing (USD per 1M tokens). See module docstring. -------------------------
PRICING: dict[str, dict[str, float]] = {
    "claude-haiku-4-5": {"in": 1.0, "out": 5.0},
    "claude-sonnet-4-6": {"in": 3.0, "out": 15.0},
}
EMBED_PRICE_PER_1M = 0.02  # text-embedding-3-small, input only

# Short alias -> production model id.
MODEL_ALIASES = {"haiku": "claude-haiku-4-5", "sonnet": "claude-sonnet-4-6"}

# Estimation constants (offline --estimate mode).
_EST_OUTPUT_TOKENS = 150  # assumed completion length per classify call (label +
#                           1-2 sentence reason + a short context_ids list).
_CLASSIFY_MAX_TOKENS = 400  # request cap (production classify uses 300; attribution
#                             output is a touch longer, so give it headroom).

# Which labels mean "flag" (surface to the user) vs. "discard".
FLAG_LABELS = {Label.ANSWERS, Label.EXTENDS, Label.CONTRADICTS}
DISCARD_LABELS = {Label.BACKGROUND}

# Difficulty tiers, in report order.
DIFFICULTIES = ["on_nose", "adjacent", "cross_domain", "buried", "negative"]

STRATEGIES = ["top3", "hybrid", "full"]

# hybrid "pinned" context types: always-included items regardless of similarity.
PINNED_TYPES = {ContextType.ASSUMPTION, ContextType.QUESTION}


def est_tokens(text: str) -> int:
    """Offline token count heuristic: ~4 chars/token."""
    return max(1, len(text) // 4)


# ===========================================================================
# Dataset loading
# ===========================================================================


@dataclass
class Paper:
    """Eval paper record (superset of the production Paper identity fields plus
    the eval-only gold annotations). Kept local so the harness never needs a
    production `Paper` (which pulls in unrelated machinery)."""

    id: str
    source: str
    title: str
    abstract: str
    gold_label: Label
    gold_context_ids: list[str]
    difficulty: str
    expected_prefilter_pass: bool
    rationale: str

    @property
    def should_flag(self) -> bool:
        return self.gold_label in FLAG_LABELS


def _require_dataset() -> None:
    missing = [p for p in (CONTEXT_PATH, PAPERS_PATH) if not os.path.exists(p)]
    if missing:
        names = ", ".join(os.path.basename(p) for p in missing)
        raise SystemExit(
            f"Evaluation dataset not found ({names}). The repository ships no data: "
            "supply your own context.json and papers.jsonl in backend/eval/ "
            "(schema in backend/eval/README.md)."
        )


def load_context() -> list[ContextItem]:
    _require_dataset()
    with open(CONTEXT_PATH) as f:
        data = json.load(f)
    items: list[ContextItem] = []
    for raw in data["context_items"]:
        items.append(
            ContextItem(
                id=raw["id"],
                type=ContextType(raw["type"]),
                text=raw["text"],
            )
        )
    return items


def load_papers(limit: int | None = None) -> list[Paper]:
    papers: list[Paper] = []
    with open(PAPERS_PATH) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            papers.append(
                Paper(
                    id=rec["id"],
                    source=rec["source"],
                    title=rec["title"],
                    abstract=rec["abstract"],
                    gold_label=Label(rec["gold_label"]),
                    gold_context_ids=list(rec["gold_context_ids"]),
                    difficulty=rec["difficulty"],
                    expected_prefilter_pass=bool(rec["expected_prefilter_pass"]),
                    rationale=rec["rationale"],
                )
            )
    if limit is not None:
        papers = papers[:limit]
    return papers


# ===========================================================================
# Embeddings (direct OpenAI client -- no Redis cache, no vector_store)
# ===========================================================================


async def embed_texts(texts: list[str]) -> np.ndarray:
    """Embed a list of strings with the production embedding model, batched at 100.

    Uses a direct AsyncOpenAI client so the harness never touches Redis or the
    RediSearch index. Returns an (N, dims) float32 array in input order.
    """
    from openai import AsyncOpenAI

    cfg = get_config()
    client = AsyncOpenAI(api_key=cfg.openai_api_key)
    out: list[list[float]] = []
    for start in range(0, len(texts), 100):
        chunk = texts[start : start + 100]
        resp = await client.embeddings.create(model=cfg.embedding_model, input=chunk)
        ordered = sorted(resp.data, key=lambda d: d.index)
        out.extend([d.embedding for d in ordered])
    return np.asarray(out, dtype=np.float32)


def cosine_matrix(papers_emb: np.ndarray, ctx_emb: np.ndarray) -> np.ndarray:
    """Row-normalized cosine similarity: (n_papers, n_ctx)."""
    def norm(m: np.ndarray) -> np.ndarray:
        n = np.linalg.norm(m, axis=1, keepdims=True)
        n[n == 0] = 1.0
        return m / n

    return norm(papers_emb) @ norm(ctx_emb).T


# ===========================================================================
# Context selection per strategy
# ===========================================================================


def ranked_context_ids(sims_row: np.ndarray | None, ctx_items: list[ContextItem]) -> list[str]:
    """Context item ids ordered by descending cosine similarity.

    In --estimate mode there are no embeddings (sims_row is None); we fall back to
    corpus order, which yields the correct *sizes* for token counting even though
    the specific items differ from a real similarity ranking.
    """
    if sims_row is None:
        return [c.id for c in ctx_items]
    order = np.argsort(-sims_row)
    return [ctx_items[i].id for i in order]


def select_context(
    strategy: str,
    ctx_items: list[ContextItem],
    sims_row: np.ndarray | None,
) -> list[ContextItem]:
    """Choose the context items shown to the classifier for one paper.

    top3   -> per-paper top-3 by cosine (production pre-full-corpus baseline).
    hybrid -> pinned (ALL assumption + question items, always included) UNION
              top-5 by cosine, deduped, pinned listed first.
    full   -> the entire corpus.
    """
    by_id = {c.id: c for c in ctx_items}
    ranked = ranked_context_ids(sims_row, ctx_items)

    if strategy == "full":
        return list(ctx_items)
    if strategy == "top3":
        return [by_id[cid] for cid in ranked[:3]]
    if strategy == "hybrid":
        pinned = [c for c in ctx_items if c.type in PINNED_TYPES]
        chosen: list[ContextItem] = list(pinned)
        seen = {c.id for c in chosen}
        for cid in ranked[:5]:
            if cid not in seen:
                chosen.append(by_id[cid])
                seen.add(cid)
        return chosen
    raise ValueError(f"unknown strategy {strategy!r}")


# ===========================================================================
# Prompt assembly (mirrors app.llm structure; adds context ids + attribution)
# ===========================================================================

# Reuse the production label rubric verbatim, but strip its trailing JSON
# instruction (the last two sentences) so we can substitute an attribution-aware
# schema. Splitting on the fixed "Respond with ONLY" marker keeps us in sync with
# app.llm._CLASSIFY_SYSTEM if the label definitions change.
_RUBRIC = llm._CLASSIFY_SYSTEM.split("Respond with ONLY")[0].rstrip()

_SCHEMA_WITH_ATTR = (
    'Respond with ONLY a JSON object: '
    '{"label": "<LABEL>", "reason": "<1-2 sentences>", '
    '"context_ids": ["<id>", ...]}. '
    "context_ids lists the ids of the RESEARCHER CONTEXT items this paper "
    "directly relates to (from the bracketed [ctx-N] tags); use [] if none. "
    "No prose, no code fences."
)
_SCHEMA_NO_ATTR = (
    'Respond with ONLY a JSON object: '
    '{"label": "<LABEL>", "reason": "<1-2 sentences>"}. '
    "No prose, no code fences."
)


def build_system(ctx_items: list[ContextItem], attribution: bool) -> list[dict]:
    """System blocks: rubric + schema, then the selected context corpus.

    Context items are rendered WITH their [ctx-N] id so attribution can be scored.
    The corpus block carries cache_control (mirrors production); for the `full`
    strategy this prefix is identical across all papers and caches, matching the
    real batch behavior.
    """
    schema = _SCHEMA_WITH_ATTR if attribution else _SCHEMA_NO_ATTR
    context_block = "\n".join(
        f"- [{c.id}] ({c.type.value}) {c.text}" for c in ctx_items
    ) or "- (none provided)"
    return [
        {"type": "text", "text": f"{_RUBRIC}\n\n{schema}"},
        {
            "type": "text",
            "text": f"RESEARCHER CONTEXT:\n{context_block}",
            "cache_control": {"type": "ephemeral"},
        },
    ]


def build_user(paper: Paper) -> str:
    return (
        f"PAPER:\nTitle: {paper.title}\n"
        f"Abstract: {paper.abstract or '(no abstract available)'}\n\n"
        "Classify this paper's relationship to the researcher's context."
    )


def prompt_char_tokens(system: list[dict], user: str) -> int:
    """Total input token estimate for one classify prompt (offline heuristic)."""
    total = est_tokens(user)
    for block in system:
        total += est_tokens(block["text"])
    return total


# ===========================================================================
# Stage-2 classification (real Anthropic client)
# ===========================================================================


@dataclass
class ClassifyOutput:
    label: Label | None
    reason: str
    context_ids: list[str]
    raw: str
    parse_ok: bool
    error: str | None = None


def _parse_classification(raw: str, attribution: bool) -> ClassifyOutput:
    data = llm._parse_json(raw)  # reuse production tolerant parser
    label = Label(str(data["label"]).strip().upper())
    reason = str(data.get("reason", "")).strip()
    ctx_ids: list[str] = []
    if attribution:
        rawids = data.get("context_ids", [])
        if isinstance(rawids, list):
            ctx_ids = [str(x).strip() for x in rawids if str(x).strip()]
    return ClassifyOutput(label, reason, ctx_ids, raw, parse_ok=True)


async def classify_one(
    paper: Paper,
    ctx_items: list[ContextItem],
    model_id: str,
    attribution: bool,
    sem: asyncio.Semaphore,
    retries: int = 2,
) -> ClassifyOutput:
    """One real classification call, with bounded parse-failure retries."""
    client = llm.get_client()
    system = build_system(ctx_items, attribution)
    user = build_user(paper)
    last_err: str | None = None
    last_raw = ""
    async with sem:
        for _ in range(retries + 1):
            try:
                resp = await client.messages.create(
                    model=model_id,
                    max_tokens=_CLASSIFY_MAX_TOKENS,
                    system=system,
                    messages=[{"role": "user", "content": user}],
                )
                last_raw = llm._text_from_response(resp)
                return _parse_classification(last_raw, attribution)
            except Exception as exc:  # noqa: BLE001
                last_err = f"{type(exc).__name__}: {exc}"
    return ClassifyOutput(None, "", [], last_raw, parse_ok=False, error=last_err)


# ===========================================================================
# Scoring
# ===========================================================================


def _prf(tp: int, fp: int, fn: int) -> dict:
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "precision": precision, "recall": recall, "f1": f1}


def _jaccard(a: list[str], b: list[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa and not sb:
        return 1.0
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def score_variant(
    papers: list[Paper],
    preds: dict[str, ClassifyOutput],
    survives_stage1: dict[str, bool],
    attribution: bool,
) -> dict:
    """Score one (model x strategy x attribution) variant."""
    # Per-label confusion (multiclass over the 4 labels).
    per_label: dict[str, dict] = {}
    for lab in Label:
        tp = fp = fn = 0
        for p in papers:
            pred = preds[p.id].label
            gold = p.gold_label
            if pred == lab and gold == lab:
                tp += 1
            elif pred == lab and gold != lab:
                fp += 1
            elif pred != lab and gold == lab:
                fn += 1
        per_label[lab.value] = _prf(tp, fp, fn)

    # Per-difficulty recall of should-flag papers (caught = predicted a flag label).
    per_difficulty: dict[str, dict] = {}
    for diff in DIFFICULTIES:
        tier = [p for p in papers if p.difficulty == diff]
        should = [p for p in tier if p.should_flag]
        caught = sum(1 for p in should if (preds[p.id].label in FLAG_LABELS))
        per_difficulty[diff] = {
            "n_papers": len(tier),
            "n_should_flag": len(should),
            "caught": caught,
            "recall": (caught / len(should)) if should else None,
        }

    # False-positive rate on the negative tier (should be BACKGROUND/discarded).
    neg = [p for p in papers if p.difficulty == "negative"]
    neg_fp = sum(1 for p in neg if preds[p.id].label in FLAG_LABELS)
    negative_fp_rate = (neg_fp / len(neg)) if neg else None

    # Overall should-flag catch (isolated Stage 2, ignoring the pre-filter).
    should_flag = [p for p in papers if p.should_flag]
    caught_stage2 = sum(1 for p in should_flag if preds[p.id].label in FLAG_LABELS)
    # End-to-end: must ALSO survive Stage 1 at the chosen threshold.
    caught_e2e = sum(
        1
        for p in should_flag
        if preds[p.id].label in FLAG_LABELS and survives_stage1.get(p.id, False)
    )
    n_should = len(should_flag)

    # Exact-label accuracy (all papers) + should-flag exact recall.
    exact_correct = sum(1 for p in papers if preds[p.id].label == p.gold_label)

    # Attribution: mean Jaccard on correctly-flagged papers (should-flag & caught).
    attr_scores: list[float] = []
    if attribution:
        for p in should_flag:
            out = preds[p.id]
            if out.label in FLAG_LABELS:
                attr_scores.append(_jaccard(out.context_ids, p.gold_context_ids))
    attribution_jaccard = (sum(attr_scores) / len(attr_scores)) if attr_scores else None

    parse_failures = sum(1 for p in papers if not preds[p.id].parse_ok)

    return {
        "n_papers": len(papers),
        "parse_failures": parse_failures,
        "exact_label_accuracy": exact_correct / len(papers) if papers else None,
        "per_label": per_label,
        "per_difficulty": per_difficulty,
        "negative_fp_rate": negative_fp_rate,
        "should_flag": {
            "n": n_should,
            "caught_stage2_only": caught_stage2,
            "recall_stage2_only": (caught_stage2 / n_should) if n_should else None,
            "caught_end_to_end": caught_e2e,
            "recall_end_to_end": (caught_e2e / n_should) if n_should else None,
        },
        "attribution_jaccard": attribution_jaccard,
        "n_attribution_scored": len(attr_scores),
    }


# ===========================================================================
# Stage-1 threshold sweep (embeddings only)
# ===========================================================================


def parse_sweep(spec: str) -> list[float]:
    """`lo:hi:step` -> inclusive list of thresholds."""
    lo, hi, step = (float(x) for x in spec.split(":"))
    vals: list[float] = []
    v = lo
    # Guard against float drift on the upper bound.
    while v <= hi + 1e-9:
        vals.append(round(v, 6))
        v += step
    return vals


def stage1_sweep(
    papers: list[Paper],
    top_sim: np.ndarray,  # per-paper top-1 cosine over the corpus
    thresholds: list[float],
) -> list[dict]:
    """For each threshold: should-flag survival (overall + buried) and agreement
    with the expected_prefilter_pass hypotheses."""
    should_idx = [i for i, p in enumerate(papers) if p.should_flag]
    buried_should_idx = [
        i for i, p in enumerate(papers) if p.should_flag and p.difficulty == "buried"
    ]
    rows: list[dict] = []
    for t in thresholds:
        survives = top_sim >= t
        n_should = len(should_idx)
        surv_should = int(sum(survives[i] for i in should_idx))
        n_buried = len(buried_should_idx)
        surv_buried = int(sum(survives[i] for i in buried_should_idx))
        # Agreement with the hypothesis column: does survives==expected?
        agree = sum(
            1 for i, p in enumerate(papers) if bool(survives[i]) == p.expected_prefilter_pass
        )
        rows.append(
            {
                "threshold": t,
                "should_flag_total": n_should,
                "should_flag_survive": surv_should,
                "should_flag_survival_rate": surv_should / n_should if n_should else None,
                "buried_should_total": n_buried,
                "buried_should_survive": surv_buried,
                "buried_should_survival_rate": surv_buried / n_buried if n_buried else None,
                "expected_agreement": agree,
                "expected_agreement_rate": agree / len(papers) if papers else None,
            }
        )
    return rows


# ===========================================================================
# Estimate mode (fully offline -- NO API calls)
# ===========================================================================


def run_estimate(args, papers: list[Paper], ctx_items: list[ContextItem]) -> dict:
    models = [MODEL_ALIASES[m] for m in args.models]
    strategies = args.strategies
    attr_variants = _attr_variants(args.attribution)

    # --- Embedding cost: context corpus + every paper abstract, once. ---
    embed_inputs = [c.text for c in ctx_items] + [p.abstract for p in papers]
    embed_tokens = sum(est_tokens(t) for t in embed_inputs)
    embed_cost = embed_tokens / 1e6 * EMBED_PRICE_PER_1M

    # --- Classification cost: assemble every prompt in the variant matrix. ---
    # Prompt content is model-independent, so compute input tokens per
    # (strategy, attribution) once, then price per model.
    per_combo_input: dict[tuple[str, bool], int] = {}
    for strategy in strategies:
        for attribution in attr_variants:
            total_in = 0
            for p in papers:
                # sims_row=None -> corpus-order stand-in (correct sizes; see
                # ranked_context_ids docstring).
                sel = select_context(strategy, ctx_items, None)
                system = build_system(sel, attribution)
                user = build_user(p)
                total_in += prompt_char_tokens(system, user)
            per_combo_input[(strategy, attribution)] = total_in

    n_calls_per_combo = len(papers)
    combos = [(s, a) for s in strategies for a in attr_variants]
    total_calls = len(models) * len(combos) * n_calls_per_combo

    per_model: dict[str, dict] = {}
    grand_classify_cost = 0.0
    for model_id in models:
        price = PRICING[model_id]
        model_in_tokens = 0
        model_out_tokens = 0
        for (strategy, attribution) in combos:
            in_tok = per_combo_input[(strategy, attribution)]
            out_tok = n_calls_per_combo * _EST_OUTPUT_TOKENS
            model_in_tokens += in_tok
            model_out_tokens += out_tok
        cost = model_in_tokens / 1e6 * price["in"] + model_out_tokens / 1e6 * price["out"]
        grand_classify_cost += cost
        per_model[model_id] = {
            "calls": len(combos) * n_calls_per_combo,
            "input_tokens": model_in_tokens,
            "output_tokens": model_out_tokens,
            "cost_usd": cost,
        }

    result = {
        "mode": "estimate",
        "assumptions": {
            "token_heuristic": "len(text)//4",
            "output_tokens_per_call": _EST_OUTPUT_TOKENS,
            "note": (
                "No prompt-cache discount applied (upper bound). top3/hybrid "
                "context sizes use corpus-order stand-in since embeddings are "
                "skipped in --estimate."
            ),
        },
        "embedding": {
            "inputs": len(embed_inputs),
            "tokens": embed_tokens,
            "cost_usd": embed_cost,
        },
        "classification": {
            "models": models,
            "strategies": strategies,
            "attribution_variants": ["on" if a else "off" for a in attr_variants],
            "calls_per_combo": n_calls_per_combo,
            "combos_per_model": len(combos),
            "total_calls": total_calls,
            "per_model": per_model,
            "cost_usd": grand_classify_cost,
        },
        "total_cost_usd": embed_cost + grand_classify_cost,
    }
    _print_estimate(result)
    return result


def _print_estimate(r: dict) -> None:
    print("\n" + "=" * 74)
    print("OFFLINE COST ESTIMATE  (--estimate: no API calls were made)")
    print("=" * 74)
    a = r["assumptions"]
    print(f"token heuristic       : {a['token_heuristic']}")
    print(f"output tokens/call    : {a['output_tokens_per_call']}")
    print(f"note                  : {a['note']}")

    e = r["embedding"]
    print("\n-- Embeddings (text-embedding-3-small, $0.02/1M in) --")
    print(f"  inputs (ctx+papers) : {e['inputs']}")
    print(f"  tokens              : {e['tokens']:,}")
    print(f"  cost                : ${e['cost_usd']:.4f}")

    c = r["classification"]
    print("\n-- Classification --")
    print(f"  models              : {', '.join(c['models'])}")
    print(f"  strategies          : {', '.join(c['strategies'])}")
    print(f"  attribution variants: {', '.join(c['attribution_variants'])}")
    print(f"  calls per combo     : {c['calls_per_combo']}")
    print(f"  combos per model    : {c['combos_per_model']}")
    print(f"  TOTAL classify calls: {c['total_calls']}")
    print(f"  {'model':<20}{'calls':>8}{'in_tok':>12}{'out_tok':>12}{'cost':>12}")
    for model_id, m in c["per_model"].items():
        print(
            f"  {model_id:<20}{m['calls']:>8}{m['input_tokens']:>12,}"
            f"{m['output_tokens']:>12,}{'$'+format(m['cost_usd'],'.4f'):>12}"
        )
    print(f"  {'classification subtotal':<40}{'$'+format(c['cost_usd'],'.4f'):>32}")

    print("\n" + "-" * 74)
    print(f"  {'PROJECTED TOTAL':<40}{'$'+format(r['total_cost_usd'],'.4f'):>32}")
    print("=" * 74 + "\n")


def _attr_variants(attribution: str) -> list[bool]:
    if attribution == "both":
        return [True, False]
    return [attribution == "on"]


# ===========================================================================
# Report printing (real run)
# ===========================================================================


def print_sweep_table(rows: list[dict], prod_threshold: float) -> None:
    print("\n" + "=" * 78)
    print("STAGE-1 THRESHOLD SWEEP  (embeddings only; should-flag survival)")
    print("=" * 78)
    hdr = f"{'thresh':>8}{'shouldSurv':>14}{'buriedSurv':>16}{'exp.agree':>14}"
    print(hdr)
    print("-" * len(hdr))
    for row in rows:
        t = row["threshold"]
        sr = row["should_flag_survival_rate"]
        br = row["buried_should_survival_rate"]
        ar = row["expected_agreement_rate"]
        mark = "  <- prod" if abs(t - prod_threshold) < 1e-9 else ""
        s_sr = f"{row['should_flag_survive']}/{row['should_flag_total']} ({sr:.0%})"
        s_br = f"{row['buried_should_survive']}/{row['buried_should_total']} ({br:.0%})" if br is not None else "-"
        s_ar = f"{ar:.0%}"
        print(f"{t:>8.2f}{s_sr:>14}{s_br:>16}{s_ar:>14}{mark}")
    print("=" * 78)


def print_variant(model_id: str, strategy: str, attribution: bool, sc: dict) -> None:
    tag = f"{model_id}  x  {strategy}  x  attribution={'on' if attribution else 'off'}"
    print("\n" + "#" * 78)
    print(f"# {tag}")
    print("#" * 78)
    print(f"exact-label accuracy : {sc['exact_label_accuracy']:.1%}   "
          f"parse failures: {sc['parse_failures']}")

    print("\nPer-label precision / recall / F1:")
    print(f"  {'label':<12}{'P':>8}{'R':>8}{'F1':>8}   (tp/fp/fn)")
    for lab, m in sc["per_label"].items():
        print(f"  {lab:<12}{m['precision']:>8.2f}{m['recall']:>8.2f}{m['f1']:>8.2f}"
              f"   ({m['tp']}/{m['fp']}/{m['fn']})")

    print("\nShould-flag recall by difficulty (caught = predicted a flag label):")
    for diff, m in sc["per_difficulty"].items():
        if m["recall"] is None:
            print(f"  {diff:<14} n/a (no should-flag papers)")
        else:
            print(f"  {diff:<14}{m['caught']}/{m['n_should_flag']} ({m['recall']:.0%})")

    fp = sc["negative_fp_rate"]
    print(f"\nnegative-tier false-positive rate : "
          f"{fp:.0%}" if fp is not None else "\nnegative-tier false-positive rate : n/a")

    sf = sc["should_flag"]
    print("\nShould-flag catch:")
    r2 = sf["recall_stage2_only"]
    re = sf["recall_end_to_end"]
    print(f"  Stage-2 only (ignore pre-filter): {sf['caught_stage2_only']}/{sf['n']}"
          f" ({r2:.0%})" if r2 is not None else "  Stage-2 only: n/a")
    print(f"  End-to-end (survive Stage 1 too): {sf['caught_end_to_end']}/{sf['n']}"
          f" ({re:.0%})" if re is not None else "  End-to-end: n/a")
    if r2 is not None and re is not None:
        print(f"  -> pre-filter drops {sf['caught_stage2_only'] - sf['caught_end_to_end']}"
              f" correctly-classified should-flag paper(s)")

    aj = sc["attribution_jaccard"]
    if aj is not None:
        print(f"\nattribution Jaccard (n={sc['n_attribution_scored']}): {aj:.2f}")


# ===========================================================================
# Main run (real: embeddings + optional Stage 2)
# ===========================================================================


async def run(args) -> None:
    ctx_items = load_context()
    papers = load_papers(limit=args.limit)
    print(f"Loaded {len(ctx_items)} context items and {len(papers)} papers.")

    # --- Embeddings + Stage-1 cosine (always, for real runs). ---
    print("Embedding context corpus and paper abstracts ...")
    ctx_emb = await embed_texts([c.text for c in ctx_items])
    paper_emb = await embed_texts([p.abstract for p in papers])
    sims = cosine_matrix(paper_emb, ctx_emb)  # (n_papers, n_ctx)
    top_sim = sims.max(axis=1)  # top-1 cosine per paper

    # --- Stage-1 sweep. ---
    thresholds = parse_sweep(args.sweep)
    sweep_rows = stage1_sweep(papers, top_sim, thresholds)
    print_sweep_table(sweep_rows, args.threshold)

    survives_stage1 = {p.id: bool(top_sim[i] >= args.threshold) for i, p in enumerate(papers)}

    results: dict = {
        "config": {
            "models": [MODEL_ALIASES[m] for m in args.models],
            "strategies": args.strategies,
            "attribution": args.attribution,
            "threshold": args.threshold,
            "sweep": args.sweep,
            "n_papers": len(papers),
            "rubric": args.rubric,
        },
        "stage1_sweep": sweep_rows,
        "per_paper_top_similarity": {p.id: float(top_sim[i]) for i, p in enumerate(papers)},
        "stage1_survivors_at_threshold": survives_stage1,
        "variants": [],
    }

    if args.stage1_only:
        print("\n--stage1-only: skipping Stage-2 classification.")
        _write_out(args, results)
        return

    # --- Stage 2 across the variant matrix. Classify ALL papers regardless of
    #     Stage-1 (measure classifier quality independent of the pre-filter). ---
    models = [MODEL_ALIASES[m] for m in args.models]
    attr_variants = _attr_variants(args.attribution)
    sem = asyncio.Semaphore(args.concurrency)

    for model_id in models:
        for strategy in args.strategies:
            for attribution in attr_variants:
                print(f"\nClassifying: {model_id} x {strategy} x "
                      f"attribution={'on' if attribution else 'off'} "
                      f"({len(papers)} papers) ...")
                tasks = []
                for i, p in enumerate(papers):
                    sel = select_context(strategy, ctx_items, sims[i])
                    tasks.append(
                        classify_one(p, sel, model_id, attribution, sem)
                    )
                outs = await asyncio.gather(*tasks)
                preds = {p.id: outs[i] for i, p in enumerate(papers)}
                sc = score_variant(papers, preds, survives_stage1, attribution)
                print_variant(model_id, strategy, attribution, sc)

                results["variants"].append(
                    {
                        "model": model_id,
                        "strategy": strategy,
                        "attribution": attribution,
                        "scores": sc,
                        "predictions": {
                            p.id: {
                                "gold_label": p.gold_label.value,
                                "gold_context_ids": p.gold_context_ids,
                                "difficulty": p.difficulty,
                                "pred_label": (outs[i].label.value if outs[i].label else None),
                                "pred_reason": outs[i].reason,
                                "pred_context_ids": outs[i].context_ids,
                                "parse_ok": outs[i].parse_ok,
                                "error": outs[i].error,
                                "raw": outs[i].raw,
                                "top_similarity": float(top_sim[i]),
                                "survived_stage1": survives_stage1[p.id],
                            }
                            for i, p in enumerate(papers)
                        },
                    }
                )

    _write_out(args, results)


def _write_out(args, results: dict) -> None:
    with open(args.out, "w") as f:
        json.dump(results, f, indent=2)
    print(f"\nWrote full results to {args.out}")


# ===========================================================================
# CLI
# ===========================================================================


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Offline eval harness for Baskr's two-stage screening pipeline.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--models",
        default="haiku,sonnet",
        help="Comma list of model aliases: haiku,sonnet (default both).",
    )
    p.add_argument(
        "--strategies",
        default=",".join(STRATEGIES),
        help="Comma list of context strategies: top3,hybrid,full (default all).",
    )
    p.add_argument(
        "--attribution",
        choices=["on", "off", "both"],
        default="on",
        help="Request context_ids attribution (on/off), or run both for an A/B.",
    )
    p.add_argument(
        "--threshold",
        type=float,
        default=0.35,
        help="Production Stage-1 cosine threshold for the end-to-end number.",
    )
    p.add_argument(
        "--sweep",
        default="0.20:0.45:0.01",
        help="lo:hi:step for the Stage-1 threshold sweep.",
    )
    p.add_argument(
        "--stage1-only",
        action="store_true",
        help="Embeddings + sweep only; no classification calls.",
    )
    p.add_argument(
        "--estimate",
        action="store_true",
        help="NO API calls: count tokens, project cost, print, exit.",
    )
    p.add_argument("--rubric", choices=("baseline", "recall"), default="baseline", help="Offline experiment rubric; does not change production")
    p.add_argument("--limit", type=int, default=None, help="Only use the first N papers.")
    p.add_argument("--concurrency", type=int, default=8, help="Max in-flight classify calls.")
    p.add_argument("--out", default="results.json", help="Path for full JSON results.")
    return p


def main() -> int:
    global _RUBRIC
    args = build_parser().parse_args()
    if args.rubric == "recall":
        from eval.recall_experiment import RECALL_RUBRIC
        _RUBRIC += "\n" + RECALL_RUBRIC
    args.models = [m.strip() for m in args.models.split(",") if m.strip()]
    args.strategies = [s.strip() for s in args.strategies.split(",") if s.strip()]

    bad_models = [m for m in args.models if m not in MODEL_ALIASES]
    if bad_models:
        print(f"Unknown model alias(es): {bad_models}. Valid: {list(MODEL_ALIASES)}", file=sys.stderr)
        return 2
    bad_strats = [s for s in args.strategies if s not in STRATEGIES]
    if bad_strats:
        print(f"Unknown strategy(ies): {bad_strats}. Valid: {STRATEGIES}", file=sys.stderr)
        return 2

    ctx_items = load_context()
    papers = load_papers(limit=args.limit)

    if args.estimate:
        # Fully offline. No embeddings, no classification -- just token math.
        run_estimate(args, papers, ctx_items)
        return 0

    asyncio.run(run(args))
    return 0


if __name__ == "__main__":
    sys.exit(main())
