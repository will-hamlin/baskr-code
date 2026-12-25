"""
Claude classification wrapper.

classify(paper, context_items, matched_context=None) -> tuple[Label, str, str]
  - Builds prompt: cached system (rubric + context corpus) + per-paper user
    suffix, which includes ``matched_context`` — the context item(s) the
    paper's embedding matched most closely (Stage 1 KNN, see screener.py) —
    so the keyword below is grounded in that specific vector match, not just
    the corpus in general.
  - Calls Claude (classify_model, default claude-haiku-4-5) with JSON output
  - Returns (label, reason, keyword): reason is 1-2 sentences explaining the
    flag; keyword is a short (2-4 word) phrase naming the concept that ties
    the paper to the matched context.
  - Raises on parse failure after 2 retries
  - Single-call path: used as the fallback when a batch result won't parse.

classify_batch(items) -> dict[tuple[str, str], tuple[Label, str, str]]
  - items: list of (paper, tenant_id, context_items, matched_context) — one
    entry per (paper, tenant) pair; matched_context is that pair's
    nearest-matched context item(s) from Stage 1 vector search, used to ground
    the returned keyword (see _build_classify_user). Submits ONE Anthropic
    Batch API job covering every tenant's classifications for the tick (the
    central-model cost design), polls to completion, and returns
    {(paper_id, tenant_id): (label, reason, keyword)} for every pair that
    resolved. Batch results are unordered — keyed strictly by custom_id (an
    opaque per-request index; paper/tenant ids may exceed the 64-char
    custom_id limit or contain invalid characters). Prompt caching is split:
    the rubric block is cached once across ALL tenants, each tenant's corpus
    block once per tenant. Parse failures fall back to the synchronous
    classify() (bounded). Raises BatchTimeout if the batch doesn't finish in
    time.

extract_context_from_pdf(text: str) -> list[dict]
  - Given raw PDF text, asks Claude to extract structured context items
    (type: question | finding | assumption | method, text: str)
  - Uses classification_model (Sonnet) — a quality-sensitive one-off, NOT batched.
  - Used by /api/context/pdf upload flow
"""

from __future__ import annotations

import asyncio
import json
import logging

from anthropic import AsyncAnthropic

from .observations import observed
from .config import get_config
from .models import ContextItem, Label, Paper
from .resilience import _is_transient, with_retry

logger = logging.getLogger("baskr.llm")

_MAX_RETRIES = 2  # i.e. 3 total attempts
_PDF_TEXT_LIMIT = 16000  # chars of PDF text sent to Claude


class BatchTimeout(Exception):
    """The Stage-2 classification batch did not finish within the poll budget."""


class ClassificationParseError(ValueError):
    """A response could not be interpreted as a classification."""

_CLASSIFY_SYSTEM = (
    "You are a research screening assistant. Given a paper and a researcher's "
    "context, decide how the paper relates to their work.\n"
    "Papers may be in any language. Judge their original scientific meaning; "
    "always return reason and keyword in English.\n"
    "Labels:\n"
    "  ANSWERS     — directly answers one of the research questions.\n"
    "  EXTENDS     — builds on or extends the research direction.\n"
    "  CONTRADICTS — challenges or contradicts an assumption/finding.\n"
    "  BACKGROUND  — merely related background, no strong signal.\n\n"
    "The user message also lists the context item(s) the paper's embedding "
    "matched most closely (its nearest neighbors by vector similarity). Using "
    "that match plus the paper itself, extract ONE short keyword or phrase "
    '(2-4 words, e.g. "visuomotor policy learning", "prompt caching") naming '
    "the specific concept that ties the paper to the researcher's context — "
    "not a generic restatement of the label.\n\n"
    "Also rate breakthrough_potential 0-100: how likely THIS paper is to enable a "
    "major breakthrough for THIS researcher — because it solves an open problem "
    "they face, contradicts an assumption they rely on, or supplies a capability "
    "they lack. Being merely on the same topic is NOT enough and should score low "
    "(under 30); a paper that directly unlocks their next step scores high.\n\n"
    'Respond with ONLY a JSON object: {"label": "<LABEL>", "reason": "<1-2 sentences>", '
    '"keyword": "<short phrase>", "breakthrough_potential": <int 0-100>}. '
    "No prose, no code fences."
)

_EXTRACT_SYSTEM = (
    "You extract a researcher's working context from a paper they authored or "
    "rely on. Identify the core research questions, key findings, stated "
    "assumptions, and methods.\n"
    "Respond with ONLY a JSON array of objects, each "
    '{"type": "question|finding|assumption|method", "text": "<concise statement>"}. '
    "No prose, no code fences. Aim for 4-10 high-signal items."
)

_VALID_EXTRACT_TYPES = {"question", "finding", "assumption", "method"}

_SUMMARIZE_SYSTEM = (
    "You write the missing abstract for a scientific paper, working only from the "
    "paper's own text. Produce a single dense paragraph (roughly 120-220 words) "
    "covering the paper's objective, methods, and key findings. Use only "
    "information present in the provided text — do not speculate or add outside "
    "knowledge. Respond with ONLY the abstract paragraph: no title, no preamble, "
    "no labels, no code fences."
)

_client: AsyncAnthropic | None = None


def get_client() -> AsyncAnthropic:
    """Lazily-created async Anthropic client singleton."""
    global _client
    if _client is None:
        # Our retry policy owns the request budget; SDK retries would multiply it.
        _client = AsyncAnthropic(api_key=get_config().anthropic_api_key, max_retries=0)
    return _client


def set_client(client: AsyncAnthropic | None) -> None:
    """Override the client (used by tests)."""
    global _client
    _client = client


# ---------------------------------------------------------------------------
# Prompt builders
# ---------------------------------------------------------------------------


def render_corpus(context_items: list[ContextItem]) -> str:
    """Render a context corpus exactly as Stage 2 sees it.

    Public because the flywheel training log fingerprints/snapshots the corpus
    with THIS rendering — the stored snapshot must be byte-identical to the
    prompt block the classifier was given.
    """
    return "\n".join(
        f"- ({c.type.value}) {c.text}" for c in context_items
    ) or "- (none provided)"


def _build_classify_system(context_items: list[ContextItem]) -> list[dict]:
    """Assemble the cached system prefix for classification.

    Two cache breakpoints (central processing model):
      1. The static rubric block — byte-identical for EVERY (paper, tenant) pair,
         so it caches once across the whole multi-tenant batch.
      2. The tenant's FULL context corpus — identical for every paper screened
         for that tenant, so it caches once per tenant.
    Every request in the batch then reads its prefix from cache instead of
    re-paying for it; this is the whole reason batching + caching pays off (and
    why the per-paper KNN top-3 was replaced with the full corpus — a deliberate
    semantic change: the model sees all of the tenant's context, not just the
    three nearest items).

    Note: Haiku's minimum cacheable prefix is 4096 tokens. Blocks smaller than
    that simply won't cache (no error, ``cache_creation_input_tokens: 0``); the
    prompt is still correct, it just doesn't get the discount.
    """
    context_block = render_corpus(context_items)
    return [
        {
            "type": "text",
            "text": _CLASSIFY_SYSTEM,
            # Breakpoint 1: rubric, shared across every tenant's requests.
            "cache_control": {"type": "ephemeral"},
        },
        {
            "type": "text",
            "text": f"RESEARCHER CONTEXT:\n{context_block}",
            # Breakpoint 2: this tenant's corpus, shared across its papers.
            "cache_control": {"type": "ephemeral"},
        },
    ]


def _owned_matches(context_items: list[ContextItem], matched: list[ContextItem] | None) -> list[ContextItem]:
    """A shared vector query must never put another tenant's context in a prompt."""
    owned = {(item.tenant_id, item.id) for item in context_items}
    return [item for item in (matched or []) if (item.tenant_id, item.id) in owned][:3]


def _build_classify_user(
    paper: Paper, matched_context: list[ContextItem] | None = None
) -> str:
    """Per-paper user message: the paper, its nearest-matched context (Stage 1
    vector search — grounds the keyword), and the classify instruction."""
    matched_block = ""
    if matched_context:
        lines = "\n".join(f"- ({c.type.value}) {c.text}" for c in matched_context)
        matched_block = f"\n\nNEAREST-MATCHED CONTEXT (by embedding similarity):\n{lines}"
    return (
        f"PAPER:\nTitle: {paper.title}\n"
        f"Language: {paper.language or 'unknown'}\n"
        f"Abstract: {paper.abstract or '(no abstract available)'}"
        f"{matched_block}\n\n"
        "Classify this paper's relationship to the researcher's context and "
        "give the keyword."
    )


def _build_extract_prompt(text: str) -> str:
    return (
        "Extract the researcher's working context from the following document "
        "text:\n\n" + text[:_PDF_TEXT_LIMIT]
    )


# ---------------------------------------------------------------------------
# Response parsing
# ---------------------------------------------------------------------------


def _text_from_response(resp) -> str:
    """Concatenate text blocks from an Anthropic messages response."""
    parts = []
    for block in resp.content:
        text = getattr(block, "text", None)
        if text:
            parts.append(text)
    return "".join(parts).strip()


def _strip_fences(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("```"):
        # Drop the first fence line and any closing fence.
        lines = raw.splitlines()
        lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    return raw


def _parse_json(raw: str):
    """Parse a JSON object/array from a model response, tolerating fences/slop."""
    cleaned = _strip_fences(raw)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    # Fall back to slicing the outermost object or array.
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = cleaned.find(open_ch)
        end = cleaned.rfind(close_ch)
        if start != -1 and end > start:
            return json.loads(cleaned[start : end + 1])
    raise json.JSONDecodeError("no JSON found", cleaned, 0)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _coerce_score(value: object) -> int | None:
    """Clamp a model-supplied breakthrough_potential to 0-100, or None if absent
    or unparseable. Best-effort — a missing score never fails the classification."""
    if value is None:
        return None
    try:
        return max(0, min(100, int(float(value))))
    except (TypeError, ValueError):
        return None


def _parse_classification(raw: str) -> tuple[Label, str, str, int | None]:
    """Parse a ``{"label", "reason", "keyword", "breakthrough_potential"}`` reply.

    Raises on a missing/invalid label or reason (those are load-bearing).
    ``keyword`` and ``breakthrough_potential`` are best-effort — a model that
    omits them still yields a usable classification (empty keyword / None score)
    rather than failing the whole reply and burning a retry.
    """
    data = _parse_json(raw)
    label = Label(data["label"])
    reason = data["reason"]
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("classification reason must be non-empty text")
    reason = reason.strip()[:1000].rstrip()
    keyword = str(data.get("keyword") or "").strip()
    score = _coerce_score(data.get("breakthrough_potential"))
    return label, reason, keyword, score


@observed("classification")
async def classify(
    paper: Paper,
    context_items: list[ContextItem],
    matched_context: list[ContextItem] | None = None,
    *, model=None,
) -> tuple[Label, str, str, int | None]:
    """Classify a paper against context. Raises ValueError after retries fail.

    Returns ``(label, reason, keyword, breakthrough_potential)``.

    Single-call path (kept for the batch parse-failure fallback). Uses
    ``classify_model`` (Haiku) with the cached rubric+corpus system prefix.
    """
    cfg = get_config()
    client = get_client()
    system = _build_classify_system(context_items)
    user = _build_classify_user(paper, _owned_matches(context_items, matched_context))

    async def attempt():
        resp = await client.messages.create(
            model=model or cfg.classify_model,
            max_tokens=300,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        try:
            return _parse_classification(_text_from_response(resp))
        except (KeyError, ValueError, AttributeError, TypeError) as exc:
            raise ClassificationParseError("classification response is invalid") from exc

    # Malformed output and transient transport failures spend the SAME budget.
    return await with_retry(
        attempt,
        retries=_MAX_RETRIES,
        label="anthropic.classify",
        is_transient=lambda exc: isinstance(exc, ClassificationParseError) or _is_transient(exc),
    )


@observed("classification", batch=True)
async def classify_batch(
    items: list[tuple[Paper, str, list[ContextItem], list[ContextItem]]],
    *, on_submitted=None,
) -> dict[tuple[str, str], tuple[Label, str, str, int | None]]:
    """Classify (paper, tenant) pairs via the Anthropic Batch API (50% cheaper).

    ``items`` holds one entry per (paper, tenant_id, tenant_corpus,
    matched_context) pair — the whole tick's classifications for EVERY tenant
    go into this one submission, so the rubric prompt-cache block is shared
    across all of them and each tenant's corpus block is shared across its
    papers. ``matched_context`` is that pair's nearest-matched context item(s)
    from Stage 1 vector search, used to ground the returned keyword (see
    ``_build_classify_user``).

    Submits ONE batch, polls to completion, and returns
    ``{(paper_id, tenant_id): (label, reason, keyword)}`` for every pair that
    resolved. Results are unordered — always keyed by ``custom_id``, an opaque
    per-request index ("p0", "p1", …): paper/tenant ids can't be embedded
    directly because custom_id is limited to 64 chars of ``[a-zA-Z0-9_-]``.

    Pairs whose batch result won't parse (or errored) are re-queued to a bounded
    synchronous ``classify()`` fallback, since the per-item JSON retry loop can't
    re-call an individual request inside a batch. Pairs still unresolved after
    the fallback are simply omitted from the returned map; the caller decides
    the retry story per pair.

    A timeout after on_submitted leaves the recorded batch for reconciliation.
    """
    if not items:
        return {}

    cfg = get_config()
    client = get_client()

    # custom_id "p{i}" → items[i]; opaque and always within the charset/length
    # limits regardless of paper/tenant id shapes.
    by_custom_id: dict[str, tuple[Paper, str, list[ContextItem], list[ContextItem]]] = {
        f"p{i}": item for i, item in enumerate(items)
    }

    requests = [
        {
            "custom_id": custom_id,
            "params": {
                "model": cfg.classify_model,
                "max_tokens": 300,
                "system": _build_classify_system(ctx),
                "messages": [
                    {"role": "user", "content": _build_classify_user(paper, _owned_matches(ctx, matched))}
                ],
            },
        }
        for custom_id, (paper, _tenant_id, ctx, matched) in by_custom_id.items()
    ]

    batch = await with_retry(
        lambda: client.messages.batches.create(requests=requests),
        label="anthropic.batch.create",
    )

    if on_submitted is not None:
        await on_submitted(batch.id, list(by_custom_id))

    # Poll to completion. asyncio.sleep keeps the event loop free for other work
    # (e.g. Phase-A prefiltering already finished, but the API stays responsive).
    deadline = asyncio.get_event_loop().time() + cfg.batch_poll_timeout_seconds
    while True:
        current = await with_retry(
            lambda: client.messages.batches.retrieve(batch.id),
            label="anthropic.batch.retrieve",
        )
        if current.processing_status == "ended":
            break
        if asyncio.get_event_loop().time() >= deadline:
            logger.warning(
                "classification batch %s timed out after %.0fs (status=%s)",
                batch.id,
                cfg.batch_poll_timeout_seconds,
                current.processing_status,
            )
            raise BatchTimeout(batch.id)
        await asyncio.sleep(cfg.batch_poll_interval_seconds)

    return await read_batch_results(batch.id, by_custom_id)


async def read_batch_results(batch_id, by_custom_id, *, model=None):
    client = get_client()
    cfg = get_config()
    results: dict[tuple[str, str], tuple[Label, str, str, int | None]] = {}
    seen: set[str] = set()
    parse_failures: dict[str, None] = {}

    decoder = await client.messages.batches.results(batch_id)
    async for entry in decoder:
        custom_id = entry.custom_id
        if custom_id not in by_custom_id:
            continue
        paper, tenant_id, _ctx, _matched = by_custom_id[custom_id]
        if custom_id in seen:
            results.pop((paper.id, tenant_id), None)
            parse_failures[custom_id] = None
            continue
        seen.add(custom_id)
        result = entry.result
        if result.type != "succeeded":
            # errored / expired / canceled — retry synchronously below.
            logger.warning("batch %s request %s ended %s", batch_id, custom_id, result.type)
            parse_failures[custom_id] = None
            continue
        try:
            results[(paper.id, tenant_id)] = _parse_classification(
                _text_from_response(result.message)
            )
        except (json.JSONDecodeError, KeyError, ValueError, AttributeError, TypeError):
            parse_failures[custom_id] = None

    # Bounded synchronous fallback for the pairs a batch result couldn't yield.
    from .storage import store
    for custom_id in list(parse_failures)[: cfg.batch_parse_fallback_limit]:
        paper, tenant_id, ctx, matched = by_custom_id[custom_id]
        if await store.erasure_requested(tenant_id):
            continue
        try:
            results[(paper.id, tenant_id)] = await classify(paper, ctx, matched, model=model)
        except Exception:  # noqa: BLE001 — the caller owns the per-pair retry story
            logger.warning(
                "classify fallback failed for paper %s tenant %s",
                paper.id,
                tenant_id,
            )

    return results


_QUESTIONS_SYSTEM = (
    "You read a research lab's context — the topics, prior work, and interests "
    "they've recorded — and articulate the OPEN QUESTIONS or unsolved problems "
    "they are implicitly trying to answer: the kind of result that, if a new paper "
    "delivered it, would be a breakthrough for this lab. Name the concrete obstacle, "
    "not a generic restatement of the topic. Respond with ONLY a JSON array of "
    "short question strings (one sentence each). No prose, no code fences."
)


async def generate_questions(context_items: list[ContextItem], n: int = 4) -> list[str]:
    """Synthesize ``n`` open-question strings from a lab's context (Haiku).

    Powers the auto-question surface (discovery-ranking step 2): the questions are
    embedded into the context index so screening matches papers against the
    problems a lab implies, not just its topics. Best-effort — returns [] on an
    empty corpus or an unparseable reply rather than raising.
    """
    real = [c for c in context_items if not c.auto_generated]
    if not real:
        return []
    cfg = get_config()
    client = get_client()
    corpus = render_corpus(real)
    prompt = (
        f"Lab context:\n{corpus}\n\nWrite {n} open questions this lab is trying to "
        f"answer, as a JSON array of {n} strings."
    )
    try:
        resp = await with_retry(
            lambda: client.messages.create(
                model=cfg.classify_model,
                max_tokens=500,
                system=_QUESTIONS_SYSTEM,
                messages=[{"role": "user", "content": prompt}],
            ),
            label="anthropic.questions",
        )
        data = _parse_json(_text_from_response(resp))
    except Exception:  # noqa: BLE001 — the surface is an enhancement, never load-bearing
        logger.warning("question generation failed")
        return []
    if not isinstance(data, list):
        return []
    out = [str(q).strip() for q in data if str(q).strip()]
    return out[:n]


async def extract_context_from_pdf(text: str) -> list[dict]:
    """Extract structured context items from raw PDF text.

    Returns a list of ``{"type": str, "text": str}`` dicts. Unknown types are
    coerced to ``note``; malformed entries are skipped.
    """
    cfg = get_config()
    client = get_client()
    prompt = _build_extract_prompt(text)

    resp = await with_retry(
        lambda: client.messages.create(
            model=cfg.classification_model,
            max_tokens=1500,
            system=_EXTRACT_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        ),
        label="anthropic.extract",
    )
    data = _parse_json(_text_from_response(resp))
    if not isinstance(data, list):
        raise ValueError("expected a JSON array of context items")

    items: list[dict] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        text_val = str(entry.get("text", "")).strip()
        if not text_val:
            continue
        type_val = str(entry.get("type", "note")).strip().lower()
        if type_val not in _VALID_EXTRACT_TYPES:
            type_val = "note"
        items.append({"type": type_val, "text": text_val})
    return items


async def summarize_to_abstract(paper: Paper, full_text: str) -> str | None:
    """Generate an abstract for a paper from its extracted full text.

    Returns the abstract paragraph, or None if the model returns nothing usable.
    Used by the abstract resolver for papers a source delivered without one.
    """
    if not full_text.strip():
        return None
    cfg = get_config()
    client = get_client()
    prompt = (
        f"Paper title: {paper.title}\n\n"
        "Paper text (may be truncated):\n"
        f"{full_text[: cfg.abstract_summary_text_limit]}\n\n"
        "Write the abstract."
    )
    resp = await with_retry(
        lambda: client.messages.create(
            model=cfg.classification_model,
            max_tokens=400,
            system=_SUMMARIZE_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        ),
        label="anthropic.summarize",
    )
    text = _strip_fences(_text_from_response(resp)).strip()
    return text or None
