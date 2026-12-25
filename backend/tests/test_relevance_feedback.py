from unittest.mock import AsyncMock
import httpx
import pytest

from app import main
from app.models import FlaggedPaper, Label, Source
from app.storage import db, store


async def test_feedback_validation_and_scope(monkeypatch):
    write = AsyncMock(return_value=True)
    monkeypatch.setattr(store, 'put_relevance_feedback', write)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://localhost') as c:
        assert (await c.put('/api/papers/p/feedback', json={'relevance': 'relevant', 'reason': '  '})).status_code == 422
        assert (await c.put('/api/papers/p/feedback', json={'relevance': 'irrelevant', 'reason': ' Wrong domain '})).status_code == 200
    assert write.call_args.args == ('default', 'p', 'irrelevant', 'Wrong domain')


@pytest.mark.integration
async def test_feedback_survives_pruning_and_updates_without_duplicate(durable_db):
    p = FlaggedPaper(title='P', tenant_id='lab-a', source=Source.ARXIV, label=Label.ANSWERS, reason='r')
    await db.save_flagged(p)
    assert not await db.put_relevance_feedback('lab-b', p.id, 'relevant', 'yes')
    assert await db.put_relevance_feedback('lab-a', p.id, 'relevant', 'yes')
    assert await db.put_relevance_feedback('lab-a', p.id, 'irrelevant', 'changed after reading')
    await durable_db.execute('DELETE FROM flagged_papers')
    await db.init_db()
    row = await db.get_relevance_feedback('lab-a', p.id)
    assert row['relevance'] == 'irrelevant' and row['paper_title'] == 'P'
    assert await db.get_relevance_feedback('lab-b', p.id) is None

    assert await db.feedback_quality('lab-a') == dict(flagged=1, useful=0, irrelevant=1)
    assert await db.feedback_quality('lab-b') == dict(flagged=0, useful=0, irrelevant=0)


async def test_quality_summary_scopes_rows(fake_db):
    fake_db.training_log[('p', 'default')] = dict(discarded=False, relevance='irrelevant')
    fake_db.training_log[('p', 'other')] = dict(discarded=False, relevance='relevant')
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://localhost') as c:
        response = await c.get('/api/feedback/quality')
    assert response.json() == dict(flagged=1, useful=0, irrelevant=1)
