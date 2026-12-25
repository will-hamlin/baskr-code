"""Phase 2 (ToS / API citizenship): every outbound scholarly-API request must
carry a self-identifying User-Agent, and PubMed/OpenAlex must carry their
identification params (tool/email, mailto).

Unit-level: the config helpers are pure, and the source fetches are exercised
with a stubbed HTTP layer so we can inspect exactly what would go on the wire.
"""

import pytest

from app.config import Config
from app.pipeline import sources as sources_mod
from app.pipeline.sources import OpenAlexSource, PubMedSource, _add_ncbi_identity


def test_user_agent_with_contact():
    c = Config(contact_email="ops@baskr.example", app_version="1.2.3")
    assert c.polite_email == "ops@baskr.example"
    assert c.user_agent == "baskr/1.2.3 (mailto:ops@baskr.example)"


def test_user_agent_without_contact_is_bare_not_fake():
    c = Config(contact_email="", openalex_mailto="", app_version="1.2.3")
    assert c.polite_email == ""
    assert c.user_agent == "baskr/1.2.3"  # no placeholder mailto


def test_openalex_mailto_falls_back_from_legacy_var():
    c = Config(contact_email="", openalex_mailto="legacy@baskr.example")
    assert c.polite_email == "legacy@baskr.example"


def test_ncbi_identity_tool_always_email_when_configured():
    p: dict = {}
    _add_ncbi_identity(p, Config(contact_email="ops@baskr.example"))
    assert p["tool"] == "baskr"
    assert p["email"] == "ops@baskr.example"


def test_ncbi_identity_tool_only_without_email():
    p: dict = {}
    _add_ncbi_identity(p, Config(contact_email="", openalex_mailto=""))
    assert p["tool"] == "baskr"
    assert "email" not in p


async def test_openalex_fetch_sends_mailto(monkeypatch):
    captured: dict = {}

    async def fake_get(url, params=None):
        captured["params"] = params

        class R:
            def json(self):
                return {"results": []}

        return R()

    monkeypatch.setattr(sources_mod, "_http_get", fake_get)
    monkeypatch.setattr(
        sources_mod, "get_config", lambda: Config(contact_email="ops@baskr.example")
    )
    await OpenAlexSource().fetch(since=None)
    assert captured["params"].get("mailto") == "ops@baskr.example"


async def test_pubmed_fetch_carries_identity_on_both_calls(monkeypatch):
    calls: list[dict] = []

    async def fake_get(url, params=None):
        calls.append(params)

        class R:
            text = "<PubmedArticleSet></PubmedArticleSet>"

            def json(self):
                return {"esearchresult": {"idlist": ["1"]}}

        return R()

    monkeypatch.setattr(sources_mod, "_http_get", fake_get)
    monkeypatch.setattr(
        sources_mod, "get_config", lambda: Config(contact_email="ops@baskr.example")
    )
    await PubMedSource(term="x").fetch(since=None)
    assert len(calls) == 2  # esearch + efetch
    for params in calls:
        assert params["tool"] == "baskr"
        assert params["email"] == "ops@baskr.example"


async def test_http_get_sets_user_agent(monkeypatch):
    captured: dict = {}

    class FakeResp:
        def raise_for_status(self):
            return None

    class FakeClient:
        def __init__(self, *a, **kw):
            captured["headers"] = kw.get("headers")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, params=None):
            return FakeResp()

    monkeypatch.setattr(sources_mod.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(
        sources_mod,
        "get_config",
        lambda: Config(contact_email="ops@baskr.example", app_version="9.9"),
    )
    await sources_mod._http_get("https://example.org/x")
    assert captured["headers"]["User-Agent"] == "baskr/9.9 (mailto:ops@baskr.example)"
