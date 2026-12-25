import json
from unittest.mock import AsyncMock

import httpx
import pytest

from app import main
from app.library_import import LibraryUpload, parse
from app.storage import db, store

RIS = 'TY  - JOUR\nTI  - A paper\nAU  - A. Author\nDO  - 10.1/ABC\nAB  - First line\n      continued\nER  - \n'


def test_formats_identity_and_provenance():
    a = parse(LibraryUpload(format='ris', content=RIS), 'lab-a')[0]
    b = parse(LibraryUpload(format='csl-json', content=json.dumps([
        {'title': 'A paper', 'DOI': 'https://doi.org/10.1/abc'}])), 'lab-a')[0]
    assert a.id == b.id and a.type.value == 'note'
    assert 'First line continued' in a.text
    assert parse(LibraryUpload(format='ris', content=RIS), 'lab-b')[0].id != a.id
    assert len(parse(LibraryUpload(format='ris', content=RIS * 2), 'lab-a')) == 1


@pytest.mark.parametrize('value', ['{}', '[]', '[null]', '[{}]', '[{"title":"x","author":["oops"]}]'])
def test_malformed_csl_rejected(value):
    with pytest.raises(ValueError):
        parse(LibraryUpload(format='csl-json', content=value), 'default')


def test_unterminated_and_oversized_ris_rejected():
    for content in [RIS.replace('ER  - ', ''), RIS * 101]:
        with pytest.raises(ValueError):
            parse(LibraryUpload(format='ris', content=content), 'default')


async def test_preview_no_writes_and_import_reports_rebuild_failure(monkeypatch):
    write = AsyncMock(return_value=1)
    monkeypatch.setattr(store, 'import_library_context', write)
    monkeypatch.setattr(main, 'rebuild_context_index', AsyncMock(side_effect=RuntimeError('offline')))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://localhost') as c:
        payload = {'format': 'ris', 'content': RIS}
        assert (await c.post('/api/library/preview', json=payload)).status_code == 200
        write.assert_not_called()
        result = await c.post('/api/library/import', json=payload)
    assert result.json() == {'added': 1, 'duplicates': 0, 'index_status': 'pending_rebuild'}
    assert write.call_args.args[0][0].tenant_id == 'default'


@pytest.mark.integration
async def test_atomic_import_roundtrip_and_idempotency(durable_db):
    upload = LibraryUpload(format='ris', content=RIS)
    for tenant in ['lab-a', 'lab-b']:
        items = parse(upload, tenant)
        assert await db.import_library_context(items) == 1
        assert await db.import_library_context(items) == 0
        assert len(await db.list_context(tenant)) == 1

async def test_import_starts_one_run_for_new_references(monkeypatch):
    run = AsyncMock()
    monkeypatch.setattr(main.backfill, "run_safe", run)
    monkeypatch.setattr(store, "import_library_context", AsyncMock(side_effect=[2, 0]))
    monkeypatch.setattr(main, "rebuild_context_index", AsyncMock())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://localhost") as client:
        for _ in range(2):
            response = await client.post("/api/library/import", json={"format":"csl-json","content":json.dumps([{"title":"one"},{"title":"two"}])})
            assert response.status_code == 200
    run.assert_awaited_once()
    assert run.await_args.args[0].tenant_id == "default"

def test_wrapped_abstract_at_limit():
    import time
    content = "TY  - JOUR\nTI  - Wrapped\nAB  - xx\n" + "x\n" * 7499 + "ER  -\n"
    start = time.monotonic()
    item, = parse(LibraryUpload(format="ris", content=content), "default")
    assert item.text.endswith("xx" + " x" * 7499)
    assert time.monotonic() - start < 1


def test_oversized_ignored_field_rejected():
    content = "TY  - JOUR\nTI  - Wrapped\nZZ  - x\n" + "x\n" * 7500 + "ER  -\n"
    with pytest.raises(ValueError, match="limits"):
        parse(LibraryUpload(format="ris", content=content), "default")
