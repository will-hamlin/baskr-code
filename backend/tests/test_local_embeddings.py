import json
from unittest.mock import AsyncMock

import httpx
import pytest

from app import config, embeddings, vector_store
from app.models import ContextItem


@pytest.fixture(autouse=True)
def reset_config():
    config.get_config.cache_clear()
    yield
    config.get_config.cache_clear()
    vector_store.reset_indexes()


async def test_ollama_transport_and_cache_space(fake_redis, monkeypatch):
    before = embeddings.text_hash('same')
    monkeypatch.setenv('EMBEDDING_PROVIDER', 'ollama')
    monkeypatch.setenv('EMBEDDING_MODEL', 'local-test')
    monkeypatch.setenv('EMBEDDING_DIMS', '2')
    config.get_config.cache_clear()
    assert embeddings.text_hash('same') != before
    calls = []
    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={'embeddings': [[1.0, 2.0]]})
    original = httpx.AsyncClient
    monkeypatch.setattr(embeddings.httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    assert await embeddings.embed('same') == [1, 2]
    assert await embeddings.embed('same') == [1, 2]
    assert len(calls) == 1 and calls[0]['truncate'] is False
    assert vector_store._space_name(vector_store.CONTEXT_INDEX) != vector_store.CONTEXT_INDEX
    assert not vector_store._space_name(vector_store.CONTEXT_PREFIX).startswith(vector_store.CONTEXT_PREFIX)


@pytest.mark.parametrize('vectors', [[], [[1]], [[0, 0]], [[1, float('nan')]], [[True, 1]], [[1, 2], [3, 4]]])
def test_bad_vectors_fail_before_cache(monkeypatch, vectors):
    monkeypatch.setenv('EMBEDDING_DIMS', '2')
    with pytest.raises(ValueError):
        embeddings._validate_vectors(vectors, 1)


def test_local_endpoint_and_dimension_limits(monkeypatch):
    monkeypatch.setenv('OLLAMA_URL', 'https://outside.example')
    with pytest.raises(ValueError):
        config.get_config()


@pytest.mark.integration
async def test_model_spaces_have_separate_real_indexes(redis_stack, monkeypatch):
    monkeypatch.setenv('EMBEDDING_PROVIDER', 'ollama')
    monkeypatch.setenv('EMBEDDING_MODEL', 'model-a')
    monkeypatch.setenv('EMBEDDING_DIMS', '2')
    monkeypatch.setattr(vector_store, 'embed_batch', AsyncMock(return_value=[[1.0, 0.0]]))
    vector_store.reset_indexes()
    await vector_store.build_context_index([ContextItem(text='first')])
    first_name = vector_store._space_name(vector_store.CONTEXT_INDEX)
    assert len(await vector_store.search_context([1, 0])) == 1
    monkeypatch.setenv('EMBEDDING_MODEL', 'model-b')
    config.get_config.cache_clear()
    vector_store.reset_indexes()
    await vector_store.build_context_index([ContextItem(text='second')])
    assert first_name != vector_store._space_name(vector_store.CONTEXT_INDEX)
    assert (await vector_store.search_context([1, 0]))[0].item.text == 'second'
    vector_store.reset_indexes()
