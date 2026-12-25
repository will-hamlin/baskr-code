"""Vector store tests.

These require a live redis-stack (RediSearch). They are marked `integration`
and skip automatically when no such server is reachable. We stub the embedding
client so the tests assert index/search behavior, not OpenAI output.
"""

from dataclasses import dataclass

import pytest

from app import embeddings, vector_store as vs
from app.models import ContextItem, ContextType, FlaggedPaper, Label, Paper, Source

pytestmark = pytest.mark.integration

DIMS = 1536


def _unit_vec(seed: float) -> list[float]:
    """A deterministic 1536-dim vector dominated by `seed` in slot 0."""
    v = [0.0] * DIMS
    v[0] = seed
    v[1] = 1.0
    return v


@dataclass
class _Datum:
    index: int
    embedding: list[float]


@dataclass
class _Resp:
    data: list


class StubEmbeddings:
    """Maps text → vector by a keyword, so similar texts get similar vectors."""

    def __init__(self, parent):
        self.parent = parent

    async def create(self, model, input, dimensions):
        data = []
        for i, t in enumerate(input):
            seed = 5.0 if "protein" in t.lower() else 0.1
            data.append(_Datum(index=i, embedding=_unit_vec(seed)))
        return _Resp(data=data)


class StubClient:
    def __init__(self):
        self.embeddings = StubEmbeddings(self)


@pytest.fixture
def stub_embeddings():
    embeddings.set_client(StubClient())
    yield
    embeddings.set_client(None)


async def test_build_and_search_context(redis_stack, stub_embeddings):
    items = [
        ContextItem(text="protein folding kinetics", type=ContextType.QUESTION),
        ContextItem(text="unrelated economics topic", type=ContextType.NOTE),
    ]
    await vs.build_context_index(items)

    # Query with a protein-like vector → first match should be the protein item.
    matches = await vs.search_context(_unit_vec(5.0), k=2)
    assert len(matches) == 2
    assert matches[0].item.text == "protein folding kinetics"
    assert matches[0].similarity > matches[1].similarity


async def test_search_empty_index_returns_empty(redis_stack, stub_embeddings):
    await vs.build_context_index([])
    assert await vs.search_context(_unit_vec(5.0)) == []


async def test_upsert_paper(redis_stack, stub_embeddings):
    p = Paper(title="Protein study", source=Source.ARXIV, abstract="protein folding")
    fp = FlaggedPaper(**p.model_dump(), label=Label.ANSWERS, reason="r")
    await vs.upsert_paper(fp)  # should not raise


# --- Multi-tenancy (central processing model, Step 3) -----------------------


async def test_context_search_filters_by_tenant(redis_stack, stub_embeddings):
    """The shared index holds every tenant's context; a tenant-filtered KNN only
    sees that tenant's entries, and an unfiltered KNN sees all (with owners)."""
    items = [
        ContextItem(text="protein folding in yeast", tenant_id="lab-a"),
        ContextItem(text="protein misfolding disease", tenant_id="lab-b"),
    ]
    await vs.build_context_index(items)

    a = await vs.search_context(_unit_vec(5.0), k=5, tenant_id="lab-a")
    assert [m.item.tenant_id for m in a] == ["lab-a"]

    b = await vs.search_context(_unit_vec(5.0), k=5, tenant_id="lab-b")
    assert [m.item.tenant_id for m in b] == ["lab-b"]

    # No entries for an unknown tenant — nothing leaks through the filter.
    assert await vs.search_context(_unit_vec(5.0), k=5, tenant_id="lab-c") == []

    # Unfiltered = the Step-4 "which tenants care?" query: both owners visible.
    all_matches = await vs.search_context(_unit_vec(5.0), k=5)
    assert {m.item.tenant_id for m in all_matches} == {"lab-a", "lab-b"}


async def test_same_paper_indexed_per_tenant(redis_stack, stub_embeddings):
    """One paper flagged for two tenants → two entries; each tenant's filtered
    search finds it, a third tenant's doesn't."""
    p = Paper(title="Protein study", source=Source.ARXIV, abstract="protein folding")
    for tenant in ("lab-a", "lab-b"):
        fp = FlaggedPaper(
            **p.model_dump(), label=Label.ANSWERS, reason="r", tenant_id=tenant
        )
        await vs.upsert_paper(fp)

    for tenant in ("lab-a", "lab-b"):
        matches = await vs.search_papers(_unit_vec(5.0), k=5, tenant_id=tenant)
        assert [m.paper_id for m in matches] == [p.id]

    assert await vs.search_papers(_unit_vec(5.0), k=5, tenant_id="lab-c") == []

    # Unfiltered search sees the (paper, tenant) entries — same id, twice.
    all_matches = await vs.search_papers(_unit_vec(5.0), k=5)
    assert [m.paper_id for m in all_matches] == [p.id, p.id]


async def test_remove_papers_drops_only_named_pairs(redis_stack, stub_embeddings):
    """Housekeeping removal deletes exactly the named (paper, tenant) entries;
    the same paper's entry for another tenant survives."""
    p = Paper(title="Protein study", source=Source.ARXIV, abstract="protein folding")
    for tenant in ("lab-a", "lab-b"):
        fp = FlaggedPaper(
            **p.model_dump(), label=Label.ANSWERS, reason="r", tenant_id=tenant
        )
        await vs.upsert_paper(fp)

    assert await vs.remove_papers([(p.id, "lab-a")]) == 1
    assert await vs.search_papers(_unit_vec(5.0), k=5, tenant_id="lab-a") == []
    # lab-b's entry is untouched.
    matches = await vs.search_papers(_unit_vec(5.0), k=5, tenant_id="lab-b")
    assert [m.paper_id for m in matches] == [p.id]
    # Missing keys are skipped silently.
    assert await vs.remove_papers([("nope", "lab-c")]) == 0


async def test_papers_index_migrated_from_pre_tenancy(redis_stack, stub_embeddings):
    """A live pre-tenancy papers index (no tenant_id TAG) is dropped and
    recreated tenant-aware on first use; tenant-filtered search then works."""
    from redisvl.index import AsyncSearchIndex
    from redisvl.schema import IndexSchema

    old_schema = IndexSchema.from_dict(
        {
            "index": {
                "name": vs.PAPERS_INDEX,
                "prefix": vs.PAPERS_PREFIX,
                "storage_type": "hash",
            },
            "fields": [
                {"name": "paper_id", "type": "tag"},
                {"name": "title", "type": "text"},
                {"name": "doi", "type": "tag"},
                {
                    "name": "embedding",
                    "type": "vector",
                    "attrs": {
                        "dims": DIMS,
                        "distance_metric": "cosine",
                        "algorithm": "hnsw",
                        "datatype": "float32",
                    },
                },
            ],
        }
    )
    old_index = AsyncSearchIndex(old_schema, redis_url=redis_stack)
    await old_index.create(overwrite=True, drop=True)
    await old_index.disconnect()

    p = Paper(title="Protein study", source=Source.ARXIV, abstract="protein folding")
    fp = FlaggedPaper(**p.model_dump(), label=Label.ANSWERS, reason="r", tenant_id="lab-a")
    await vs.upsert_paper(fp)  # triggers the one-time drop/recreate

    matches = await vs.search_papers(_unit_vec(5.0), k=5, tenant_id="lab-a")
    assert [m.paper_id for m in matches] == [p.id]
