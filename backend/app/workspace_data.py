"""Workspace disclosures, export, erasure and the application work fence."""
from contextlib import aclosing
from functools import lru_cache
from pathlib import Path
import subprocess
import json
from tempfile import SpooledTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from .auth import workspace_write, TenantId
from .config import PROTOCOL_VERSION, get_config
from .models import FlaggedPaper
from .ratelimit import expensive_limit, limiter
from .research_export import csl, markdown
from .storage import store

router = APIRouter(prefix="/api/workspace")


@lru_cache
def build_revision():
    root = Path(__file__).resolve().parents[2]
    if (root / ".git").exists():
        try:
            return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True,
                                           stderr=subprocess.DEVNULL, timeout=2).strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return ""


@router.get("/instance")
def instance():
    cfg = get_config()
    return {
        "server_name": cfg.server_name,
        "protocol_version": PROTOCOL_VERSION,
        "privacy_url": cfg.privacy_url,
        "terms_url": cfg.terms_url,
        "operator_name": cfg.operator_name,
        "operator_contact": cfg.operator_contact,
        "source_url": cfg.source_url,
        "version": cfg.app_version,
        "commit": cfg.build_commit or build_revision(),
        "embedding_provider": cfg.embedding_provider,
        "classification_provider": cfg.classification_provider,
        "classification_model": cfg.classify_model,
        "local_mode": cfg.auth_disabled,
    }

EXPORT_README = """# Workspace export

JSON files contain arrays. An empty array means there are no stored records.

| File | Records |
| --- | --- |
| workspace.json | Name, identity, creation and disclosure acknowledgement |
| context_items.json | Research context and generated questions |
| context_evidence.json | Evidence linked to context items |
| tenant_source_criteria.json | Workspace monitoring queries |
| tenant_settings.json | Explicit screening preferences |
| flagged_papers.json | Flagged feed, including dismissed items and match evidence |
| archive_papers.json | Saved library with assessments and matched context |
| references.json | Saved library in CSL-JSON citation format |
| library.md | Saved library as readable paper notes |
| paper_notes.json | Your annotations |
| relevance_feedback.json | Your relevance assessments |
| training_log.json | Screening outcomes, feedback and corpus references |
| training_corpora.json | Historical rendered research text |
| screening_retry_queue.json | Paper screenings awaiting retry |
| backfill_seen.json | Retrospective paper screening claims |
| backfill_runs.json | Progress, errors and results of retrospective searches |
| classification_batches.json | Your context and pending papers in provider batches |
| digest_settings.json | Digest preferences and delivery consent |
| digest_windows.json | Historical email delivery attempts |
| tenant_metrics.json | Durable workspace usage counters |
| latest_screening.json | Latest workspace screening counters from Redis, when available |
| workspace_usage.json | Daily usage and quota accounting |
| quota_deferred.json | Papers awaiting workspace quota capacity |
"""


@router.get("/export")
@limiter.limit(expensive_limit)
async def export_workspace(request: Request, tenant_id: TenantId):
    async with workspace_write(tenant_id):
        limit = 64 * 1024 * 1024
        output = SpooledTemporaryFile(max_size=1024 * 1024)
        try:
            size = 0
            with ZipFile(output, "w", ZIP_DEFLATED) as archive:
                part = None
                current = None
                def write(data):
                    nonlocal size
                    size += len(data)
                    if size > limit:
                        raise HTTPException(413, "Workspace exceeds the 64 MiB export limit")
                    part.write(data)

                try:
                    async with aclosing(store.workspace_export_rows(tenant_id)) as rows:
                        async for name, record in rows:
                            if current != name:
                                if part is not None:
                                    if current != "library":
                                        write(b"\n]\n")
                                    part.close()
                                current = name
                                first = True
                                part = archive.open(name + (".md" if name == "library" else ".json"), "w")
                                if name != "library":
                                    write(b"[\n")
                            if record is None:
                                continue
                            if name == "library":
                                write(markdown(FlaggedPaper.model_validate_json(record)).encode() + b"\n")
                                continue
                            data = json.loads(record)
                            if name == "references":
                                data = csl(FlaggedPaper.model_validate(data))
                            if not first:
                                write(b",\n")
                            write(json.dumps(data, ensure_ascii=False, indent=2).encode())
                            first = False
                    if current is not None and current != "library":
                        write(b"\n]\n")
                finally:
                    if part is not None:
                        part.close()
                from .observations import read
                archive.writestr("latest_screening.json", json.dumps(await read("tenant:" + tenant_id), indent=2))
                archive.writestr("README.md", EXPORT_README)
            output.seek(0)
            return StreamingResponse(iter(lambda: output.read(65536), b""), media_type="application/zip",
                headers={"Content-Disposition": 'attachment; filename="baskr-workspace.zip"', "Cache-Control": "no-store"},
                background=BackgroundTask(output.close))
        except BaseException:
            output.close()
            raise


@router.get("/disclosure")
async def disclosure(tenant_id: TenantId):
    info = instance()
    info["acknowledged"] = info["local_mode"] or await store.disclosure_acknowledged(tenant_id)
    return info


@router.post("/disclosure")
async def acknowledge(tenant_id: TenantId):
    async with workspace_write(tenant_id):
        await store.acknowledge_disclosure(tenant_id)
        return {"acknowledged": True}


async def require_disclosure(tenant_id: TenantId):
    if not get_config().auth_disabled and not await store.disclosure_acknowledged(tenant_id):
        raise HTTPException(428, "Acknowledge the workspace data disclosure before submitting research.")


class DeleteConfirmation(BaseModel):
    name: str


@router.post("/delete")
async def delete_workspace(body: DeleteConfirmation, tenant_id: TenantId):
    if not await store.begin_erasure(tenant_id, body.name):
        raise HTTPException(409, "Workspace name does not match")
    await store.finish_erasure(tenant_id)
    return {"deleted": True}
