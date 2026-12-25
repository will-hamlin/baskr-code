"""Temporary PDF processing for context uploads and abstract recovery only.

No document bytes, extracted full text, or thumbnails are written to application
storage. Download buffers are released after text extraction, before LLM calls.
Persistent paper hosting is deliberately deferred; see docs/pdf-lifecycle.md.
"""
from __future__ import annotations

import asyncio
import logging
from .public_fetch import fetch_public

from .config import get_config
from .models import Paper

logger = logging.getLogger("baskr.pdf_processing")


class InvalidPdf(ValueError):
    """Unreadable, encrypted, or unsupported PDF input."""


class PdfTooLarge(ValueError):
    """Input exceeds the configured byte limit."""


def extract_text(raw: bytes, max_chars: int) -> str:
    return extract_text_with_pages(raw, max_chars)[0]


def extract_text_with_pages(raw: bytes, max_chars: int) -> tuple[str, int]:
    """Extract bounded text in a worker thread; callers own the byte buffer.

    Text-based PDFs are supported. Scans need OCR, which is not implemented.
    """
    import fitz

    if not raw or b"%PDF-" not in raw[:1024]:
        raise InvalidPdf("Please upload a valid PDF document.")
    cfg = get_config()
    if len(raw) > cfg.pdf_max_bytes:
        raise PdfTooLarge("PDF exceeds the configured upload limit.")
    try:
        with fitz.open(stream=raw, filetype="pdf") as doc:
            if doc.needs_pass:
                raise InvalidPdf("Password-protected PDFs are not supported.")
            pages = doc.page_count
            if pages > cfg.pdf_max_pages:
                raise InvalidPdf(f"PDF exceeds the {cfg.pdf_max_pages}-page processing limit.")
            parts, remaining = [], max_chars
            for page in doc:
                if remaining <= 0:
                    break
                text = page.get_text()[:remaining]
                parts.append(text)
                remaining -= len(text) + 1
        result = "\n".join(parts)[:max_chars].strip()
        if not result:
            raise InvalidPdf("No readable text found. Upload a text-based PDF or paste the context.")
        return result, pages
    except (InvalidPdf, PdfTooLarge):
        raise
    except Exception as exc:
        raise InvalidPdf("Could not read this PDF. Try another copy or paste the context.") from exc


async def read_upload(file, max_bytes: int) -> bytes:
    """Bound the application's upload buffer; always close its spooled file."""
    data = bytearray()
    try:
        while chunk := await file.read(64 * 1024):
            if len(data) + len(chunk) > max_bytes:
                raise PdfTooLarge("PDF exceeds the configured upload limit.")
            data.extend(chunk)
        return bytes(data)
    finally:
        await file.close()


async def download_text(paper: Paper, max_chars: int) -> str | None:
    """Best-effort fetch/parse for an abstract-less paper; never retain a file."""
    if not paper.pdf_url:
        return None
    cfg = get_config()
    try:
        data = await fetch_public(paper.pdf_url, cfg.pdf_max_bytes, cfg.pdf_timeout_seconds)
        return await asyncio.to_thread(extract_text, data, max_chars)
    except Exception:
        logger.warning("Could not extract temporary PDF text for paper %s", paper.id)
        return None
