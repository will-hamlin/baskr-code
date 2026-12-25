from uuid import uuid4
import re
from typing import Literal
from pydantic import BaseModel, field_validator


from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from .auth import workspace_background, workspace_write, TenantId
from .config import get_config
from .pipeline import backfill
from .ratelimit import expensive_limit, limiter
from .quotas import reserve_backfill
from .storage import store

class WorkspaceSources(BaseModel):
    criteria: dict[Literal["arxiv", "pubmed", "jstage"], list[str]] | None

    @field_validator("criteria")
    @classmethod
    def validate_criteria(cls, criteria):
        if criteria is None:
            return None
        if sum(map(len, criteria.values())) > 12:
            raise ValueError("At most 12 criteria per workspace")
        patterns = {"arxiv": r"[a-z][a-z-]{0,20}(?:\.(?:[A-Z]{2}|[a-z][a-z-]{1,20}))?",
                    "jstage": r"[A-Za-z0-9_-]{1,40}",
                    "pubmed": r"""[\w .,()\[\]"'*/:+-]{1,240}"""}
        for name, values in criteria.items():
            if any(not v.strip() or v != v.strip() or not re.fullmatch(patterns[name], v) for v in values):
                raise ValueError(f"Invalid {name} criterion")
        return criteria


router = APIRouter(prefix="/api/first-session")


async def context(tenant_id, item_id):
    item = await store.get_context(tenant_id, item_id)
    if item is None:
        raise HTTPException(404, "Context item not found")
    return item


@router.get("/criteria/{item_id}")
async def criteria(item_id: str, tenant_id: TenantId):
    item = await context(tenant_id, item_id)
    settings = await store.get_settings()
    queries = backfill.build_queries(item, 1)
    # PubMed works better with subject terms than conversational question stems.
    stopwords = set("what which how why does do is are can the an a of on at and in to for with my we our lab research studies study works affect affects".split())
    terms = [word for word in queries[0].split() if word.lower() not in stopwords] if queries else []
    topic = " ".join(dict.fromkeys(terms[:8]))
    return {
        "pubmed": [topic or get_config().pubmed_query],
        "arxiv": settings.source_options.get("arxiv") or get_config().arxiv_categories,
    }


@router.post("/runs/{item_id}", status_code=202)
@limiter.limit(expensive_limit)
async def start_run(request: Request, item_id: str, tenant_id: TenantId, background: BackgroundTasks):
    async with workspace_write(tenant_id):
        item = await context(tenant_id, item_id)
        await reserve_backfill(tenant_id)
        run_id = str(uuid4())
        await store.put_backfill_run(tenant_id, run_id, {"status": "searching"})
        background.add_task(workspace_background, tenant_id, backfill.report_run, item, run_id, reserved=True)
        return {"id": run_id}


@router.get("/runs/{run_id}")
async def get_run(run_id: str, tenant_id: TenantId):
    report = await store.get_backfill_run(tenant_id, run_id)
    if report is None:
        raise HTTPException(404, "Run not found")
    return report


@router.get("/sources")
async def workspace_sources(tenant_id: TenantId):
    settings = await store.get_settings()
    return {"criteria": await store.get_source_criteria(tenant_id), "sources_enabled": settings.sources_enabled}


@router.put("/sources")
async def save_workspace_sources(tenant_id: TenantId, body: WorkspaceSources):
    async with workspace_write(tenant_id):
        await store.put_source_criteria(tenant_id, body.criteria)
        return body
