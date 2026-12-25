from unittest.mock import AsyncMock

import httpx
import pytest

from app.pipeline import jstage, sources
from app.models import Source


XML = '''<feed xmlns="http://www.w3.org/2005/Atom" xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">
<result><status>0</status></result><opensearch:totalResults>1</opensearch:totalResults>
<entry><article_title><en>Cells</en><ja>細胞</ja></article_title><author><ja><name>著者</name></ja></author>
<article_link><ja>https://www.jstage.jst.go.jp/article/example</ja></article_link><prism:doi>10.1234/cells</prism:doi><pubyear>2026</pubyear></entry></feed>'''


def test_documented_shape_preserves_original_title():
    papers, total, count = jstage.JStageSource.parse(XML)
    assert (total, count) == (1, 1)
    assert papers[0].title == "細胞" and papers[0].language == "ja"
    assert papers[0].published_at is None and papers[0].abstract is None
    assert papers[0].doi == "10.1234/cells" and papers[0].authors == ["著者"]


def test_scope_required_and_api_errors_rejected():
    with pytest.raises(ValueError):
        sources.build_source(Source.JSTAGE)
    with pytest.raises(ValueError):
        jstage.JStageSource.parse(XML.replace("<status>0", "<status>1"))


async def test_fetch_uses_bounded_journal_query(monkeypatch):
    get = AsyncMock(return_value=httpx.Response(200, text=XML))
    monkeypatch.setattr(jstage, "_http_get", get)
    source = sources.build_source(Source.JSTAGE, {"jstage": ["journal"]})
    assert len(await source.fetch(None)) == 1
    assert get.call_args.kwargs["params"]["cdjournal"] == "journal"


async def test_page_cap_is_not_reported_as_complete(monkeypatch):
    get = AsyncMock(return_value=httpx.Response(200, text=XML.replace("totalResults>1<", "totalResults>101<")))
    monkeypatch.setattr(jstage, "_http_get", get)
    with pytest.raises(RuntimeError, match="cap"):
        await jstage.JStageSource(["journal"], max_pages=1).fetch(None)
