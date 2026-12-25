from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from app import main
from app.evidence import EvidenceIn
from app.models import ContextItem, FlaggedPaper, Label, Source
from app.storage import db, store


def test_no_implicit_classification_to_evidence_mapping():
    with pytest.raises(ValidationError):
        EvidenceIn(relation='ANSWERS', explanation='x')
    with pytest.raises(ValidationError):
        EvidenceIn(relation='supports', explanation='')


async def test_api_uses_auth_scope_and_reports_missing_pair(monkeypatch):
    write = AsyncMock(return_value=False)
    monkeypatch.setattr(store, 'put_context_evidence', write)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://localhost') as c:
        response = await c.put('/api/context/c/evidence/p', json={'relation': 'uncertain', 'explanation': 'Needs review'})
    assert response.status_code == 404
    assert write.call_args.args[:3] == ('default', 'c', 'p')


@pytest.mark.integration
async def test_evidence_roundtrip_scope_edit_and_pruning(durable_db):
    for tenant in ['lab-a', 'lab-b']:
        await db.add_context(ContextItem(id=tenant, tenant_id=tenant, text='Assumption'))
        await db.save_flagged(FlaggedPaper(id=tenant, tenant_id=tenant, title='Evidence',
                                         source=Source.ARXIV, label=Label.CONTRADICTS, reason='r'))
    assert not await db.put_context_evidence('lab-a', 'lab-b', 'lab-a', 'supports', 'x', None)
    assert not await db.put_context_evidence('lab-a', 'lab-a', 'lab-b', 'supports', 'x', None)
    assert await db.put_context_evidence('lab-a', 'lab-a', 'lab-a', 'supports', 'Initial', None)
    assert await db.put_context_evidence('lab-a', 'lab-a', 'lab-a', 'contradicts', 'Corrected', 'Observed excerpt')
    await durable_db.execute("DELETE FROM flagged_papers WHERE tenant_id = 'lab-a'")
    await db.init_db()
    rows = await db.list_context_evidence('lab-a', 'lab-a')
    assert len(rows) == 1 and rows[0]['relation'] == 'contradicts'
    assert rows[0]['paper_title'] == 'Evidence' and rows[0]['attributed_by'] == 'user'
    assert not await db.delete_context_evidence('lab-b', 'lab-a', 'lab-a')
    await db.delete_context('lab-a', 'lab-a')
    assert await db.list_context_evidence('lab-a', 'lab-a') == []
