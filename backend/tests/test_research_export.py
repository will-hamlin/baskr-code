import io
import json
import zipfile
from unittest.mock import AsyncMock

import httpx
import pytest

from app import main
from app.models import FlaggedPaper, Label, Source
from app.research_export import export
from app.storage import db, store


def paper(**kwargs):
    return FlaggedPaper(title='<img src=x> [click](javascript:foo)', source=Source.ARXIV,
                        label=Label.EXTENDS, reason='Useful test', **kwargs)


def test_zip_safe_names_and_explicit_synthetic_abstract():
    p = paper(id='../../danger', abstract='Summary', abstract_synthetic=True)
    data, media, _ = export([p], 'markdown-zip')
    assert media == 'application/zip'
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert all('..' not in name for name in z.namelist())
        note = z.read(next(name for name in z.namelist() if name.startswith('papers/'))).decode()
        assert '<img' not in note and 'machine-generated summary' in note
        assert 'abstract' not in json.loads(z.read('references.json'))[0]


async def test_api_missing_ids_fail_without_partial_export(monkeypatch):
    read = AsyncMock(return_value=[])
    monkeypatch.setattr(store, 'export_archive', read)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://localhost') as c:
        assert (await c.post('/api/papers/export', json={'paper_ids': ['other']})).status_code == 404
        assert (await c.post('/api/papers/export', json={'paper_ids': []})).status_code == 422
    assert read.call_args.args == ('default', ['other'])


@pytest.mark.integration
async def test_export_archive_does_not_cross_tenants(durable_db):
    for tenant in ['lab-a', 'lab-b']:
        p = paper(id=tenant, tenant_id=tenant)
        await db.save_flagged(p)
        await db.save_to_archive(tenant, p.id)
    rows = await db.export_archive('lab-a', ['lab-a', 'lab-b'])
    assert [p.id for p in rows] == ['lab-a']
