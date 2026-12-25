"""
Multi-source paper fetcher.

Each source implements a common interface:
  fetch(since: datetime) -> list[Paper]

Sources:
  PubMedSource    — NCBI E-utilities API (esearch + efetch, XML)
  ArxivSource     — arXiv API (Atom feed)
  BiorxivSource   — bioRxiv REST details API (Cold Spring Harbor)
  MedrxivSource   — medRxiv REST details API (same CSHL API as bioRxiv)
  OpenAlexSource  — OpenAlex Works API (cursor pagination, open access filter)
  ChemrxivSource  — ChemRxiv engage public API

All results are normalized to the Paper model before returning.
Deduplication by DOI + normalized title happens in the ingestion loop, not here.

Design note: each source separates HTTP I/O (``fetch``) from response parsing
(``parse``, a pure function). Parsers are unit-tested against sample payloads;
the live ``fetch`` paths are exercised only in integration/manual runs.
"""

from __future__ import annotations

import asyncio
import time
from urllib.parse import urlsplit
import logging
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import httpx

from ..config import get_config
from ..models import Paper, Source
from ..resilience import with_retry

logger = logging.getLogger("baskr.sources")

_DEFAULT_PAGE_SIZE = 100
_HTTP_TIMEOUT = 30


# Shared across ticks, including retries and operator-triggered fetches.
_REQUEST_INTERVALS = {"export.arxiv.org": 3.1, "eutils.ncbi.nlm.nih.gov": 0.35,
                      "api.jstage.jst.go.jp": 1.1}
_last_request = {}
_request_locks = {host: asyncio.Lock() for host in _REQUEST_INTERVALS}


async def _http_get(url: str, params: dict | None = None) -> httpx.Response:
    """GET with retry/backoff on transient HTTP faults (timeouts, 429, 5xx).

    A fresh client per attempt keeps connection state from leaking across a
    reconnect. raise_for_status runs inside the retry so retryable status codes
    are actually retried. Every request carries a self-identifying User-Agent
    (deploy playbook Phase 2 / ToS): arXiv asks for a descriptive UA, and it's
    good citizenship for every other source too — set here once for all of them.
    """
    headers = {"User-Agent": get_config().user_agent}

    async def _do() -> httpx.Response:
        async with httpx.AsyncClient(
            timeout=_HTTP_TIMEOUT, follow_redirects=True, headers=headers
        ) as client:
            host = urlsplit(url).hostname
            if host in _request_locks:
                async with _request_locks[host]:
                    delay = _last_request.get(host, 0) + _REQUEST_INTERVALS[host] - time.monotonic()
                    if delay > 0:
                        await asyncio.sleep(delay)
                    _last_request[host] = time.monotonic()
                    resp = await client.get(url, params=params)
            else:
                resp = await client.get(url, params=params)
            resp.raise_for_status()
            return resp

    return await with_retry(_do, label="literature source GET")


def _add_ncbi_identity(params: dict, cfg) -> None:
    """Add NCBI E-utilities identification params in place (ToS, Phase 2).

    `tool` is always sent; `email` and the optional `api_key` are added when
    configured. NCBI uses these to contact us before throttling/blocking.
    """
    params["tool"] = "baskr"
    if cfg.polite_email:
        params["email"] = cfg.polite_email
    if cfg.ncbi_api_key:
        params["api_key"] = cfg.ncbi_api_key


def _safe_parse(parse_fn, payload, source: Source):
    """Run a parser, isolating per-record failures.

    Parsers below build each Paper inside a try/except so one malformed entry is
    skipped rather than discarding the entire batch. This wrapper is the final
    backstop if the whole payload is unparseable (e.g. invalid XML/JSON).
    """
    try:
        return parse_fn(payload)
    except Exception:  # noqa: BLE001
        logger.error("failed to parse %s payload", source.value)
        return []


def _doi_url(doi: str | None) -> str | None:
    """Resolvable landing-page URL from a DOI, or None.

    The doi.org resolver redirects to the publisher's landing page, so this is a
    safe universal fallback when a source doesn't expose a direct landing URL.
    """
    if not doi:
        return None
    return f"https://doi.org/{doi.strip()}"


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    for parser in (
        datetime.fromisoformat,
        lambda s: datetime.strptime(s, "%Y-%m-%d"),
        lambda s: datetime.strptime(s, "%Y/%m/%d"),
    ):
        try:
            return parser(text)
        except (ValueError, TypeError):
            continue
    return None


class PaperSource:
    """Base class. Subclasses set ``name`` and implement ``fetch``."""

    name: Source

    async def fetch(self, since: datetime | None) -> list[Paper]:  # pragma: no cover
        raise NotImplementedError


# ---------------------------------------------------------------------------
# arXiv — Atom feed
# ---------------------------------------------------------------------------

_ATOM_NS = {
    "a": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
}


class ArxivSource(PaperSource):
    name = Source.ARXIV
    BASE = "http://export.arxiv.org/api/query"
    DEFAULT_CATEGORIES = ["q-bio", "cs.LG"]

    def __init__(self, categories: list[str] | None = None, page_size: int = _DEFAULT_PAGE_SIZE):
        self.categories = categories or self.DEFAULT_CATEGORIES
        self.page_size = page_size

    def _search_query(self) -> str:
        # Space-separated " OR " — NOT a literal "+OR+". httpx percent-encodes the
        # param value, so a literal "+" becomes "%2B" and arXiv reads it as a plus
        # character rather than a separator, silently returning zero results.
        # Spaces encode to "+", which is what arXiv expects.
        return " OR ".join(f"cat:{c}" for c in self.categories)

    async def fetch(self, since: datetime | None) -> list[Paper]:
        params = {
            "search_query": self._search_query(),
            "sortBy": "submittedDate",
            "sortOrder": "descending",
            "max_results": str(self.page_size),
        }
        resp = await _http_get(self.BASE, params=params)
        papers = _safe_parse(self.parse, resp.text, Source.ARXIV)
        return _filter_since(papers, since)

    @classmethod
    def parse(cls, xml_text: str) -> list[Paper]:
        root = ET.fromstring(xml_text)
        papers: list[Paper] = []
        for entry in root.findall("a:entry", _ATOM_NS):
            try:
                title = _text(entry.find("a:title", _ATOM_NS))
                if not title:
                    continue
                abstract = _text(entry.find("a:summary", _ATOM_NS))
                authors = [
                    _text(a.find("a:name", _ATOM_NS))
                    for a in entry.findall("a:author", _ATOM_NS)
                ]
                published = _parse_dt(_text(entry.find("a:published", _ATOM_NS)))
                doi = _text(entry.find("arxiv:doi", _ATOM_NS))
                arxiv_id = _text(entry.find("a:id", _ATOM_NS))

                pdf_url = None
                for link in entry.findall("a:link", _ATOM_NS):
                    if link.get("title") == "pdf" or link.get("type") == "application/pdf":
                        pdf_url = link.get("href")
                        break

                papers.append(
                    Paper(
                        title=" ".join(title.split()),
                        abstract=" ".join(abstract.split()) if abstract else None,
                        authors=[a for a in authors if a],
                        source=Source.ARXIV,
                        doi=doi or None,
                        published_at=published,
                        # arXiv's <id> is the /abs/ landing page.
                        url=arxiv_id or _doi_url(doi),
                        pdf_url=pdf_url
                        or (arxiv_id.replace("/abs/", "/pdf/") if arxiv_id else None),
                    )
                )
            except Exception:  # noqa: BLE001 — skip one bad entry, keep the batch
                logger.warning("skipping malformed arXiv entry")
        return papers


# ---------------------------------------------------------------------------
# bioRxiv / medRxiv — Cold Spring Harbor REST details API
# ---------------------------------------------------------------------------


class _CshlSource(PaperSource):
    """Shared base for the Cold Spring Harbor preprint servers.

    bioRxiv and medRxiv expose the *same* details API, differing only in the
    server slug embedded in the request URL and the content host used to build
    PDF links. Subclasses set ``name`` and ``server``; everything else is shared.
    """

    server: str  # "biorxiv" | "medrxiv"

    async def fetch(self, since: datetime | None) -> list[Paper]:
        start = (since or _days_ago(7)).strftime("%Y-%m-%d")
        end = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        url = f"https://api.{self.server}.org/details/{self.server}/{start}/{end}/0/json"
        resp = await _http_get(url)
        return _safe_parse(self.parse, resp.json(), self.name)

    @classmethod
    def parse(cls, payload: dict) -> list[Paper]:
        papers: list[Paper] = []
        for row in payload.get("collection", []):
            try:
                title = row.get("title")
                if not title:
                    continue
                doi = row.get("doi")
                authors = [
                    a.strip() for a in (row.get("authors") or "").split(";") if a.strip()
                ]
                pdf_url = (
                    f"https://www.{cls.server}.org/content/{doi}.full.pdf" if doi else None
                )
                url = (
                    f"https://www.{cls.server}.org/content/{doi}" if doi else _doi_url(doi)
                )
                papers.append(
                    Paper(
                        title=title.strip(),
                        abstract=(row.get("abstract") or "").strip() or None,
                        authors=authors,
                        source=cls.name,
                        doi=doi,
                        published_at=_parse_dt(row.get("date")),
                        url=url,
                        pdf_url=pdf_url,
                    )
                )
            except Exception:  # noqa: BLE001
                logger.warning("skipping malformed %s row", cls.server)
        return papers


class BiorxivSource(_CshlSource):
    name = Source.BIORXIV
    server = "biorxiv"


class MedrxivSource(_CshlSource):
    name = Source.MEDRXIV
    server = "medrxiv"


# ---------------------------------------------------------------------------
# OpenAlex — Works API
# ---------------------------------------------------------------------------


class OpenAlexSource(PaperSource):
    name = Source.OPENALEX
    BASE = "https://api.openalex.org/works"

    def __init__(self, open_access_only: bool = False, page_size: int = _DEFAULT_PAGE_SIZE):
        self.open_access_only = open_access_only
        self.page_size = page_size

    async def fetch(self, since: datetime | None) -> list[Paper]:
        start = (since or _days_ago(2)).strftime("%Y-%m-%d")
        filters = [f"from_publication_date:{start}"]
        if self.open_access_only:
            filters.append("is_oa:true")
        params = {
            "filter": ",".join(filters),
            "per-page": str(min(self.page_size, 200)),
            "sort": "publication_date:desc",
        }
        # mailto → OpenAlex's faster "polite pool" + ToS identification.
        email = get_config().polite_email
        if email:
            params["mailto"] = email
        resp = await _http_get(self.BASE, params=params)
        return _safe_parse(self.parse, resp.json(), Source.OPENALEX)

    @classmethod
    def parse(cls, payload: dict) -> list[Paper]:
        papers: list[Paper] = []
        for work in payload.get("results", []):
            try:
                title = work.get("title") or work.get("display_name")
                if not title:
                    continue
                abstract = _reconstruct_abstract(work.get("abstract_inverted_index"))
                authors = [
                    a.get("author", {}).get("display_name")
                    for a in work.get("authorships", [])
                ]
                loc = work.get("primary_location") or {}
                oa = work.get("open_access") or {}
                pdf_url = loc.get("pdf_url") or oa.get("oa_url")
                doi = work.get("doi")
                if doi and doi.startswith("https://doi.org/"):
                    doi = doi[len("https://doi.org/") :]
                url = loc.get("landing_page_url") or _doi_url(doi)
                papers.append(
                    Paper(
                        title=title.strip(),
                        abstract=abstract,
                        authors=[a for a in authors if a],
                        source=Source.OPENALEX,
                        language=work.get("language"),
                        doi=doi,
                        published_at=_parse_dt(work.get("publication_date")),
                        url=url,
                        pdf_url=pdf_url,
                    )
                )
            except Exception:  # noqa: BLE001
                logger.warning("skipping malformed OpenAlex work")
        return papers


def _reconstruct_abstract(inverted: dict | None) -> str | None:
    if not inverted:
        return None
    positions: list[tuple[int, str]] = []
    for word, idxs in inverted.items():
        for i in idxs:
            positions.append((i, word))
    positions.sort()
    return " ".join(word for _, word in positions) or None


# ---------------------------------------------------------------------------
# ChemRxiv — engage public API
# ---------------------------------------------------------------------------


class ChemrxivSource(PaperSource):
    name = Source.CHEMRXIV
    BASE = "https://chemrxiv.org/engage/chemrxiv/public-api/v1/items"

    def __init__(self, page_size: int = 50):
        self.page_size = page_size

    async def fetch(self, since: datetime | None) -> list[Paper]:
        params = {"limit": str(self.page_size), "sort": "PUBLISHED_DATE_DESC"}
        try:
            resp = await _http_get(self.BASE, params=params)
        except httpx.HTTPStatusError as exc:
            # ChemRxiv's public API now sits behind a Cloudflare bot challenge that
            # a plain HTTP client can't pass (returns 403). Degrade to "no papers"
            # with a single warning rather than raising — keeps it off the error
            # metric and out of the per-tick exception log. Re-raise other statuses.
            if exc.response is not None and exc.response.status_code == 403:
                logger.warning(
                    "ChemRxiv fetch blocked (HTTP 403, likely Cloudflare); "
                    "skipping source this tick"
                )
                self.fetch_error = "blocked"
                return []
            raise
        return _filter_since(_safe_parse(self.parse, resp.json(), Source.CHEMRXIV), since)

    @classmethod
    def parse(cls, payload: dict) -> list[Paper]:
        papers: list[Paper] = []
        for hit in payload.get("itemHits", []):
            try:
                item = hit.get("item", hit)
                title = item.get("title")
                if not title:
                    continue
                authors = [
                    " ".join(filter(None, [a.get("firstName"), a.get("lastName")])).strip()
                    for a in item.get("authors", [])
                ]
                asset = item.get("asset") or {}
                pdf_url = (
                    (asset.get("original") or {}).get("url")
                    if isinstance(asset, dict)
                    else None
                )
                papers.append(
                    Paper(
                        title=title.strip(),
                        abstract=(item.get("abstract") or "").strip() or None,
                        authors=[a for a in authors if a],
                        source=Source.CHEMRXIV,
                        doi=item.get("doi") or None,
                        published_at=_parse_dt(item.get("publishedDate")),
                        url=_doi_url(item.get("doi")),
                        pdf_url=pdf_url,
                    )
                )
            except Exception:  # noqa: BLE001
                logger.warning("skipping malformed ChemRxiv item")
        return papers


# ---------------------------------------------------------------------------
# PubMed — NCBI E-utilities (esearch + efetch)
# ---------------------------------------------------------------------------


class PubMedSource(PaperSource):
    name = Source.PUBMED
    ESEARCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
    EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
    DEFAULT_TERM = "review[pt]"

    def __init__(self, term: str | None = None, retmax: int = _DEFAULT_PAGE_SIZE):
        self.term = term or self.DEFAULT_TERM
        self.retmax = retmax

    async def fetch(self, since: datetime | None) -> list[Paper]:
        cfg = get_config()
        start = (since or _days_ago(2)).strftime("%Y/%m/%d")
        end = datetime.now(timezone.utc).strftime("%Y/%m/%d")
        search_params = {
            "db": "pubmed",
            "term": self.term,
            "datetype": "pdat",
            "mindate": start,
            "maxdate": end,
            "retmax": str(self.retmax),
            "retmode": "json",
        }
        # NCBI ToS identification (deploy playbook Phase 2): `tool` + `email` on
        # every E-utilities request. Respect NCBI's rate guidance too — 3 req/s
        # anonymous, 10 with an api_key; our steady volume is well under, but
        # backfill can burst, so keep an eye on it if that grows.
        _add_ncbi_identity(search_params, cfg)

        sresp = await _http_get(self.ESEARCH, params=search_params)
        ids = sresp.json().get("esearchresult", {}).get("idlist", [])
        if not ids:
            return []
        fetch_params = {"db": "pubmed", "id": ",".join(ids), "retmode": "xml"}
        _add_ncbi_identity(fetch_params, cfg)
        fresp = await _http_get(self.EFETCH, params=fetch_params)
        return _safe_parse(self.parse, fresp.text, Source.PUBMED)

    @classmethod
    def parse(cls, xml_text: str) -> list[Paper]:
        root = ET.fromstring(xml_text)
        papers: list[Paper] = []
        for art in root.findall(".//PubmedArticle"):
            try:
                title = _text(art.find(".//ArticleTitle"))
                if not title:
                    continue
                abstract = " ".join(
                    _text(node) for node in art.findall(".//Abstract/AbstractText")
                ).strip()
                authors = []
                for a in art.findall(".//AuthorList/Author"):
                    last = _text(a.find("LastName"))
                    fore = _text(a.find("ForeName"))
                    name = " ".join(filter(None, [fore, last])).strip()
                    if name:
                        authors.append(name)
                doi = None
                for aid in art.findall(".//ArticleIdList/ArticleId"):
                    if aid.get("IdType") == "doi":
                        doi = _text(aid)
                        break
                year = _text(art.find(".//PubDate/Year"))
                published = _parse_dt(f"{year}-01-01") if year else None
                pmid = _text(art.find(".//MedlineCitation/PMID"))
                url = (
                    f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else _doi_url(doi)
                )
                papers.append(
                    Paper(
                        title=title.strip(),
                        abstract=abstract or None,
                        authors=authors,
                        source=Source.PUBMED,
                        language=_text(art.find(".//Article/Language")),
                        doi=doi,
                        published_at=published,
                        url=url,
                        pdf_url=None,  # PubMed does not host PDFs directly.
                    )
                )
            except Exception:  # noqa: BLE001
                logger.warning("skipping malformed PubMed article")
        return papers


# ---------------------------------------------------------------------------
# Helpers + registry
# ---------------------------------------------------------------------------


def _text(node) -> str:
    """Full text of an XML element including tail-free children, or ''."""
    if node is None:
        return ""
    return "".join(node.itertext()).strip()


def _days_ago(n: int) -> datetime:
    from datetime import timedelta

    return datetime.now(timezone.utc) - timedelta(days=n)


def _filter_since(papers: list[Paper], since: datetime | None) -> list[Paper]:
    """Keep papers published on/after ``since`` (papers with no date are kept)."""
    if since is None:
        return papers
    since_aware = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
    kept = []
    for p in papers:
        if p.published_at is None:
            kept.append(p)
            continue
        pub = p.published_at if p.published_at.tzinfo else p.published_at.replace(tzinfo=timezone.utc)
        if pub >= since_aware:
            kept.append(p)
    return kept


_REGISTRY: dict[Source, type[PaperSource]] = {
    Source.ARXIV: ArxivSource,
    Source.BIORXIV: BiorxivSource,
    Source.MEDRXIV: MedrxivSource,
    Source.OPENALEX: OpenAlexSource,
    Source.CHEMRXIV: ChemrxivSource,
    Source.PUBMED: PubMedSource,
}


def build_source(
    name: Source,
    source_options: dict[str, list[str]] | None = None,
) -> PaperSource:
    """Instantiate a source adapter by enum, applying configured query knobs.

    ``source_options`` is the runtime-mutable dict from Settings (keyed by source
    name string). It takes precedence over env config so users can change categories
    without restarting. Falls back to the env ARXIV_CATEGORIES value, then to the
    ArxivSource class default.
    """
    if name is Source.PUBMED:
        terms = (source_options or {}).get("pubmed") or [get_config().pubmed_query]
        return PubMedSource(term=" OR ".join(terms))
    if name is Source.ARXIV:
        categories = (source_options or {}).get("arxiv") or get_config().arxiv_categories
        return ArxivSource(categories=categories)
    if name in (Source.HAL, Source.SCIELO):
        from .oai import HalSource, ScieloSource
        return HalSource() if name is Source.HAL else ScieloSource()
    if name is Source.JSTAGE:
        from .jstage import JStageSource
        return JStageSource((source_options or {}).get("jstage", []))
    return _REGISTRY[name]()
