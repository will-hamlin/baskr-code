# Stage-2 Classifier Evaluation Dataset

> **The dataset files are not included in this repository.** Supply your own
> `context.json` and `papers.jsonl` in this directory, following the schema
> below. Both are git-ignored. The runner and validator exit with a clear
> message when they are missing.

A labeled evaluation set format for Baskr's **Stage-2 paper classifier** — the
LLM call in `backend/app/pipeline/screener.py` (`llm.classify` / `classify_batch`)
that assigns each paper a `Label` relative to the user's research-context corpus.

This directory is **schema + validator + runner**. The dataset files are
plain JSON/JSONL; `run_eval.py` is a standalone offline harness that exercises
both screening stages against them (see **Running the eval** below).

## Files

| File | What it is |
|---|---|
| `context.json` | The research program + the ground-truth context corpus (`ContextItem`s). |
| `papers.jsonl` | One candidate paper per line, with gold label + attribution + difficulty. |
| `validate.py` | Standalone stdlib validator; checks schema/enums/references and prints the coverage table. |
| `run_eval.py` | Offline eval harness: Stage-1 threshold sweep (numpy cosine) + Stage-2 classification quality across models × strategies. |
| `README.md` | This file. |

Run the validator any time you edit the data:

```bash
python backend/eval/validate.py
```

It exits non-zero on any schema, enum, reference, or coverage-requirement violation.

## The research program

A translational-neuroscience lab studying **gut microbiome-derived metabolites and
Parkinson's disease (PD) progression** — SCFAs (butyrate) and aromatic uremic
metabolites (p-cresol sulfate), their effect on alpha-synuclein aggregation,
neuroinflammation, and motor decline, probed with a patient fecal cohort and FMT
into A53T alpha-synuclein transgenic mice. The corpus is 9 `ContextItem`s
(`ctx-1` … `ctx-9`). IDs are stable across revisions.

## How this maps to the real models (`backend/app/models.py`)

The fixtures are authored to load **without any field mapping**.

- `context.json → context_items[*]` mirrors **`ContextItem`**: `id`, `type`, `text`.
  `type` uses the exact **`ContextType`** enum values: `question | finding |
  assumption | method | note`. (`embedding_key` / `created_at` are populated by the
  app at ingest and are intentionally omitted here.)
- `papers.jsonl` records carry the real **`Paper`** identity fields — `id`,
  `source`, `title`, `abstract` — where `source` uses the exact **`Source`** enum
  values: `pubmed | arxiv | biorxiv | medrxiv | openalex | chemrxiv`.
- `gold_label` uses the exact **`Label`** enum values: `ANSWERS | EXTENDS |
  CONTRADICTS | BACKGROUND`. These are what the classifier emits and what
  `FlaggedPaper.label` stores; `BACKGROUND` is the default **discard** label
  (`Settings.discard_labels`).
- The remaining paper fields (`gold_context_ids`, `difficulty`,
  `expected_prefilter_pass`, `rationale`) are **eval-only annotations**, not part of
  any production model.

### `papers.jsonl` schema (one JSON object per line)

| Field | Type | Meaning |
|---|---|---|
| `id` | string | Unique paper id (`p001` …). |
| `source` | string (`Source`) | Origin source; varied across all six. |
| `title` | string | Paper title. |
| `abstract` | string | Realistic abstract — the only text the classifier sees. |
| `gold_label` | string (`Label`) | Ground-truth Stage-2 label. |
| `gold_context_ids` | string[] | Context item(s) the paper actually relates to (attribution scoring). `[]` for genuinely irrelevant papers. |
| `difficulty` | string | One of the five tiers below. |
| `expected_prefilter_pass` | bool | **Hypothesis**, not ground truth: does the whole-abstract cosine similarity clear `VECTOR_THRESHOLD` (default 0.35) at Stage 1? |
| `rationale` | string | Why this label/tier — reviewer aid, not model input. |

## The pipeline this exercises

From `screener.py`, each paper flows: **Stage 1** embeds the abstract
(OpenAI `text-embedding-3-small`) and KNN-searches `baskr:idx:context`; if top-K
cosine `< VECTOR_THRESHOLD` (default `0.35`, `config.py`) the paper is **discarded
with no LLM call**. Survivors reach **Stage 2**, where Claude (`CLASSIFY_MODEL`,
default `claude-haiku-4-5`) classifies against the full context corpus and returns
`{label, reason}`. Labels in `discard_labels` (default `BACKGROUND`) are dropped.

`expected_prefilter_pass` encodes an honest guess about that Stage-1 gate. It exists
to **expose whether the cheap pre-filter silently drops buried discoveries** before
the LLM ever sees them — the most important failure mode this set is built to
surface. It is a hypothesis about embedding behavior, so treat disagreement between
`expected_prefilter_pass` and a real run as a *finding about Stage 1*, not a data bug.

## Difficulty tiers

| Tier | Idea | Similarity | Stage-1 pass? |
|---|---|---|---|
| `on_nose` | Squarely on a context item's topic; obvious `ANSWERS`/`EXTENDS`/`CONTRADICTS`. | high | yes |
| `adjacent` | Same domain, neighboring subfield (e.g. microbiome→neuroinflammation in Alzheimer's). Relevant only via a connection. | moderate | yes |
| `cross_domain` | A different field (cardiology, nephrology, cheminformatics, biophysics) whose method/finding transfers. The interesting boundary near threshold. | lower, near 0.35 | mostly yes, some no |
| `buried` | **The most important.** Main subject is largely off-topic, but one clause reports a finding that directly `ANSWERS`/`CONTRADICTS` a context item. Usually `expected_prefilter_pass: false` (13/15). | whole-abstract low | often **no** |
| `negative` | Semantically near the context (passes the vector filter) but genuinely `BACKGROUND` or irrelevant. Measures precision / false positives; includes near-miss distractors. | moderate-high | yes (by design) |

## Coverage

Counts below are produced by `validate.py`. Regenerate them if you edit the data.

### `gold_label` × `difficulty`

| label \ difficulty | on_nose | adjacent | cross_domain | buried | negative | **TOTAL** |
|---|---:|---:|---:|---:|---:|---:|
| ANSWERS      | 3  | 0  | 1  | 7  | 0  | **11** |
| EXTENDS      | 8  | 2  | 5  | 3  | 0  | **18** |
| CONTRADICTS  | 4  | 1  | 1  | 4  | 0  | **10** |
| BACKGROUND   | 0  | 12 | 9  | 1  | 30 | **52** |
| **TOTAL**    | 15 | 15 | 16 | 15 | 30 | **91** |

- **Total papers:** 91
- **`expected_prefilter_pass: false`:** 15 (13 of the 15 `buried` papers + 2 near-threshold `cross_domain` papers, `p043`/`p044`). These are the records that test whether Stage-1 recall is dropping real discoveries.
- **`CONTRADICTS` at every non-negative tier:** on_nose (4), adjacent (1), cross_domain (1), buried (4). Subtle contradictions are the hardest and highest-value cases, so they span the full gradient.
- **Source spread:** pubmed 39, biorxiv 15, medrxiv 14, openalex 14, chemrxiv 6, arxiv 3.
- BACKGROUND dominates because the `adjacent`, `cross_domain`, and `negative` tiers are deliberately full of plausible-but-irrelevant papers — that is the precision test. Among the "relevant" labels the mix is intentionally weighted toward the discovery cases the engine exists to catch.

## ⚠️ Caveat — read before quoting any number

**These gold labels are LLM-authored (by Claude), not human-adjudicated.** The
abstracts are synthetic and the labels reflect an author's judgment, not a
ground-truth panel. Therefore:

- **Valid uses (relative comparison):** A vs B on the *same* set — top-K context vs
  full-corpus context, Haiku vs Sonnet for `CLASSIFY_MODEL`, does attribution
  (`gold_context_ids`) help, prompt/rubric variants — and **exercising the
  difficulty gradient and Stage-1 recall** (especially whether `buried` papers are
  dropped by the pre-filter).
- **Not valid (absolute claims):** Do **not** report an absolute accuracy /
  precision / recall figure for the classifier from this set as if it were truth.
  Absolute performance claims require a human-labeled dataset. Treat every number
  here as a **relative signal and a stress test**, not a benchmark score.

The individual `rationale` fields also encode author intent and may themselves be
arguable — they are review aids, not gospel.

## Running the eval

`run_eval.py` is a standalone async CLI. It is **decoupled from RediSearch**: it
does not touch `vector_store` or redis. Stage 1 is reproduced by embedding the
context corpus + each paper abstract with the real OpenAI model and computing
cosine similarity in **numpy**, then applying the threshold directly. Stage 2
calls the real async `AsyncAnthropic` client via `app.llm.get_client()`. Enum,
rubric, and model-id parity with production is intentional (`Label` / `ContextType`
from `app.models`, rubric from `app.llm._CLASSIFY_SYSTEM`, JSON parsing from
`app.llm._parse_json`, model ids from `app.config`).

```bash
pip install -r backend/requirements-dev.txt   # adds numpy
export OPENAI_API_KEY=...     # embeddings (Stage 1) — NOT needed for --estimate
export ANTHROPIC_API_KEY=...  # classification (Stage 2) — NOT needed for --estimate/--stage1-only

# Cheap pre-run checks (do these first):
python backend/eval/run_eval.py --estimate       # NO API calls at all
python backend/eval/run_eval.py --stage1-only     # embeddings + sweep only (~$0.0002)

# Full run (default: both models × all 3 strategies, attribution on) — ~$1.5:
python backend/eval/run_eval.py --out results.json
```

### Flags

| Flag | Default | Meaning |
|---|---|---|
| `--models` | `haiku,sonnet` | Comma list of aliases → `claude-haiku-4-5` / `claude-sonnet-4-6`. |
| `--strategies` | `top3,hybrid,full` | Which context strategies to run (see below). |
| `--attribution` | `on` | `on` / `off` / `both`. `off` drops `context_ids` from the schema; `both` runs an A/B. |
| `--threshold` | `0.35` | Production Stage-1 cosine floor, used for the **end-to-end** number. |
| `--sweep` | `0.20:0.45:0.01` | `lo:hi:step` for the Stage-1 threshold sweep. |
| `--stage1-only` | off | Embeddings + sweep only; **no** classification calls. |
| `--estimate` | off | **No API calls whatsoever.** Assemble every prompt, count tokens (`len//4`), price it, print, exit. |
| `--limit` | all | Use only the first N papers (smoke runs). |
| `--concurrency` | `8` | Max in-flight classification calls (semaphore). |
| `--out` | `results.json` | Path for the full per-paper JSON results. |

### Context strategies

Each strategy assembles the classify prompt differently; all three use the **same**
structured-output schema requesting `{label, reason, context_ids}` (unless
`--attribution off`), so attribution is scored uniformly.

- **`top3`** — per-paper **top-3** context items by cosine similarity (the
  production baseline before the switch to full-corpus prompt caching).
- **`hybrid`** — **pinned ∪ top-5**, deduped. *Pinned* = **all** context items of
  type `assumption` or `question` (for this corpus: `ctx-1, ctx-2, ctx-4, ctx-6`),
  always included regardless of similarity; then the top-5 items by cosine are
  unioned in. The intuition: a "buried" finding that contradicts a standing
  assumption should still see that assumption even when the abstract's overall
  embedding is far from it.
- **`full`** — the **entire** corpus (what production actually sends today).

### Variant matrix

The run sweeps **models × strategies × attribution-variants**. Stage 2 classifies
**all 91 papers regardless of Stage 1** (so classifier quality is measured
independent of the pre-filter); the end-to-end number then re-applies the
`--threshold` gate. With defaults that is `2 × 3 × 1 = 6` variants, `6 × 91 = 546`
classification calls, plus one embedding pass over 100 inputs.

Per variant the report gives: per-`Label` confusion + precision/recall/F1;
per-`difficulty` should-flag recall; false-positive rate on the `negative` tier;
attribution Jaccard (on correctly-flagged papers); and both the isolated Stage-2
and end-to-end should-flag catch — so the pre-filter's contribution to misses is
explicit. The Stage-1 sweep table reports should-flag survival (overall + buried)
and agreement with the `expected_prefilter_pass` hypotheses at each threshold.

### Pricing & cost

Hardcoded in `run_eval.py` (USD per 1M tokens; current as of 2026-07):

| Model | Input | Output |
|---|---|---|
| `claude-haiku-4-5` | $1 | $5 |
| `claude-sonnet-4-6` | $3 | $15 |
| `text-embedding-3-small` | $0.02 | — |

`--estimate` (fully offline) and `--stage1-only` (embeddings only, ~$0.0002) are
the cheap pre-run checks. A full default sweep is **~$1.5** (dominated by Sonnet).
The `--estimate` projection is an **upper bound**: it applies no prompt-cache
discount and counts `top3`/`hybrid` context at corpus-order-stand-in sizes (real
embeddings are skipped in estimate mode). Representative `--estimate` output:

```
-- Classification --
  models              : claude-haiku-4-5, claude-sonnet-4-6
  strategies          : top3, hybrid, full
  attribution variants: on
  TOTAL classify calls: 546
  model                  calls      in_tok     out_tok        cost
  claude-haiku-4-5         273     171,054      40,950     $0.3758
  claude-sonnet-4-6        273     171,054      40,950     $1.1274
  PROJECTED TOTAL                                                  $1.5034
```
