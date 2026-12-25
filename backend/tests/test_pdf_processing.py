import asyncio
from io import BytesIO
from unittest.mock import AsyncMock

import fitz
import httpx
import pytest
import pytest_asyncio
from fastapi import UploadFile

from app import public_fetch, config, llm, pdf_processing as pdf
from app.models import FlaggedPaper, Label, Paper, Source
from app.pipeline import abstract_resolver
from app.storage import store


@pytest_asyncio.fixture
async def client(fake_redis, monkeypatch):
    from app import main
    from app.pipeline import backfill, questions
    monkeypatch.setattr(main, "rebuild_context_index", AsyncMock())
    monkeypatch.setattr(backfill, "run_safe", AsyncMock())
    monkeypatch.setattr(questions, "run_safe", AsyncMock())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://localhost") as c:
        yield c


def document(text="Research context: protein folding", pages=1):
    with fitz.open() as doc:
        for _ in range(pages):
            page = doc.new_page()
            if text:
                page.insert_text((72, 72), text)
        return doc.tobytes()


def paper():
    return Paper(title="Protein folding", source=Source.ARXIV, pdf_url="https://fixture.invalid/p.pdf")


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PDF_STORAGE_PATH", str(tmp_path / "legacy"))
    monkeypatch.setenv("PDF_DOWNLOAD_ENABLED", "false")
    config.get_config.cache_clear()
    yield tmp_path
    config.get_config.cache_clear()


def mock_download(monkeypatch, payload, status=200):
    monkeypatch.setattr(public_fetch, "_resolve", AsyncMock(return_value=["1.1.1.1"]))
    transport = httpx.MockTransport(lambda request: httpx.Response(status, stream=httpx.ByteStream(payload)))
    monkeypatch.setattr(public_fetch.httpx, "AsyncHTTPTransport", lambda **kwargs: transport)


def test_text_extraction_is_bounded(isolated):
    assert pdf.extract_text(document("abcdef"), 3) == "abc"
    assert not list(isolated.rglob("*"))


@pytest.mark.parametrize("payload", [b"<html>paywall</html>", b"%PDF-broken", document("")])
def test_invalid_or_image_only_input_has_actionable_error(payload):
    with pytest.raises(pdf.InvalidPdf):
        pdf.extract_text(payload, 16000)


def test_page_limit(monkeypatch):
    monkeypatch.setattr(config.get_config(), "pdf_max_pages", 1)
    with pytest.raises(pdf.InvalidPdf, match="page"):
        pdf.extract_text(document(pages=2), 16000)


async def test_valid_download_returns_text_without_any_files(isolated, monkeypatch):
    mock_download(monkeypatch, document())
    assert "protein folding" in await pdf.download_text(paper(), 16000)
    assert not list(isolated.rglob("*"))


@pytest.mark.parametrize("payload,status", [(b"<html>paywall</html>", 200), (b"bad", 403)])
async def test_failed_download_leaves_no_files(isolated, monkeypatch, payload, status):
    mock_download(monkeypatch, payload, status)
    assert await pdf.download_text(paper(), 16000) is None
    assert not list(isolated.rglob("*"))


async def test_oversized_download_and_upload_are_rejected(isolated, monkeypatch):
    monkeypatch.setattr(config.get_config(), "pdf_max_bytes", 5)
    mock_download(monkeypatch, document())
    assert await pdf.download_text(paper(), 16000) is None
    file = UploadFile(file=BytesIO(b"123456"), filename="large.pdf")
    with pytest.raises(pdf.PdfTooLarge):
        await pdf.read_upload(file, 5)
    assert file.file.closed
    assert not list(isolated.rglob("*"))


async def test_cancelled_download_leaves_no_files(isolated, monkeypatch):
    entered = asyncio.Event()

    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"%PDF-"
            entered.set()
            await asyncio.sleep(60)

    monkeypatch.setattr(public_fetch, "_resolve", AsyncMock(return_value=["1.1.1.1"]))
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=SlowStream()))
    monkeypatch.setattr(public_fetch.httpx, "AsyncHTTPTransport", lambda **kwargs: transport)
    task = asyncio.create_task(pdf.download_text(paper(), 16000))
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not list(isolated.rglob("*"))


@pytest.mark.parametrize("model_fails", [False, True])
async def test_abstract_recovery_kept_without_retention(isolated, monkeypatch, model_fails):
    mock_download(monkeypatch, document())
    monkeypatch.setattr(abstract_resolver, "_europepmc_abstract", AsyncMock(return_value=None))

    async def summarize(p, text):
        assert "protein folding" in text
        assert not list(isolated.rglob("*"))
        if model_fails:
            raise RuntimeError("model unavailable")
        return "Recovered abstract"

    monkeypatch.setattr(llm, "summarize_to_abstract", summarize)
    expected = (None, False) if model_fails else ("Recovered abstract", True)
    assert await abstract_resolver.resolve_abstract(paper()) == expected
    assert not list(isolated.rglob("*"))


async def test_context_upload_real_pdf_and_saved_context(client, monkeypatch):
    async def extract(text):
        assert "protein folding" in text
        return [{"type": "finding", "text": "Protein folding is the lab focus"}]

    monkeypatch.setattr(llm, "extract_context_from_pdf", extract)
    r = await client.post("/api/context/pdf", files={"file": ("context.pdf", document(), "application/pdf")})
    assert r.status_code == 200
    for item in r.json()["items"]:
        assert (await client.post("/api/context/text", json=item)).status_code == 200
    assert (await client.get("/api/context")).json()["items"][0]["text"] == "Protein folding is the lab focus"


@pytest.mark.parametrize("payload", [b"plain text", b"%PDF-broken"])
async def test_bad_upload_is_400_not_500(client, payload):
    r = await client.post("/api/context/pdf", files={"file": ("bad.pdf", payload, "application/pdf")})
    assert r.status_code == 400


async def test_oversize_upload_is_413(client, monkeypatch):
    monkeypatch.setattr(config.get_config(), "pdf_max_bytes", 5)
    r = await client.post("/api/context/pdf", files={"file": ("large.pdf", b"123456", "application/pdf")})
    assert r.status_code == 413


async def test_legacy_files_cannot_be_served_or_exposed(client, tmp_path):
    path = tmp_path / "existing.pdf"
    path.write_bytes(document())
    p = FlaggedPaper(id="legacy", title="Legacy", source=Source.ARXIV, label=Label.ANSWERS,
                     reason="r", pdf_local_path=str(path), thumbnail_local_path=str(path))
    await store.save_flagged(p)
    for route in ("pdf", "thumbnail"):
        assert (await client.get(f"/api/papers/legacy/{route}")).status_code == 404
    body = (await client.get("/api/papers/flagged")).json()["items"][0]
    assert "pdf_local_path" not in body and "thumbnail_local_path" not in body
    assert path.exists()  # Suspension does not delete retained legacy files.


@pytest.mark.integration
async def test_both_pdf_workflows_persist_only_results(durable_db, tmp_path, monkeypatch):
    """Real PDF parsing + real Postgres, with external model/network calls stubbed."""
    from app import main
    from app.pipeline import backfill, questions
    from app.storage import db
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main, "rebuild_context_index", AsyncMock())
    monkeypatch.setattr(backfill, "run_safe", AsyncMock())
    monkeypatch.setattr(questions, "run_safe", AsyncMock())
    monkeypatch.setattr(llm, "extract_context_from_pdf", AsyncMock(return_value=[{"type": "finding", "text": "protein folding"}]))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://localhost") as c:
        response = await c.post("/api/context/pdf", files={"file": ("lab.pdf", document(), "application/pdf")})
        assert response.status_code == 200
        saved = await c.post("/api/context/text", json=response.json()["items"][0])
        assert saved.status_code == 200
        assert (await db.get_context("default", saved.json()["id"])).text == "protein folding"
    with monkeypatch.context() as m:
        mock_download(m, document())
        m.setattr(abstract_resolver, "_europepmc_abstract", AsyncMock(return_value=None))
        m.setattr(llm, "summarize_to_abstract", AsyncMock(return_value="Recovered abstract"))
        abstract, synthetic = await abstract_resolver.resolve_abstract(paper())
    flagged = FlaggedPaper(title="Recovered paper", source=Source.ARXIV, abstract=abstract,
                           abstract_synthetic=synthetic, label=Label.ANSWERS, reason="r")
    await db.save_flagged(flagged)
    await db.save_to_archive("default", flagged.id)
    for saved in (await db.get_flagged("default", flagged.id), await db.get_archived("default", flagged.id)):
        assert saved.abstract == "Recovered abstract" and saved.abstract_synthetic
        assert saved.pdf_local_path is None and saved.thumbnail_local_path is None
    assert not list(tmp_path.rglob("*"))
