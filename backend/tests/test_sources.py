"""Unit tests for source response parsers (pure functions, no network)."""

import httpx
import pytest

from app.config import DEFAULT_SOURCES
from app.models import Source
from app.pipeline import sources as sources_mod
from app.pipeline.sources import (
    ArxivSource,
    BiorxivSource,
    ChemrxivSource,
    MedrxivSource,
    OpenAlexSource,
    PubMedSource,
    _reconstruct_abstract,
    build_source,
)

ARXIV_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/2406.00001v1</id>
    <published>2026-06-20T00:00:00Z</published>
    <title>Deep Learning for Protein Folding</title>
    <summary>  We present a   new method.  </summary>
    <author><name>Ada Lovelace</name></author>
    <author><name>Alan Turing</name></author>
    <arxiv:doi>10.1234/arxiv.1</arxiv:doi>
    <link href="http://arxiv.org/pdf/2406.00001v1" type="application/pdf" title="pdf"/>
  </entry>
</feed>"""


def test_arxiv_parse():
    papers = ArxivSource.parse(ARXIV_XML)
    assert len(papers) == 1
    p = papers[0]
    assert p.title == "Deep Learning for Protein Folding"
    assert p.abstract == "We present a new method."
    assert p.authors == ["Ada Lovelace", "Alan Turing"]
    assert p.source is Source.ARXIV
    assert p.doi == "10.1234/arxiv.1"
    assert p.pdf_url == "http://arxiv.org/pdf/2406.00001v1"


def test_biorxiv_parse():
    payload = {
        "collection": [
            {
                "doi": "10.1101/2026.06.20.123",
                "title": "A bioRxiv preprint",
                "abstract": "Abstract body.",
                "authors": "Smith, J.; Doe, A.",
                "date": "2026-06-20",
            },
            {"title": ""},  # skipped (no title)
        ]
    }
    papers = BiorxivSource.parse(payload)
    assert len(papers) == 1
    p = papers[0]
    assert p.source is Source.BIORXIV
    assert p.doi == "10.1101/2026.06.20.123"
    assert p.authors == ["Smith, J.", "Doe, A."]
    assert p.pdf_url == "https://www.biorxiv.org/content/10.1101/2026.06.20.123.full.pdf"


def test_medrxiv_parse():
    # medRxiv shares the bioRxiv payload shape; only source + content host differ.
    payload = {
        "collection": [
            {
                "doi": "10.1101/2026.06.21.456",
                "title": "A medRxiv preprint",
                "abstract": "Clinical abstract body.",
                "authors": "Roe, J.; Poe, A.",
                "date": "2026-06-21",
            },
        ]
    }
    papers = MedrxivSource.parse(payload)
    assert len(papers) == 1
    p = papers[0]
    assert p.source is Source.MEDRXIV
    assert p.title == "A medRxiv preprint"
    assert p.authors == ["Roe, J.", "Poe, A."]
    assert p.pdf_url == "https://www.medrxiv.org/content/10.1101/2026.06.21.456.full.pdf"


def test_openalex_parse_and_abstract_reconstruction():
    payload = {
        "results": [
            {
                "title": "OA Work",
                "abstract_inverted_index": {"Hello": [0], "world": [1]},
                "authorships": [{"author": {"display_name": "Jane Roe"}}],
                "doi": "https://doi.org/10.5555/oa.1",
                "publication_date": "2026-06-19",
                "primary_location": {"pdf_url": "http://oa/p.pdf"},
                "open_access": {"oa_url": "http://oa/alt.pdf"},
            }
        ]
    }
    papers = OpenAlexSource.parse(payload)
    assert len(papers) == 1
    p = papers[0]
    assert p.abstract == "Hello world"
    assert p.doi == "10.5555/oa.1"  # https prefix stripped
    assert p.authors == ["Jane Roe"]
    assert p.pdf_url == "http://oa/p.pdf"


def test_reconstruct_abstract_orders_by_position():
    inv = {"world": [1], "Hello": [0], "again": [2]}
    assert _reconstruct_abstract(inv) == "Hello world again"
    assert _reconstruct_abstract(None) is None


def test_chemrxiv_parse():
    payload = {
        "itemHits": [
            {
                "item": {
                    "title": "Chem preprint",
                    "abstract": "Chemistry abstract.",
                    "authors": [{"firstName": "Marie", "lastName": "Curie"}],
                    "doi": "10.26434/chemrxiv.1",
                    "publishedDate": "2026-06-18T10:00:00Z",
                    "asset": {"original": {"url": "http://chem/p.pdf"}},
                }
            }
        ]
    }
    papers = ChemrxivSource.parse(payload)
    assert len(papers) == 1
    p = papers[0]
    assert p.title == "Chem preprint"
    assert p.authors == ["Marie Curie"]
    assert p.doi == "10.26434/chemrxiv.1"
    assert p.pdf_url == "http://chem/p.pdf"


PUBMED_XML = """<?xml version="1.0"?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <Article>
        <ArticleTitle>A PubMed Study</ArticleTitle>
        <Abstract>
          <AbstractText Label="BACKGROUND">Part one.</AbstractText>
          <AbstractText Label="RESULTS">Part two.</AbstractText>
        </Abstract>
        <AuthorList>
          <Author><LastName>Franklin</LastName><ForeName>Rosalind</ForeName></Author>
        </AuthorList>
        <PubDate><Year>2026</Year></PubDate>
      </Article>
    </MedlineCitation>
    <PubmedData>
      <ArticleIdList>
        <ArticleId IdType="pubmed">40000000</ArticleId>
        <ArticleId IdType="doi">10.9999/pubmed.1</ArticleId>
      </ArticleIdList>
    </PubmedData>
  </PubmedArticle>
</PubmedArticleSet>"""


def test_pubmed_parse():
    papers = PubMedSource.parse(PUBMED_XML)
    assert len(papers) == 1
    p = papers[0]
    assert p.title == "A PubMed Study"
    assert p.abstract == "Part one. Part two."
    assert p.authors == ["Rosalind Franklin"]
    assert p.doi == "10.9999/pubmed.1"
    assert p.source is Source.PUBMED
    assert p.pdf_url is None


def test_build_source_arxiv_uses_configured_categories(monkeypatch):
    class _Cfg:
        arxiv_categories = ["cs.LG"]

    monkeypatch.setattr(sources_mod, "get_config", lambda: _Cfg())
    src = build_source(Source.ARXIV)
    assert isinstance(src, ArxivSource)
    assert src.categories == ["cs.LG"]


def test_build_source_arxiv_empty_categories_falls_back_to_default(monkeypatch):
    class _Cfg:
        arxiv_categories = []

    monkeypatch.setattr(sources_mod, "get_config", lambda: _Cfg())
    src = build_source(Source.ARXIV)
    assert src.categories == ArxivSource.DEFAULT_CATEGORIES


def test_arxiv_search_query_uses_spaced_or_not_literal_plus():
    # Regression: a literal "+OR+" gets percent-encoded to "%2B...%2B" by httpx,
    # which arXiv treats as plus characters and returns zero results. The query
    # must use spaced " OR " so it encodes to the separator arXiv expects.
    src = ArxivSource(categories=["q-bio", "cs.LG"])
    query = src._search_query()
    assert query == "cat:q-bio OR cat:cs.LG"
    assert "+" not in query


def test_chemrxiv_excluded_from_default_sources():
    # ChemRxiv is behind a Cloudflare bot challenge — kept valid but off by default.
    assert "chemrxiv" not in DEFAULT_SOURCES
    assert "arxiv" in DEFAULT_SOURCES
    assert "openalex" in DEFAULT_SOURCES


async def test_chemrxiv_fetch_returns_empty_on_403(monkeypatch):
    async def blocked(url, params=None):
        req = httpx.Request("GET", url)
        raise httpx.HTTPStatusError(
            "403", request=req, response=httpx.Response(403, request=req)
        )

    monkeypatch.setattr(sources_mod, "_http_get", blocked)
    assert await ChemrxivSource().fetch(None) == []


async def test_chemrxiv_fetch_reraises_non_403(monkeypatch):
    async def server_error(url, params=None):
        req = httpx.Request("GET", url)
        raise httpx.HTTPStatusError(
            "500", request=req, response=httpx.Response(500, request=req)
        )

    monkeypatch.setattr(sources_mod, "_http_get", server_error)
    with pytest.raises(httpx.HTTPStatusError):
        await ChemrxivSource().fetch(None)
