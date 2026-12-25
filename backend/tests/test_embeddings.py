from dataclasses import dataclass

import pytest

from app import embeddings


@dataclass
class _Datum:
    index: int
    embedding: list[float]


@dataclass
class _Resp:
    data: list


class FakeEmbeddings:
    def __init__(self, parent):
        self.parent = parent

    async def create(self, model, input, dimensions):
        self.parent.calls.append(list(input))
        # Deterministic vector: [len(text), position-in-batch].
        data = [_Datum(index=i, embedding=[float(len(t)), float(i)]) for i, t in enumerate(input)]
        return _Resp(data=data)


class FakeOpenAI:
    """Records calls and returns deterministic embeddings."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.embeddings = FakeEmbeddings(self)


@pytest.fixture
def fake_openai(monkeypatch):
    monkeypatch.setenv("EMBEDDING_DIMS", "2")
    embeddings.get_config.cache_clear()
    client = FakeOpenAI()
    embeddings.set_client(client)
    yield client
    embeddings.set_client(None)
    embeddings.get_config.cache_clear()


async def test_embed_single_and_cache(fake_redis, fake_openai):
    v1 = await embeddings.embed("hello")
    assert v1 == [5.0, 0.0]
    # Second call hits cache — no new OpenAI call.
    v2 = await embeddings.embed("hello")
    assert v2 == v1
    assert len(fake_openai.calls) == 1


async def test_embed_cache_false_skips_write(fake_redis, fake_openai):
    v = await embeddings.embed("solo", cache=False)
    assert v == [4.0, 0.0]
    # Nothing was written, so a second call re-hits OpenAI instead of the cache.
    await embeddings.embed("solo", cache=False)
    assert len(fake_openai.calls) == 2


async def test_cache_embedding_commits_for_reuse(fake_redis, fake_openai):
    vec = await embeddings.embed("later", cache=False)
    await embeddings.cache_embedding("later", vec)
    before = len(fake_openai.calls)
    # Now cached: a subsequent embed reuses it with no new OpenAI call.
    again = await embeddings.embed("later")
    assert again == pytest.approx(vec)
    assert len(fake_openai.calls) == before


async def test_embed_batch_mixes_cache_and_fetch(fake_redis, fake_openai):
    # Prime cache for "aa".
    await embeddings.embed("aa")
    assert len(fake_openai.calls) == 1

    out = await embeddings.embed_batch(["aa", "bbb", "cccc"])
    assert len(out) == 3
    assert out[0] == [2.0, 0.0]  # from cache
    # Only the two misses were sent to OpenAI.
    assert fake_openai.calls[-1] == ["bbb", "cccc"]


async def test_embed_batch_empty(fake_redis, fake_openai):
    assert await embeddings.embed_batch([]) == []
    assert fake_openai.calls == []


async def test_batches_chunked_at_100(fake_redis, fake_openai):
    texts = [f"text-number-{i}" for i in range(250)]
    out = await embeddings.embed_batch(texts)
    assert len(out) == 250
    # 250 items → 3 OpenAI calls (100 + 100 + 50).
    assert [len(c) for c in fake_openai.calls] == [100, 100, 50]
