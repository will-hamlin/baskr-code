from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app import main, setup_status
from app.models import ContextItem
from app.observations import record
from app.pipeline import ingestion_loop
from app.storage import store


async def test_status_observations(fake_redis, monkeypatch):
    stamp = datetime.now(timezone.utc)
    monkeypatch.setattr(
        setup_status.scheduler,
        "scheduler",
        SimpleNamespace(
            running=True, get_job=lambda _: SimpleNamespace(next_run_time=stamp)
        ),
    )
    monkeypatch.setattr(
        store,
        "search_indexes",
        AsyncMock(return_value=["baskr:idx:context", "baskr:idx:papers"]),
    )
    monkeypatch.setattr(store, "index_size", AsyncMock(return_value=2))
    await store.add_context(ContextItem(text="Test"))
    for provider in ("classification", "embedding"):
        await record(provider, outcome="ok", last_success=stamp.isoformat())
    settings = await store.get_settings()
    for source in settings.sources_enabled:
        await record("source:" + source, time=stamp.isoformat(), count=1, error=None)
    await record("tick", time=stamp.isoformat(), outcome="ok")
    await record("tenant:default", time=stamp.isoformat(), fetched=1)
    checks = {c["id"]: c for c in (await setup_status.status("default"))["checks"]}
    assert {c["status"] for c in checks.values()} == {"ok"}
    assert checks["counts"]["fetched"] == 1
    other = {c["id"]: c for c in (await setup_status.status("other"))["checks"]}
    assert other["context"]["count"] == 0
    assert "fetched" not in other["counts"]


async def test_failures(fake_redis, monkeypatch):
    for method in ("ping_durable", "ping_working", "search_indexes", "index_size"):
        monkeypatch.setattr(
            store, method, AsyncMock(side_effect=RuntimeError("secret"))
        )
    await record("tick", outcome="error")
    for provider in ("classification", "embedding"):
        await record(provider, outcome="error", cause="quota")
    settings = await store.get_settings()
    for source in settings.sources_enabled:
        await record("source:" + source, count=None, error="rate limit")
    result = await setup_status.status("default")
    assert "secret" not in str(result)
    checks = {c["id"]: c for c in result["checks"]}
    for name in (
        "database",
        "redis",
        "redis_search",
        "tick",
        "scheduler",
        "classification",
        "embedding",
    ):
        assert checks[name]["status"] == "error"
    assert all(
        checks["source:" + s]["status"] == "error" for s in settings.sources_enabled
    )
    assert all(
        checks[n]["status"] == "unknown"
        for n in ("context_index", "papers_index", "counts")
    )


async def test_first_context_wakes_skipped_scheduler(fake_redis, monkeypatch):
    build = Mock()
    monkeypatch.setattr(ingestion_loop.sources, "build_source", build)
    engine = Mock(running=True)
    monkeypatch.setattr(ingestion_loop.scheduler, "scheduler", engine)
    monkeypatch.setattr(ingestion_loop.scheduler, "waiting_for_context", False)
    monkeypatch.setattr(main.vector_store, "build_context_index", AsyncMock())
    assert (await ingestion_loop.run_once())["outcome"] == "skipped_no_context"
    build.assert_not_called()
    await store.add_context(ContextItem(text="Research"))
    await main.rebuild_context_index()
    engine.modify_job.assert_called_once()
    assert engine.modify_job.call_args.kwargs["next_run_time"] <= datetime.now(
        timezone.utc
    )


async def test_probe_cooldown(fake_redis, monkeypatch):
    probe = AsyncMock()
    monkeypatch.setattr(setup_status.embeddings, "_embed_uncached", probe)
    await setup_status.test_provider("embedding", "default")
    with pytest.raises(setup_status.HTTPException) as error:
        await setup_status.test_provider("embedding", "default")
    assert error.value.status_code == 429
    probe.assert_awaited_once_with(["test"], retries=0)


async def test_missing_indexes_keys_and_history(fake_redis, monkeypatch):
    monkeypatch.setattr(store, "search_indexes", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        setup_status,
        "get_config",
        lambda: SimpleNamespace(
            embedding_provider="openai", openai_api_key="", anthropic_api_key=""
        ),
    )
    checks = {c["id"]: c for c in (await setup_status.status("default"))["checks"]}
    assert checks["context_index"]["exists"] is False
    assert checks["papers_index"]["exists"] is False
    assert (
        checks["classification"]["status"] == checks["embedding"]["status"] == "error"
    )
    assert checks["context"]["count"] == 0
    assert checks["tick"]["status"] == "unknown"
    assert all(
        c["status"] == "unknown" for id, c in checks.items() if id.startswith("source:")
    )
    monkeypatch.setattr(
        store, "search_indexes", AsyncMock(return_value=["baskr:idx:context"])
    )
    monkeypatch.setattr(store, "index_size", AsyncMock(return_value=0))
    checks = {c["id"]: c for c in (await setup_status.status("default"))["checks"]}
    assert checks["context_index"]["status"] == "warning"


async def test_local_embeddings_indexes_are_found_under_their_own_names(fake_redis, monkeypatch):
    """Every embedding setup except the default one adds its own space to the index names."""
    from app import config, vector_store

    monkeypatch.setenv("EMBEDDING_PROVIDER", "ollama")
    monkeypatch.setenv("EMBEDDING_MODEL", "nomic-embed-text")
    monkeypatch.setenv("EMBEDDING_DIMS", "768")
    config.get_config.cache_clear()
    try:
        names = [vector_store._context_schema().index.name, vector_store._papers_schema().index.name]
        assert "baskr:idx:context" not in names
        size = AsyncMock(return_value=3)
        monkeypatch.setattr(store, "search_indexes", AsyncMock(return_value=names))
        monkeypatch.setattr(store, "index_size", size)
        checks = {c["id"]: c for c in (await setup_status.status("default"))["checks"]}
    finally:
        config.get_config.cache_clear()
    assert checks["context_index"]["status"] == checks["papers_index"]["status"] == "ok"
    assert [call.args[0] for call in size.await_args_list] == names


@pytest.mark.parametrize(
    "code,expected",
    [(401, "auth"), (402, "quota"), (429, "rate limit"), (None, "network")],
)
async def test_provider_marker_excludes_exception_text(fake_redis, code, expected):
    from app.observations import observed, read

    @observed("embedding")
    async def invoke(fail):
        if fail:
            exc = ConnectionError("private credential in exception")
            exc.status_code = code
            raise exc

    await invoke(False)
    with pytest.raises(ConnectionError):
        await invoke(True)
    marker = await read("embedding")
    assert (
        marker["last_success"] and marker["last_error"] and marker["cause"] == expected
    )
    assert "private" not in str(marker)


async def test_setup_routes_require_auth(fake_redis, monkeypatch):
    import httpx
    from app.config import get_config

    monkeypatch.setattr(get_config(), "auth_disabled", False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app), base_url="http://localhost"
    ) as client:
        assert (await client.get("/api/setup/status")).status_code == 401
        assert (await client.post("/api/setup/test/classification")).status_code == 401


async def test_plain_redis_boot_logs_fix_and_skips_index_build(
    fake_redis, monkeypatch, caplog
):
    from redis.exceptions import ResponseError

    monkeypatch.setattr(store, "startup", AsyncMock())
    monkeypatch.setattr(store, "shutdown", AsyncMock())
    monkeypatch.setattr(
        store,
        "search_indexes",
        AsyncMock(side_effect=ResponseError("unknown command FT._LIST")),
    )
    rebuild = AsyncMock()
    start = AsyncMock()
    monkeypatch.setattr(main, "rebuild_context_index", rebuild)
    monkeypatch.setattr(ingestion_loop.scheduler, "start", start)
    async with main.lifespan(main.app):
        start.assert_not_awaited()
        rebuild.assert_not_awaited()
    assert caplog.text.count("redis/redis-stack-server") == 1
