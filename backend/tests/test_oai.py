from datetime import datetime, timezone
from unittest.mock import AsyncMock
from xml.sax.saxutils import escape

import httpx
import pytest

from app.models import Source
from app.pipeline import oai, sources
from tests.test_ingestion_loop import patch_pipeline, _only_arxiv


def page(token=None, identifier="hal:1", deleted=False):
    return f'''<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">
    <ListRecords><record><header {('status="deleted"' if deleted else '')}><identifier>{identifier}</identifier></header>
    <metadata><dc:dc><dc:title>Une étude</dc:title><dc:description>&lt;p&gt;Un résultat&lt;/p&gt;</dc:description>
    <dc:language>fra</dc:language><dc:language>eng</dc:language><dc:creator>A. Auteur</dc:creator>
    <dc:identifier>https://doi.org/10.1234/test</dc:identifier><dc:date>2026-09-01</dc:date></dc:dc></metadata>
    </record>{('<resumptionToken>'+escape(token)+'</resumptionToken>') if token else ''}</ListRecords></OAI-PMH>'''


def test_metadata_cleanup_language_and_deleted_records():
    source = oai.HalSource()
    papers, token = source.parse(page())
    assert token is None and len(papers) == 1
    assert papers[0].language == "fr"
    assert papers[0].abstract == "Un résultat"
    assert papers[0].doi == "10.1234/test"
    assert papers[0].id == source.parse(page())[0][0].id
    assert source.parse(page(deleted=True)) == ([], None)


async def test_exclusive_resumption_and_duplicate_records(monkeypatch):
    get = AsyncMock(side_effect=[httpx.Response(200, text=page("opaque&cursor=1")), httpx.Response(200, text=page())])
    monkeypatch.setattr(oai, "_http_get", get)
    monkeypatch.setattr(oai.asyncio, "sleep", AsyncMock())
    source = oai.HalSource()
    assert len(await source.fetch(datetime(2026, 9, 1, tzinfo=timezone.utc))) == 1
    assert get.call_args_list[0].kwargs["params"]["from"] == "2026-09-01"
    assert get.call_args_list[1].kwargs["params"] == {"verb": "ListRecords", "resumptionToken": "opaque&cursor=1"}


async def test_repeated_token_and_page_cap_fail_loudly(monkeypatch):
    monkeypatch.setattr(oai, "_http_get", AsyncMock(return_value=httpx.Response(200, text=page("same"))))
    monkeypatch.setattr(oai.asyncio, "sleep", AsyncMock())
    source = oai.HalSource()
    with pytest.raises(oai.IncompleteHarvest, match="Repeated"):
        await source.fetch(None)
    source.max_pages = 1
    with pytest.raises(oai.IncompleteHarvest, match="budget"):
        await source.fetch(None)


def test_error_response_and_unconfigured_collection():
    assert oai.HalSource().parse('<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><error code="noRecordsMatch"/></OAI-PMH>') == ([], None)
    with pytest.raises(oai.IncompleteHarvest):
        oai.HalSource().parse("<html>unavailable</html>")
    with pytest.raises(ValueError):
        sources.build_source(Source.SCIELO)


async def test_failed_source_does_not_advance_watermark(fake_redis, patch_pipeline, monkeypatch):
    from app.pipeline import ingestion_loop
    from app.storage import redis_client as rc
    await _only_arxiv()
    original = datetime(2026, 9, 1, tzinfo=timezone.utc)
    await rc.get_redis().set("baskr:last_run", original.isoformat())
    def broken(*args):
        raise oai.IncompleteHarvest("incomplete")
    monkeypatch.setattr(sources, "build_source", broken)
    await ingestion_loop.run_once()
    assert await rc.get_last_run() == original
