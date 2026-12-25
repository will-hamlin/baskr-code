from types import SimpleNamespace

from app import llm
from app.models import Paper, Source
from app.pipeline import abstract_resolver as ar
from app import pdf_processing


def _paper(**kw):
    base = dict(title="T", source=Source.OPENALEX, doi="10.1/x")
    base.update(kw)
    return Paper(**base)


# --- pure helpers -----------------------------------------------------------


def test_pmid_from_url():
    assert ar._pmid_from_url("https://pubmed.ncbi.nlm.nih.gov/12345/") == "12345"
    assert ar._pmid_from_url("https://doi.org/10.1/x") is None
    assert ar._pmid_from_url(None) is None


def test_clean_strips_tags_and_whitespace():
    assert ar._clean("  <i>hi</i> there ") == "hi there"
    assert ar._clean("") is None
    assert ar._clean(None) is None


# --- Europe PMC parsing (Tier 1) -------------------------------------------


def _fake_httpx(payload):
    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return payload

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, params=None):
            return FakeResp()

    return FakeClient


async def test_europepmc_parses_abstract(monkeypatch):
    payload = {"resultList": {"result": [{"abstractText": "<p>Hello</p> world"}]}}
    monkeypatch.setattr(ar.httpx, "AsyncClient", _fake_httpx(payload))
    assert await ar._europepmc_abstract(_paper(doi="10.1/x")) == "Hello world"


async def test_europepmc_no_results_returns_none(monkeypatch):
    monkeypatch.setattr(ar.httpx, "AsyncClient", _fake_httpx({"resultList": {"result": []}}))
    assert await ar._europepmc_abstract(_paper(doi="10.1/x")) is None


async def test_europepmc_skips_when_no_doi_or_pmid(monkeypatch):
    # No DOI and a non-PubMed URL → no query is issued (and no HTTP needed).
    def explode(*a, **k):
        raise AssertionError("should not hit the network")

    monkeypatch.setattr(ar.httpx, "AsyncClient", explode)
    p = Paper(title="T", source=Source.OPENALEX, url="https://doi.org/10/x")
    assert await ar._europepmc_abstract(p) is None


# --- resolve_abstract tiering ----------------------------------------------


async def test_tier1_real_abstract_wins(monkeypatch):
    async def fake_epmc(paper):
        return "real abstract"

    monkeypatch.setattr(ar, "_europepmc_abstract", fake_epmc)
    text, synthetic = await ar.resolve_abstract(_paper())
    assert (text, synthetic) == ("real abstract", False)


async def test_tier3_pdf_summary_fallback(monkeypatch):
    async def no_epmc(paper):
        return None

    async def fake_dl(paper, max_chars):
        return "body text"

    async def fake_sum(paper, text):
        return "generated abstract"

    monkeypatch.setattr(ar, "_europepmc_abstract", no_epmc)
    monkeypatch.setattr(pdf_processing, "download_text", fake_dl)
    monkeypatch.setattr(llm, "summarize_to_abstract", fake_sum)
    text, synthetic = await ar.resolve_abstract(_paper(pdf_url="http://x/y.pdf"))
    assert (text, synthetic) == ("generated abstract", True)


async def test_tier1_error_falls_through_to_tier3(monkeypatch):
    async def boom(paper):
        raise RuntimeError("europepmc down")

    async def fake_dl(paper, max_chars):
        return "body text"

    async def fake_sum(paper, text):
        return "gen"

    monkeypatch.setattr(ar, "_europepmc_abstract", boom)
    monkeypatch.setattr(pdf_processing, "download_text", fake_dl)
    monkeypatch.setattr(llm, "summarize_to_abstract", fake_sum)
    text, synthetic = await ar.resolve_abstract(_paper(pdf_url="http://x"))
    assert (text, synthetic) == ("gen", True)


async def test_all_tiers_fail_returns_none(monkeypatch):
    async def no_epmc(paper):
        return None

    async def no_pdf(paper, max_chars):
        return None

    monkeypatch.setattr(ar, "_europepmc_abstract", no_epmc)
    monkeypatch.setattr(pdf_processing, "download_text", no_pdf)
    text, synthetic = await ar.resolve_abstract(_paper(pdf_url="http://x"))
    assert (text, synthetic) == (None, False)


async def test_disabled_resolver_is_noop(monkeypatch):
    monkeypatch.setattr(
        ar, "get_config", lambda: SimpleNamespace(abstract_resolver_enabled=False)
    )
    assert await ar.resolve_abstract(_paper()) == (None, False)
