"""
Redis vector index management (RedisVL, HNSW, cosine similarity).

Two SHARED multi-tenant indexes (central processing model, Step 3):
  baskr:idx:context  — every tenant's context embeddings in ONE index, each entry
                       tagged with its tenant_id (rebuilt on context update).
                       One KNN across the whole index answers "which tenants
                       care about this paper?" — Stage-1 cost stays ~flat in
                       tenant count. Pass tenant_id to scope a search to one
                       tenant; omit it to search across all tenants (Step 4).
  baskr:idx:papers   — flagged paper embeddings (papers are a shared corpus).
                       One entry per (paper, tenant) — the same paper flagged
                       for N tenants is N entries — tagged with tenant_id so
                       POST /api/search only surfaces the caller's papers.

Functions:
  build_context_index(items: list[ContextItem]) -> None
    - Drops and rebuilds baskr:idx:context from ALL tenants' current items
    - Called after any context add/remove and at startup

  search_context(embedding, k=5, tenant_id=None) -> list[ContextMatch]
    - KNN search against baskr:idx:context, optionally filtered to one tenant
    - Returns matches (item + cosine similarity) sorted by similarity descending

  upsert_paper(paper: FlaggedPaper) -> None
    - Stores the (paper, tenant) embedding + metadata in baskr:idx:papers

  search_papers(embedding, k=20, tenant_id=None) -> list[PaperMatch]
    - KNN search against baskr:idx:papers, optionally filtered to one tenant

Note: requires redis-stack (RediSearch). cosine *distance* is returned by Redis;
we convert to similarity as ``1 - distance`` so callers compare against the
VECTOR_THRESHOLD floor directly.
"""

from __future__ import annotations

import logging

from pydantic import BaseModel

from redisvl.index import AsyncSearchIndex
from redisvl.query import VectorQuery
from redisvl.query.filter import Tag
from redisvl.redis.utils import array_to_buffer
from redisvl.schema import IndexSchema

from .config import get_config
from .embeddings import embed, embed_batch, embedding_namespace
from .models import DEFAULT_TENANT_ID, ContextItem, ContextType, FlaggedPaper

logger = logging.getLogger("baskr.vector_store")

CONTEXT_INDEX = "baskr:idx:context"
CONTEXT_PREFIX = "baskr:ctxvec"
PAPERS_INDEX = "baskr:idx:papers"
PAPERS_PREFIX = "baskr:papervec"

_VECTOR_FIELD = "embedding"


def _space_name(base: str) -> str:
    cfg = get_config()
    if (cfg.embedding_provider, cfg.embedding_model, cfg.embedding_dims, cfg.embedding_revision) == (
        'openai', 'text-embedding-3-small', 1536, 'v1'
    ):
        return base
    # Prefixes must be disjoint: default Redis indexes match prefix extensions.
    return f'baskr:space:{embedding_namespace()}:{base.removeprefix("baskr:")}'


class ContextMatch(BaseModel):
    """A context item returned from KNN search, with its similarity score."""

    item: ContextItem
    similarity: float


class PaperMatch(BaseModel):
    """A flagged paper id returned from KNN search, with its similarity score."""

    paper_id: str
    similarity: float


# ---------------------------------------------------------------------------
# Schemas / index singletons
# ---------------------------------------------------------------------------


def _vector_attrs() -> dict:
    return {
        "dims": get_config().embedding_dims,
        "distance_metric": "cosine",
        "algorithm": "hnsw",
        "datatype": "float32",
    }


def _context_schema() -> IndexSchema:
    return IndexSchema.from_dict(
        {
            "index": {
                "name": _space_name(CONTEXT_INDEX),
                "prefix": _space_name(CONTEXT_PREFIX),
                "storage_type": "hash",
            },
            "fields": [
                {"name": "item_id", "type": "tag"},
                {"name": "tenant_id", "type": "tag"},
                {"name": "text", "type": "text"},
                {"name": "type", "type": "tag"},
                {"name": _VECTOR_FIELD, "type": "vector", "attrs": _vector_attrs()},
            ],
        }
    )


def _papers_schema() -> IndexSchema:
    return IndexSchema.from_dict(
        {
            "index": {
                "name": _space_name(PAPERS_INDEX),
                "prefix": _space_name(PAPERS_PREFIX),
                "storage_type": "hash",
            },
            "fields": [
                # entry_id = "{paper_id}:{tenant_id}" keys one entry per
                # (paper, tenant) — the same paper flagged for N tenants is N
                # entries, mirroring the composite PK in flagged_papers.
                {"name": "entry_id", "type": "tag"},
                {"name": "paper_id", "type": "tag"},
                {"name": "tenant_id", "type": "tag"},
                {"name": "title", "type": "text"},
                {"name": "doi", "type": "tag"},
                {"name": _VECTOR_FIELD, "type": "vector", "attrs": _vector_attrs()},
            ],
        }
    )


_context_index: AsyncSearchIndex | None = None
_papers_index: AsyncSearchIndex | None = None


def _get_context_index() -> AsyncSearchIndex:
    global _context_index
    if _context_index is None:
        _context_index = AsyncSearchIndex(
            _context_schema(), redis_url=get_config().redis_url
        )
    return _context_index


def _get_papers_index() -> AsyncSearchIndex:
    global _papers_index
    if _papers_index is None:
        _papers_index = AsyncSearchIndex(
            _papers_schema(), redis_url=get_config().redis_url
        )
    return _papers_index


def reset_indexes() -> None:
    """Drop cached index handles (used by tests / config changes)."""
    global _context_index, _papers_index
    _context_index = None
    _papers_index = None


# ---------------------------------------------------------------------------
# Context index
# ---------------------------------------------------------------------------


async def build_context_index(items: list[ContextItem]) -> None:
    """Drop and rebuild the context index from ALL tenants' current items.

    The index is shared: every entry carries its owner's tenant_id TAG, so one
    KNN can span all tenants (Step 4 fan-out) or be scoped to one (``tenant_id``
    param on :func:`search_context`). Embeddings are computed here (batched) and
    the item's ``embedding_key`` is not required — the vector is stored inline.
    """
    index = _get_context_index()
    # overwrite=True drops the existing index; drop_keys clears stale vectors.
    await index.create(overwrite=True, drop=True)
    if not items:
        return

    vectors = await embed_batch([it.text for it in items])
    records = [
        {
            "item_id": it.id,
            "tenant_id": it.tenant_id,
            "text": it.text,
            "type": it.type.value,
            _VECTOR_FIELD: array_to_buffer(vec, dtype="float32"),
        }
        for it, vec in zip(items, vectors)
    ]
    await index.load(records, id_field="item_id")


async def search_context(
    embedding: list[float], k: int = 5, tenant_id: str | None = None
) -> list[ContextMatch]:
    """KNN search the context index; returns matches sorted by similarity desc.

    ``tenant_id`` scopes the search to one tenant's context. None searches
    across ALL tenants (the Step-4 "which tenants care?" query) — returned
    items carry their owner's tenant_id for grouping.
    """
    index = _get_context_index()
    if not await index.exists():
        return []

    query = VectorQuery(
        vector=embedding,
        vector_field_name=_VECTOR_FIELD,
        return_fields=["item_id", "tenant_id", "text", "type"],
        num_results=k,
        dtype="float32",
        filter_expression=(Tag("tenant_id") == tenant_id) if tenant_id else None,
    )
    results = await index.query(query)

    matches: list[ContextMatch] = []
    for row in results:
        similarity = 1.0 - float(row["vector_distance"])
        item = ContextItem(
            id=row["item_id"],
            tenant_id=row.get("tenant_id") or DEFAULT_TENANT_ID,
            text=row["text"],
            type=_coerce_type(row.get("type")),
        )
        matches.append(ContextMatch(item=item, similarity=similarity))
    matches.sort(key=lambda m: m.similarity, reverse=True)
    return matches


def _coerce_type(value: str | None) -> ContextType:
    try:
        return ContextType(value) if value else ContextType.NOTE
    except ValueError:
        return ContextType.NOTE


# ---------------------------------------------------------------------------
# Papers index
# ---------------------------------------------------------------------------


async def _ensure_papers_index(index: AsyncSearchIndex) -> None:
    """Create the papers index, migrating a pre-tenancy one in place.

    Adding a field to an existing RediSearch index requires a drop/recreate, so
    if the live index predates the tenant_id TAG we rebuild it once, discarding
    the old entries. That loss is acceptable and documented: the papers index is
    a working-layer structure (startup recovery restores durable entries);
    the durable classification rows in Postgres are untouched.
    """
    if await index.exists():
        try:
            info = await index.info()
            if "tenant_id" in str(info.get("attributes", "")):
                return  # already tenant-aware
        except Exception:  # noqa: BLE001 — treat unreadable info as pre-tenancy
            logger.warning("could not inspect papers index schema", exc_info=True)
        logger.warning(
            "papers index predates tenant tagging — dropping and recreating "
            "(startup recovery restores durable entries)"
        )
        await index.create(overwrite=True, drop=True)
        return
    await index.create(overwrite=False)


async def upsert_paper(paper: FlaggedPaper) -> None:
    """Store a (paper, tenant) abstract embedding for dedup/similarity queries.

    Keyed by ``{paper_id}:{tenant_id}`` so the same paper flagged for several
    tenants gets one entry per tenant, mirroring the flagged_papers composite PK.
    """
    if not paper.abstract:
        return
    index = _get_papers_index()
    await _ensure_papers_index(index)
    vector = await embed(paper.abstract)
    await index.load(
        [
            {
                "entry_id": f"{paper.id}:{paper.tenant_id}",
                "paper_id": paper.id,
                "tenant_id": paper.tenant_id,
                "title": paper.title,
                "doi": paper.doi or "",
                _VECTOR_FIELD: array_to_buffer(vector, dtype="float32"),
            }
        ],
        id_field="entry_id",
    )


async def recover_papers(batch_size: int = 64) -> None:
    """Existing hashes act as checkpoints, including after a partial batch write."""
    from .storage import store

    index = _get_papers_index()
    await _ensure_papers_index(index)
    prefix = _space_name(PAPERS_PREFIX)
    for tenant in await store.list_tenants():
        after = ""
        while page := await store.search_paper_ids(tenant.id, after, batch_size):
            keys = [f"{prefix}:{paper_id}:{tenant.id}" for paper_id in page]
            present = await store.existing_hashes(keys)
            missing = []
            for paper_id, found in zip(page, present, strict=True):
                if not found:
                    paper = await store.get_flagged(tenant.id, paper_id)
                    if paper is None:
                        paper = await store.get_archived(tenant.id, paper_id)
                    if paper is not None:
                        missing.append(paper)
            if missing:
                if await store.erasure_requested(tenant.id):
                    break
                texts = [paper.abstract or paper.title for paper in missing]
                vectors = await embed_batch(texts)
                records = [
                    {"entry_id": f"{paper.id}:{tenant.id}", "paper_id": paper.id,
                     "tenant_id": tenant.id, "title": paper.title, "doi": paper.doi or "",
                     _VECTOR_FIELD: array_to_buffer(vector, dtype="float32")}
                    for paper, vector in zip(missing, vectors, strict=True)
                ]
                await index.load(records, id_field="entry_id")
            after = page[-1]


async def remove_papers(pairs: list[tuple[str, str]]) -> int:
    """Drop (paper_id, tenant_id) entries from the papers index. Returns count.

    Housekeeping path (scalability-hardening step 2): entries are hashes keyed
    ``{prefix}:{paper_id}:{tenant_id}``; deleting the hash removes the entry
    from the RediSearch index. Missing keys are silently skipped.
    """
    if not pairs:
        return 0
    index = _get_papers_index()
    if not await index.exists():
        return 0
    keys = [f"{_space_name(PAPERS_PREFIX)}:{paper_id}:{tenant_id}" for paper_id, tenant_id in pairs]
    return int(await index.drop_keys(keys))


async def search_papers(
    embedding: list[float], k: int = 20, tenant_id: str | None = None
) -> list[PaperMatch]:
    """KNN search the papers index; returns matches sorted by similarity desc.

    ``tenant_id`` restricts results to one tenant's flagged entries — the
    POST /api/search path always passes it so tenants can never surface each
    other's papers. None searches across all tenants (internal use).
    """
    index = _get_papers_index()
    if not await index.exists():
        return []

    query = VectorQuery(
        vector=embedding,
        vector_field_name=_VECTOR_FIELD,
        return_fields=["paper_id", "tenant_id"],
        num_results=k,
        dtype="float32",
        filter_expression=(Tag("tenant_id") == tenant_id) if tenant_id else None,
    )
    results = await index.query(query)

    matches = [
        PaperMatch(paper_id=row["paper_id"], similarity=1.0 - float(row["vector_distance"]))
        for row in results
    ]
    matches.sort(key=lambda m: m.similarity, reverse=True)
    return matches
