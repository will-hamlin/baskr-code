"""Boot the current backend on a populated main-era schema."""
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import asyncpg
import fakeredis.aioredis
import httpx
import pytest
import pytest_asyncio

from app import main
from app.auth import hash_token
from app.models import paper_key
from app.storage import db, redis_client, store

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
SCHEMA = Path(__file__).with_name("fixtures") / "main_schema.sql"


@pytest_asyncio.fixture
async def legacy(durable_db):
    schema = "upgrade_" + uuid4().hex
    await durable_db.execute(f"CREATE SCHEMA {schema}")
    try:
        async with asyncpg.create_pool(os.environ["TEST_DATABASE_URL"], min_size=1, max_size=4,
                                       server_settings={"search_path": schema}) as pool:
            db.set_pool(pool)
            await pool.execute(SCHEMA.read_text(encoding="utf-8"))
            yield pool
    finally:
        db.set_pool(durable_db)
        await durable_db.execute(f"DROP SCHEMA {schema} CASCADE")


async def seed(pool):
    await pool.execute("""INSERT INTO settings(data) VALUES ('{"sources_enabled":["openalex"]}');
        INSERT INTO seen_dois(dedup_key) VALUES ('10.test/shared')""")
    for owner in ("lab-a", "lab-b"):
        await pool.execute("INSERT INTO tenants(id,name,token_ref) VALUES ($1,$1,$2)",
                           owner, hash_token(owner + "-token"))
        for query in (
            """INSERT INTO tenant_settings VALUES ($1,'{"vector_threshold":0.7}')""",
            "INSERT INTO context_items(id,tenant_id,type,text) VALUES ($1,$1,'note',$1)",
            "INSERT INTO tenant_metrics VALUES ($1,'flagged',12)",
            "INSERT INTO backfill_seen(dedup_key,tenant_id) VALUES ('shared',$1)",
            "INSERT INTO training_corpora(corpus_hash,tenant_id,content) VALUES ($1,$1,'snapshot')",
            """INSERT INTO training_log(paper_id,tenant_id,title,doi,source,label,reason,feedback,corpus_hash)
               VALUES ('shared',$1,' Shared ',' 10.Test/SHARED ','openalex','EXTENDS','match','saved',$1)""",
            """INSERT INTO relevance_feedback(tenant_id,paper_id,relevance,reason,paper_title)
               VALUES ($1,'shared','relevant',$1,'Shared')""",
        ):
            await pool.execute(query, owner)
        for table in ("archive_papers", "flagged_papers"):
            await pool.execute(f"""INSERT INTO {table}(id,tenant_id,title,source,label,reason)
                VALUES ('shared',$1,$1,'openalex','EXTENDS','match')""", owner)
    # Reproduce an orphan predating main's NOT VALID ownership constraint.
    await pool.execute("""ALTER TABLE training_log DROP CONSTRAINT training_log_tenant_fk;
        INSERT INTO training_log(paper_id,tenant_id,title,source,label,reason,feedback)
        SELECT i::text,'removed',' Duplicate ','openalex','EXTENDS','match','dismissed'
        FROM generate_series(1,1001) i;
        ALTER TABLE training_log ADD CONSTRAINT training_log_tenant_fk FOREIGN KEY (tenant_id)
        REFERENCES tenants(id) ON DELETE RESTRICT NOT VALID""")


async def snapshot(pool, columns):
    result = {}
    for table, names in columns.items():
        rows = await pool.fetch(f"SELECT {', '.join(names)} FROM {table}")
        result[table] = sorted(map(tuple, rows), key=repr)
    return result


async def test_upgrade(legacy, monkeypatch):
    await seed(legacy)
    columns = {}
    for row in await legacy.fetch("""SELECT table_name,column_name FROM information_schema.columns
            WHERE table_schema=current_schema() ORDER BY ordinal_position"""):
        columns.setdefault(row["table_name"], []).append(row["column_name"])
    before = await snapshot(legacy, columns)
    for _ in range(2):
        await db.init_db()
        assert await snapshot(legacy, columns) == before
        assert await legacy.fetchval("""SELECT bool_and(active AND NOT is_operator AND NOT erasure_pending
            AND disclosure_acknowledged_at IS NULL AND quota_overrides='{}') FROM tenants""")
        for row in await legacy.fetch("SELECT * FROM training_log"):
            assert row["dedup_key"] == paper_key(row["title"], row["doi"])
            expected = ("relevant", row["tenant_id"]) if row["paper_id"] == "shared" else (None, None)
            assert (row["relevance"], row["relevance_reason"]) == expected

    monkeypatch.setattr(main.get_config(), "auth_disabled", False)
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(store, "shutdown", AsyncMock())  # fixture owns both pools
    monkeypatch.setattr(store, "search_indexes", AsyncMock())
    monkeypatch.setattr(main, "rebuild_context_index", AsyncMock())
    monkeypatch.setattr(main.vector_store, "recover_papers", AsyncMock())
    monkeypatch.setattr(main.digest_delivery, "register", Mock())
    loop = main.ingestion_loop
    monkeypatch.setattr(loop.scheduler, "start", AsyncMock())
    monkeypatch.setattr(loop.scheduler, "shutdown", Mock())
    provider = SimpleNamespace(fetch=AsyncMock(return_value=[]))
    monkeypatch.setattr(loop.sources, "build_source", lambda *_: provider)
    redis_client.set_redis(redis)
    try:
        async with main.lifespan(main.app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://localhost"
        ) as client:
            for owner in ("lab-a", "lab-b"):
                for route, field in (("papers/flagged", "title"), ("papers/archive", "title"), ("context", "text")):
                    response = await client.get("/api/" + route, headers={"Authorization": "Bearer " + owner + "-token"})
                    assert response.status_code == 200, response.text
                    assert [item[field] for item in response.json()["items"]] == [owner]
            assert (await loop.run_once())["errors"] == 0
            provider.fetch.assert_awaited_once()
    finally:
        redis_client.set_redis(None)
        await redis.aclose()
