from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import httpx
import pytest

from app import digests, main
from app.models import FlaggedPaper, Label, Source
from app.storage import db, store


def paper(**kwargs):
    return FlaggedPaper(title='<script>alert(1)</script>', reason='<!here> & evidence',
                        source=Source.ARXIV, label=Label.ANSWERS, **kwargs)


async def test_preview_escapes_markup_and_caps(monkeypatch):
    read = AsyncMock(return_value=[paper(url='javascript:alert(1)')] * 51)
    monkeypatch.setattr(store, 'list_digest_papers', read)
    result = await digests.preview('lab-a', 7)
    assert result['count'] == 50 and result['truncated']
    assert '<script>' not in result['html'] and 'javascript:' not in result['html']
    assert result['slack']['blocks'][0]['text']['type'] == 'plain_text'
    assert len(result['slack']['blocks'][0]['text']['text']) < 3000
    assert read.call_args.args[0] == 'lab-a'
    msg = digests.email_message(result, 'from@example.com', 'to@example.com')
    assert msg.is_multipart()


async def test_preview_endpoint_uses_resolved_tenant(monkeypatch):
    read = AsyncMock(return_value=[])
    monkeypatch.setattr(store, 'list_digest_papers', read)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://localhost') as client:
        assert (await client.get('/api/digests/preview?days=2')).status_code == 422
        response = await client.get('/api/digests/preview')
    assert response.status_code == 200 and response.json()['count'] == 0
    assert read.call_args.args[0] == 'default'


async def test_slack_rejects_other_destination():
    with pytest.raises(ValueError):
        await digests.send_slack_once({}, 'https://example.com/services/secret')


@pytest.mark.integration
async def test_digest_window_tenant_and_dismissal(durable_db):
    end = datetime.now(timezone.utc)
    rows = [paper(id='included', tenant_id='lab-a', flagged_at=end-timedelta(hours=1)),
            paper(id='other', tenant_id='lab-b', flagged_at=end-timedelta(hours=1)),
            paper(id='old', tenant_id='lab-a', flagged_at=end-timedelta(days=2)),
            paper(id='dismissed', tenant_id='lab-a', dismissed=True, flagged_at=end-timedelta(hours=1)),
            paper(id='future', tenant_id='lab-a', flagged_at=end)]
    for row in rows:
        await db.save_flagged(row)
    got = await db.list_digest_papers('lab-a', end-timedelta(days=1), end)
    assert [p.id for p in got] == ['included']
