"""
OpenAI embedding wrapper.

embed(text: str, *, cache=True) -> list[float]
  - Model: text-embedding-3-small (1536 dims)
  - Caches to Redis string baskr:emb:{sha256(text)} with 7-day TTL to avoid re-embedding
  - cache=False skips the write (speculative embeds); commit later via cache_embedding()

embed_batch(texts: list[str]) -> list[list[float]]
  - Calls OpenAI in batches of 100
  - Checks cache first per item
"""

from __future__ import annotations

import hashlib
import json
import math
import httpx

from openai import AsyncOpenAI

from .observations import observed
from .config import get_config
from .resilience import with_retry
from .storage import redis_client as rc

_BATCH_SIZE = 100

_client: AsyncOpenAI | None = None


def get_client() -> AsyncOpenAI:
    """Lazily-created async OpenAI client singleton."""
    global _client
    if _client is None:
        _client = AsyncOpenAI(api_key=get_config().openai_api_key, max_retries=0)
    return _client


def set_client(client: AsyncOpenAI | None) -> None:
    """Override the client (used by tests)."""
    global _client
    _client = client


def text_hash(text: str) -> str:
    """Never reuse vectors produced by a different model space."""
    return hashlib.sha256((embedding_namespace() + '\0' + text.strip()).encode()).hexdigest()


def embedding_namespace() -> str:
    cfg = get_config()
    identity = [cfg.embedding_provider, cfg.embedding_model, cfg.embedding_dims, cfg.embedding_revision]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:16]


def _validate_vectors(vectors: list, count: int) -> list[list[float]]:
    dims = get_config().embedding_dims
    if not isinstance(vectors, list) or len(vectors) != count:
        raise ValueError('Embedding response does not match input count')
    for vector in vectors:
        if not isinstance(vector, list) or len(vector) != dims or not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in vector
        ) or not any(vector):
            raise ValueError('Embedding has invalid dimensions or numeric values')
    return vectors


@observed("embedding")
async def _embed_uncached(texts: list[str], *, retries: int = 3) -> list[list[float]]:
    """Call OpenAI for a list of texts (no caching), batched at _BATCH_SIZE."""
    cfg = get_config()
    if cfg.embedding_provider == 'ollama':
        vectors = []
        async with httpx.AsyncClient(timeout=120, follow_redirects=False) as client:
            for start in range(0, len(texts), _BATCH_SIZE):
                chunk = texts[start:start + _BATCH_SIZE]
                response = await client.post(cfg.ollama_url + '/api/embed', json={
                    'model': cfg.embedding_model, 'input': chunk,
                    'dimensions': cfg.embedding_dims, 'truncate': False,
                })
                response.raise_for_status()
                vectors.extend(_validate_vectors(response.json().get('embeddings'), len(chunk)))
        return vectors
    client = get_client()
    vectors: list[list[float]] = []
    for start in range(0, len(texts), _BATCH_SIZE):
        chunk = texts[start : start + _BATCH_SIZE]
        resp = await with_retry(
            lambda chunk=chunk: client.embeddings.create(
                model=cfg.embedding_model, input=chunk, dimensions=cfg.embedding_dims
            ),
            label="openai.embeddings", retries=retries,
        )
        # OpenAI guarantees results in input order, but sort defensively.
        ordered = sorted(resp.data, key=lambda d: d.index)
        if [d.index for d in ordered] != list(range(len(chunk))):
            raise ValueError('Embedding response contains missing or duplicate indices')
        vectors.extend(_validate_vectors([d.embedding for d in ordered], len(chunk)))
    return vectors


async def embed(text: str, *, cache: bool = True) -> list[float]:
    """Embed a single string, using the Redis cache when possible.

    A cache hit is always reused. On a miss the vector is written back only when
    ``cache`` is True. Callers running a speculative embedding — e.g. the
    screener's pre-filter, where most papers are about to be discarded — pass
    ``cache=False`` and later commit the survivors via :func:`cache_embedding`,
    so failing papers never pollute the cache.
    """
    h = text_hash(text)
    cached = await rc.get_cached_embedding(h)
    if cached is not None:
        return cached
    vector = (await _embed_uncached([text]))[0]
    if cache:
        await rc.set_cached_embedding(h, vector)
    return vector


async def cache_embedding(text: str, vector: list[float]) -> None:
    """Persist an already-computed embedding under its text hash.

    Pairs with ``embed(text, cache=False)``: embed speculatively, then commit to
    the cache only once the caller decides the vector is worth keeping.
    """
    await rc.set_cached_embedding(text_hash(text), vector)


async def embed_batch(texts: list[str]) -> list[list[float]]:
    """Embed many strings. Cache hits are reused; misses are fetched in batches.

    Returns vectors aligned 1:1 with the input order.
    """
    if not texts:
        return []

    hashes = [text_hash(t) for t in texts]
    results: list[list[float] | None] = []
    misses: list[str] = []
    miss_positions: list[int] = []

    for i, h in enumerate(hashes):
        cached = await rc.get_cached_embedding(h)
        results.append(cached)
        if cached is None:
            misses.append(texts[i])
            miss_positions.append(i)

    if misses:
        fetched = await _embed_uncached(misses)
        for pos, vector in zip(miss_positions, fetched):
            results[pos] = vector
            await rc.set_cached_embedding(hashes[pos], vector)

    # All positions are now filled.
    return [vec for vec in results if vec is not None]
