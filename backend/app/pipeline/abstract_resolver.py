"""
Abstract resolver for papers a source delivered without an abstract.

Invoked by the screener *only* for abstract-less papers that clear the cheap
title gate, so the work is bounded. Tiered, cheapest first:

  Tier 1 — Europe PMC: fetch the *real* abstract by DOI (or PMID). Free, no LLM.
           Returns (text, synthetic=False).
  Tier 3 — PDF → LLM summary: temporarily fetch the PDF in memory, extract text,
           and summarize it into an abstract. Returns (text, synthetic=True).

(Tier 2, Europe PMC full-text XML → LLM, is intentionally omitted for now: the
gap it would uniquely cover — open-access papers with a PMCID but no abstract and
no PDF — is vanishingly small in practice.)

resolve_abstract never raises: any failure degrades to (None, False) and the
caller falls back to screening on the title, exactly as before this module.
"""

from __future__ import annotations

import logging
import re

import httpx

from .. import llm
from ..config import get_config
from ..models import Paper
from .. import pdf_processing

logger = logging.getLogger("baskr.abstract_resolver")

_EUROPEPMC_SEARCH = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
_PMID_RE = re.compile(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d+)")
_TAG_RE = re.compile(r"<[^>]+>")


def _pmid_from_url(url: str | None) -> str | None:
    """Pull a PubMed PMID out of a landing URL, if present."""
    if not url:
        return None
    m = _PMID_RE.search(url)
    return m.group(1) if m else None


def _clean(text: str | None) -> str | None:
    """Strip markup/whitespace from a fetched abstract; '' becomes None."""
    if not text:
        return None
    cleaned = _TAG_RE.sub("", text).strip()
    return cleaned or None


async def _europepmc_abstract(paper: Paper) -> str | None:
    """Tier 1: fetch a real abstract from Europe PMC by DOI, else PMID."""
    if paper.doi:
        query = f'DOI:"{paper.doi.strip()}"'
    else:
        pmid = _pmid_from_url(paper.url)
        if not pmid:
            return None
        query = f"EXT_ID:{pmid} AND SRC:MED"

    cfg = get_config()
    params = {
        "query": query,
        "format": "json",
        "resultType": "core",
        "pageSize": "1",
    }
    async with httpx.AsyncClient(timeout=cfg.europepmc_timeout_seconds) as client:
        resp = await client.get(_EUROPEPMC_SEARCH, params=params)
        resp.raise_for_status()
        results = resp.json().get("resultList", {}).get("result", [])
    if not results:
        return None
    return _clean(results[0].get("abstractText"))


async def resolve_abstract(paper: Paper) -> tuple[str | None, bool]:
    """Resolve a missing abstract. Returns (abstract, is_synthetic).

    (None, False) means resolution failed; the caller keeps the paper and falls
    back to title-only screening.
    """
    cfg = get_config()
    if not cfg.abstract_resolver_enabled:
        return None, False

    # Tier 1 — real abstract from Europe PMC.
    try:
        real = await _europepmc_abstract(paper)
    except Exception:  # noqa: BLE001 — best-effort; fall through to the PDF tier.
        logger.warning("Europe PMC lookup failed for %s", paper.id)
        real = None
    if real:
        return real, False

    # Tier 3 — summarize the PDF's content via the LLM.
    if paper.pdf_url:
        try:
            text = await pdf_processing.download_text(paper, cfg.abstract_summary_text_limit)
            # PDF buffers have been released before the paid model call.
            if text:
                summary = await llm.summarize_to_abstract(paper, text)
                if summary:
                    return summary, True
        except Exception:  # noqa: BLE001 — never let resolution abort screening.
            logger.warning("PDF summary failed for %s", paper.id)

    return None, False
