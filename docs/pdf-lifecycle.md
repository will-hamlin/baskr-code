# PDF processing policy — 6 September 2026

## Required for shipping

1. **PDF context initialization stays.** Upload a text-based PDF, extract
   candidate questions/findings/assumptions/methods/notes, then save the extracted
   context through the existing UI. The document is not a retained attachment.
2. **Missing-abstract PDF recovery stays.** After the title gate, try Europe PMC
   for a genuine abstract; if absent, temporarily download the source PDF,
   extract text, and ask the model for an abstract. Persist the result with
   `abstract_synthetic=true`. Failure retains the existing title-only fallback.

Both paths use `backend/app/pdf_processing.py`. Downloads are streamed into a
bounded memory buffer. PyMuPDF reads those bytes in a worker thread; the download
buffer is discarded before the model call. There is no application-managed PDF
file, thumbnail, full-text cache, or persistent extracted-text store. Only the
resulting abstract or confirmed/saved context persists in Postgres.

Multipart uploads may spool temporarily through the web framework. The route
always closes the upload (including on size/read failure), releasing that
temporary file before extraction/model work. Temporary processing is not a
claim that the OS or model provider retains no data: extracted text is sent to
the configured model provider, whose account policy must be handled separately.

## Suspended

- Automatic PDF downloading after a paper is classified/flagged.
- Application storage in `data/pdfs/`, deterministic file naming, and thumbnail
  generation. There is no persistent-storage setting or enable switch.
- `GET /api/papers/{id}/pdf` and `/thumbnail`; these routes are removed (404).
- Frontend requests for backend thumbnails. Existing document illustrations
  are decorative placeholders, not rendered pages. Read-paper links prefer the
  publisher landing page, then DOI, then the external PDF when that is all we have.
- PDF-storage configuration and download-success metrics in the operations UI.
  It now describes temporary processing and shows real/synthetic abstract recovery.

Remote `pdf_url` metadata stays: it is necessary for abstract recovery and may
serve as an external link. Saving a paper saves a reference and assessment,
not an offline copy of its document.

## Configuration and compatibility

| Setting | Default | Meaning |
|---|---|---|
| `PDF_MAX_BYTES` | 20971520 | 20 MiB maximum downloaded/uploaded PDF |
| `PDF_MAX_PAGES` | 200 | Reject documents above this page count |
| `PDF_TIMEOUT_SECONDS` | 30 | Complete network-download deadline plus HTTPX operation timeout |
| `PDF_CONTEXT_TEXT_LIMIT` | 16000 | Maximum extracted characters used for context, at most the model prompt limit |
| `ABSTRACT_SUMMARY_TEXT_LIMIT` | 16000 | Maximum extracted characters used for abstract recovery |
| `ABSTRACT_RESOLVER_ENABLED` | true | Existing abstract-recovery switch; keep enabled for shipping |

`PDF_DOWNLOAD_ENABLED` and `PDF_STORAGE_PATH` are retired. Existing environment
values are ignored, including `PDF_DOWNLOAD_ENABLED=false`: it no longer
silently governs an unrelated retention feature. Remove these legacy settings
from deployment configuration when deploying this change.

No database migration or destructive cleanup is required. Legacy nullable
`pdf_local_path` and `thumbnail_local_path` columns/model attributes are kept for
backward compatibility and a future migration, but excluded from API output.
New classifications set both to null. Existing files and archived references
are left intact and cannot be served by the suspended routes. Do not delete
legacy files automatically; inventory/review is a separate maintenance task.

## Current limits

Scanned/image-only or password-protected PDFs are not supported; OCR remains
separate work. Invalid/unsupported uploads return 400, oversized uploads 413.
Byte, page, and text limits bound ordinary processing; the parser is not a
separate process sandbox. Metadata PDF downloads allow HTTP and HTTPS on their default ports. Each hop
(up to five redirects) resolves once and requires every address to be public.
The connection uses a validated IP with the original Host and TLS server name.

The existing frontend saves extracted candidates when the user clicks Save
context. An item-by-item review step, transactional multi-item imports, original
page provenance, and richer upload progress are not added by this suspension.
This preserves the requested workflow without claiming those follow-ups done.

## Restoration guide

The pre-suspension implementation is preserved in Git at **`5f90e89`**:

- `backend/app/pipeline/pdf_store.py`: persistent downloader and thumbnails.
- `backend/app/main.py`: local PDF/thumbnail routes.
- `backend/app/pipeline/screener.py`: post-classification download hook.
- `frontend/user-platform/src/components/welcome/PaperThumbnail.tsx`: old UI hook.

Inspect an old file with `git show 5f90e89:<path>`; no dormant downloader is left
callable in the runtime.

When restoring hosting, keep it separate from `pdf_processing` and add explicit
asset identity/versioning, a rights decision for each asset, authenticated
delivery, archive-aware access, bounded retention, and backup/reconciliation.
Persistent storage must be opt-in and must never be required for context intake
or abstract recovery. The old implementation had known validation, naming,
authentication, and archive-access defects; use it as a reference, not a ready
production module to copy back unchanged.

## Verification

Tests use generated PDFs and mocked external calls: real extraction, empty/
malformed PDFs, byte/page limits, cancelled/failed downloads, upload closure,
model success/failure, retained context initialization, no-files-created checks,
and legacy-file route removal. A real-Postgres integration case verifies that
both workflows persist only their resulting context/abstract metadata. Frontend
tests cover PDF selection/saving, rejection of unsupported formats, and publisher
links.
