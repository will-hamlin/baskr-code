import pytest
from app.models import FlaggedPaper, Label, Source
from app.storage import db


@pytest.mark.integration
async def test_restore_is_tenant_scoped_and_returns_to_feed(durable_db):
    p = FlaggedPaper(tenant_id='lab-a', title='P', source=Source.ARXIV, label=Label.ANSWERS, reason='r')
    await db.save_flagged(p)
    await db.dismiss_flagged('lab-a', p.id)
    assert await db.list_flagged('lab-a') == []
    assert not await db.restore_flagged('lab-b', p.id)
    assert await db.restore_flagged('lab-a', p.id)
    assert [row.id for row in await db.list_flagged('lab-a')] == [p.id]
