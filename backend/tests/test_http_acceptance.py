"""HTTP acceptance stories against the throwaway Postgres and Redis Stack services."""
import asyncio

import httpx
import pytest
import pytest_asyncio

from app import config, main
from app.models import TenantKind
from app.storage import store
from scripts.issue_tenant_token import _issue

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture
async def api(durable_db, redis_stack, monkeypatch):
    monkeypatch.setenv("AUTH_DISABLED", "false")
    monkeypatch.setenv("API_AUTH_TOKEN", "")
    config.get_config.cache_clear()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://acceptance") as client:
            yield client
    finally:
        config.get_config.cache_clear()


async def sign_in(api, name, operator=False):
    tenant, token = await _issue(name, name, TenantKind.LAB, operator)
    headers = {"Authorization": f"Bearer {token}"}
    response = await api.get("/api/auth/session", headers=headers)
    assert response.status_code == 200
    assert response.json()["tenant"] == {
        "id": tenant.id, "name": name, "kind": "lab", "is_operator": operator,
    }
    assert (await api.post("/api/workspace/disclosure", headers=headers)).status_code == 200
    return headers


async def test_operator_can_run_empty_tick_but_researchers_cannot(api):
    operator = await sign_in(api, "operations", operator=True)
    researchers = [await sign_in(api, name) for name in ("protein", "economics")]
    for headers in researchers:
        for method, path in [
            ("GET", "metrics"), ("GET", "settings"), ("PUT", "settings"),
            ("POST", "ingest/run"), ("GET", "health/ready"), ("GET", "monitoring"),
            ("GET", "dev/status"), ("GET", "dev/metrics"), ("POST", "setup/test/redis"),
        ]:
            response = await api.request(method, "/api/" + path, headers=headers,
                                         json={} if method == "PUT" else None)
            assert response.status_code == 403, (method, path, response.text)

    path = "/api/first-session/sources"
    for name, headers in zip(("protein", "economics"), researchers):
        criteria = {"pubmed": [name]}
        result = await api.put(path, headers=headers, json={"criteria": criteria})
        assert result.status_code == 200
        assert await store.get_source_criteria(name) == criteria
    for name, headers in zip(("protein", "economics"), researchers):
        assert (await api.get(path, headers=headers)).json()["criteria"] == {"pubmed": [name]}

    tick = await api.post("/api/ingest/run", headers=operator)
    assert tick.status_code == 200
    assert tick.json() == dict(scanned=0, flagged=0, discarded=0, errors=0,
                               outcome="skipped_no_context")
    assert await store.count_seen() == 0


async def test_local_workspace_and_production_guard(api, monkeypatch):
    monkeypatch.setenv("AUTH_DISABLED", "true")
    monkeypatch.setenv("ENV", "development")
    config.get_config.cache_clear()
    # Without sign-in, only this computer may use the server.
    assert (await api.get("/api/auth/session")).status_code == 403
    api.base_url = "http://localhost"
    session = await api.get("/api/auth/session")
    assert session.status_code == 200
    assert session.json()["tenant"]["id"] == "default"
    assert session.json()["tenant"]["is_operator"]
    assert (await api.get("/api/settings")).status_code == 200
    assert await store.get_tenant("default") is not None

    monkeypatch.setenv("ENV", "production")
    config.get_config.cache_clear()
    with pytest.raises(RuntimeError, match="AUTH_DISABLED=true is forbidden in production"):
        async with main.app.router.lifespan_context(main.app):
            pytest.fail("production accepted local mode")

@pytest.fixture
def providers(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app import embeddings, llm
    from tests.test_verification_gate import _StubOpenAI

    monkeypatch.setenv("AUTO_QUESTIONS_ENABLED", "false")
    monkeypatch.setenv("BACKFILL_ENABLED", "true")
    monkeypatch.setenv("PDF_DOWNLOAD_ENABLED", "false")
    config.get_config.cache_clear()
    embeddings.set_client(_StubOpenAI())
    message = SimpleNamespace(content=[SimpleNamespace(text='{"label":"ANSWERS","reason":"protein evidence"}')])
    messages = SimpleNamespace(create=AsyncMock(return_value=message))
    llm.set_client(SimpleNamespace(messages=messages))
    statuses = []
    messages.work = {"title": "Protein <script>alert(1)</script>", "doi": "10/test",
                     "abstract_inverted_index": {"protein": [0], "folding": [1]}}
    def openalex(request):
        assert request.url.host == "api.openalex.org", request.url
        work = messages.work
        return httpx.Response(statuses.pop(0) if statuses else 200, json={"results": [work, work]})
    # ASGITransport is separate, so every outbound HTTPX request hits this boundary.
    async def external(transport, request):
        return openalex(request)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", external)
    try:
        yield statuses, messages
    finally:
        embeddings.set_client(None)
        llm.set_client(None)
        config.get_config.cache_clear()


async def add_context(api, headers, text):
    response = await api.post("/api/context/text?defer_backfill=true", headers=headers,
                              json={"text": text})
    assert response.status_code == 200, response.text
    return response.json()["id"]


async def guided_run(api, headers, item):
    path = "/api/first-session/runs/"
    response = await api.post(path + item, headers=headers)
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]
    report = await api.get(path + run_id, headers=headers)
    assert report.status_code == 200
    return run_id, report.json()


async def test_backfill_review_and_source_failure(api, providers):
    statuses, messages = providers
    owner = await sign_in(api, "protein")
    peer = await sign_in(api, "economics")
    item = await add_context(api, owner, "protein folding")
    await add_context(api, peer, "market economics")
    assert (await api.get("/api/first-session/criteria/" + item, headers=peer)).status_code == 404
    run_id, report = await guided_run(api, owner, item)
    assert await store.get_backfill_run("protein", run_id) == report
    assert (await api.get("/api/first-session/runs/" + run_id, headers=peer)).status_code == 404
    assert report["status"] == "complete"
    assert report["recalled"] == report["screened"] == report["flagged"] == 1
    assert report["errors"] == report["discarded"] == report["already_seen"] == 0
    messages.create.assert_awaited_once()
    feed = "/api/papers/flagged"
    paper, = (await api.get(feed, headers=owner)).json()["items"]
    assert report["flagged_ids"] == [paper["id"]]
    assert (paper["label"], paper["reason"]) == ("ANSWERS", "protein evidence")
    assert [match["id"] for match in paper["matched_context"]] == [item]
    path = "/api/papers/" + paper["id"]
    for action in ("save", "dismiss", "restore"):
        assert (await api.post(path + "/" + action, headers=peer)).status_code == 404
    assert (await api.post(path + "/save", headers=owner)).status_code == 200
    context = "/api/context/" + item
    for method, route, body in [
        ("PUT", context, {"text": "peer edit"}),
        ("DELETE", context, None),
        ("POST", context + "/backfill", None),
        ("POST", "/api/first-session/runs/" + item, None),
        ("GET", context + "/evidence", None),
        ("PUT", context + "/evidence/" + paper["id"], {"relation": "supports", "explanation": "peer edit"}),
        ("DELETE", context + "/evidence/" + paper["id"], None),
        ("GET", path + "/note", None),
        ("PUT", path + "/note", {"note": "peer note"}),
        ("POST", "/api/papers/export", {"paper_ids": [paper["id"]]}),
    ]:
        response = await api.request(method, route, headers=peer, json=body)
        assert response.status_code == 404, (method, route, response.text)
    assert (await api.delete(path + "/save", headers=peer)).status_code == 200
    assert (await api.get("/api/papers/archive", headers=owner)).json()["items"][0]["id"] == paper["id"]
    assert (await api.get(feed + "?tenant_id=protein", headers=peer)).json()["items"] == []
    metrics = (await api.get("/api/metrics/tenant?tenant_id=protein", headers=peer)).json()
    assert metrics == {"tenant_id": "economics", "counters": {}}
    assert (await api.post(path + "/dismiss", headers=owner)).status_code == 200
    assert (await api.get(feed, headers=owner)).json()["items"] == []
    assert (await api.post(path + "/restore", headers=owner)).status_code == 200
    assert (await api.get(feed, headers=owner)).json()["items"][0]["id"] == paper["id"]
    for relevance in ("relevant", "irrelevant"):
        body = dict(relevance=relevance, reason="reviewed by researcher")
        assert (await api.put(path + "/feedback", json=body, headers=peer)).status_code == 404
        assert (await api.put(path + "/feedback", json=body, headers=owner)).status_code == 200
        quality = (await api.get("/api/feedback/quality", headers=owner)).json()
        assert quality == dict(flagged=1, useful=int(relevance == "relevant"),
                               irrelevant=int(relevance == "irrelevant"))
    assert (await api.get(path + "/feedback", headers=peer)).json() == {"feedback": None}
    statuses.append(400)
    _, failed = await guided_run(api, owner, item)
    assert failed["errors"] == 1 and failed["screened"] == 0
    assert failed["failures"][0]["step"] == "source_unreachable"


async def test_verified_digest_crosses_window_once(api, providers, monkeypatch, restart):
    from datetime import UTC, datetime, timedelta
    from app import digest_delivery as delivery

    sent = []
    monkeypatch.setattr(delivery, "transmit", lambda config, msg: sent.append(msg))
    for key, value in dict(SMTP_HOST="smtp.invalid", EMAIL_FROM="baskr@example.org",
                           PUBLIC_BASE_URL="https://workspace.example.org").items():
        monkeypatch.setenv("DIGEST_" + key, value)
    owner = await sign_in(api, "protein")
    peer = await sign_in(api, "economics")
    item = await add_context(api, owner, "protein folding")
    _, report = await guided_run(api, owner, item)
    paper_time = datetime.fromisoformat(report["top_paper"]["flagged_at"])
    boundary = paper_time.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    class Clock(datetime):
        current = boundary - timedelta(minutes=1)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)
    monkeypatch.setattr(delivery, "datetime", Clock)
    path = "/api/digests/preferences"
    prefs = dict(address="reader@example.org", hour=boundary.hour)
    for headers, address in [(owner, prefs["address"]), (peer, "peer@example.org")]:
        assert (await api.put(path, headers=headers, json=dict(prefs, address=address))).status_code == 200
    assert (await api.put(path, headers=peer, json=dict(address="peer@example.org", enabled=True))).status_code == 409
    peer_prefs = (await api.get(path + "?tenant_id=protein", headers=peer)).json()
    assert peer_prefs["address"] == "peer@example.org"
    assert (await api.post("/api/digests/verify", headers=owner)).status_code == 200
    verification, = sent
    link = verification.get_content().strip().splitlines()[-1]
    assert (await api.get(link)).status_code == 200
    assert not (await api.get(path, headers=owner)).json()["verified"]
    assert (await api.post(link)).status_code == 200
    assert (await api.put(path, headers=owner, json=dict(prefs, enabled=True))).status_code == 200
    await delivery.run_due()
    assert len(sent) == 1
    Clock.current = boundary
    await delivery.run_due()
    async with restart():
        await delivery.run_due()
    _, digest = sent
    assert digest["To"] == prefs["address"]
    html = digest.get_body(preferencelist=("html",)).get_content()
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<script>" not in html
    assert (await store.last_digest("protein"))["status"] == "sent"
    assert await store.last_digest("economics") is None
    assert (await api.post(digest["List-Unsubscribe"].strip("<>"))).status_code == 200
    assert not (await api.get(path, headers=owner)).json()["enabled"]


@pytest.mark.parametrize("result_type", ["succeeded", "errored", "expired"])
async def test_timed_out_batch_reconciles_without_resubmission(api, providers, monkeypatch, result_type, restart):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.models import Source

    _, messages = providers
    monkeypatch.setenv("BATCH_POLL_TIMEOUT_SECONDS", "0")
    config.get_config.cache_clear()
    owner = await sign_in(api, "protein")
    operator = await sign_in(api, "operations", operator=True)
    await add_context(api, owner, "protein folding")
    settings = await store.get_settings()
    settings.sources_enabled = [Source.OPENALEX]
    await store.put_settings(settings)
    batches = SimpleNamespace(create=AsyncMock(return_value=SimpleNamespace(id="provider-batch")),
                              retrieve=AsyncMock(return_value=SimpleNamespace(processing_status="in_progress")))
    messages.batches = batches
    async def entries():
        yield SimpleNamespace(custom_id="p0", result=SimpleNamespace(type=result_type,
                              message=messages.create.return_value))
    batches.results = AsyncMock(side_effect=lambda _: entries())
    async def tick():
        response = await api.post("/api/ingest/run", headers=operator)
        assert response.status_code == 200
        return response.json()
    assert (await tick())["flagged"] == 0
    batch, = await store.pending_batches()
    assert batch["id"] == "provider-batch"
    batches.retrieve.return_value.processing_status = "ended"
    async with restart() as fresh:
        response = await fresh.get("/api/papers/flagged", headers=owner)
        assert response.json()["total"] == 1
    assert (await tick())["scanned"] == 0
    batches.create.assert_awaited_once()
    assert messages.create.await_count == int(result_type != "succeeded")
    assert await store.pending_batches() == []
    assert (await api.get("/api/papers/flagged", headers=owner)).json()["total"] == 1
    counters = (await api.get("/api/metrics/tenant", headers=owner)).json()["counters"]
    assert counters["screened"] == counters["flagged"] == 1
    assert await store.count_training_log("protein") == 1


@pytest_asyncio.fixture
async def restart(durable_db, redis_stack, monkeypatch):
    """Boot a second ASGI app with fresh connections and explicitly driven ticks."""
    from contextlib import asynccontextmanager
    import os
    import asyncpg
    from fastapi import FastAPI
    from app import vector_store
    from app.pipeline import ingestion_loop
    from app.storage import db, redis_client, workspace_db

    fences = []

    async def fresh_fence():
        # Shutdown closes the fence pool; the next app (or the outer one) needs its own.
        fence = await asyncpg.create_pool(os.environ["TEST_DATABASE_URL"], min_size=0, max_size=4)
        fences.append(fence)
        workspace_db._fence_pool = fence

    class ManualScheduler(ingestion_loop.IngestionScheduler):
        async def start(self, run_immediately=False):
            await super().start(run_immediately=False)
            self.scheduler.pause()

    @asynccontextmanager
    async def boot():
        old_redis = redis_client.get_redis()
        pool = await asyncpg.create_pool(os.environ["TEST_DATABASE_URL"], min_size=1, max_size=4)
        db.set_pool(pool)
        await fresh_fence()
        redis_client.set_redis(None)
        vector_store.reset_indexes()
        app = FastAPI(lifespan=main.lifespan)
        app.router.routes.extend(main.app.router.routes)
        monkeypatch.setattr(ingestion_loop, "scheduler", ManualScheduler())
        try:
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                             base_url="http://restart") as client:
                    yield client
        finally:
            db.set_pool(durable_db)
            await fresh_fence()
            redis_client.set_redis(old_redis)
            await pool.close()
    yield boot
    workspace_db._fence_pool = None
    for fence in fences:
        await fence.close()


async def test_redis_wipe_preserves_search(api, providers, restart):
    from app.storage import redis_client
    owner = await sign_in(api, "protein")
    item = await add_context(api, owner, "protein folding")
    _, report = await guided_run(api, owner, item)
    expected = report["flagged_ids"]
    assert len(expected) == 1
    async def hits(client):
        response = await client.post("/api/search", headers=owner, json={"question": "protein"})
        assert response.status_code == 200
        return [hit["paper"]["id"] for hit in response.json()]
    assert await hits(api) == expected
    await redis_client.get_redis().flushdb()
    async with restart() as fresh:
        feed = (await fresh.get("/api/papers/flagged", headers=owner)).json()
        assert [paper["id"] for paper in feed["items"]] == expected
        async with asyncio.timeout(10):
            while await hits(fresh) != expected:
                await asyncio.sleep(0.05)
        _, messages = providers
        messages.work = dict(messages.work, doi="10/after-wipe", title="New protein study")
        _, after_wipe = await guided_run(fresh, owner, item)
        assert after_wipe["flagged"] == 1
        assert after_wipe["top_paper"]["matched_context"][0]["id"] == item


async def test_forward_tick_fetches_union_and_screens_each_paper_once(api, providers, monkeypatch, durable_db):
    from collections import Counter
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app import embeddings
    from app.models import Source
    from app.pipeline import sources

    _, messages = providers
    operator = await sign_in(api, "operations", operator=True)
    protein = await sign_in(api, "protein")
    markets = await sign_in(api, "markets")
    for headers, context, category in [(protein, "protein folding", "q-bio.BM"),
                                       (markets, "market economics", "econ.GN")]:
        await add_context(api, headers, context)
        response = await api.put("/api/first-session/sources", headers=headers,
                                 json={"criteria": {"arxiv": [category]}})
        assert response.status_code == 200
    settings = await store.get_settings()
    settings.sources_enabled = [Source.ARXIV, Source.OPENALEX]
    settings.source_options = {"arxiv": ["cs.LG"]}
    await store.put_settings(settings)

    fetched = []
    async def fetch(transport, request):
        if request.url.host == "api.openalex.org":
            fetched.append("openalex")
            return httpx.Response(200, json={"results": [
                {"title": "Protein study", "doi": "10/protein", "abstract_inverted_index": {"protein": [0]}},
                {"title": "Ceramic glazes", "doi": "10/glaze"}]})
        assert request.url.host == "export.arxiv.org"
        fetched.append(request.url.params["search_query"])
        entries = "".join(f"<entry><title>{title}</title><summary>{abstract}</summary><arxiv:doi>{doi}</arxiv:doi></entry>"
                          for title, abstract, doi in [("Protein study", "protein", "10/protein"),
                                                       ("Market study", "market", "10/market"),
                                                       ("Market background", "market background", "10/discard")])
        return httpx.Response(200, text='<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">'
                              + entries + "</feed>")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fetch)
    monkeypatch.setitem(sources._REQUEST_INTERVALS, "export.arxiv.org", 0)
    embedder = embeddings.get_client().embeddings
    calls = AsyncMock(wraps=embedder.create)
    monkeypatch.setattr(embedder, "create", calls)

    batches = SimpleNamespace(create=AsyncMock(return_value=SimpleNamespace(id="union")),
                              retrieve=AsyncMock(return_value=SimpleNamespace(processing_status="ended")))
    messages.batches = batches
    async def entries():
        for request in batches.create.await_args.kwargs["requests"]:
            prompt = request["params"]["messages"][0]["content"]
            if "Title: Market study" in prompt:
                result = SimpleNamespace(type="errored")
            else:
                label = "BACKGROUND" if "Title: Market background" in prompt else "ANSWERS"
                block = SimpleNamespace(text='{"label":"' + label + '","reason":"scripted decision"}')
                result = SimpleNamespace(type="succeeded", message=SimpleNamespace(content=[block]))
            yield SimpleNamespace(custom_id=request["custom_id"], result=result)
    batches.results = AsyncMock(side_effect=lambda _: entries())
    trigger = await api.post("/api/ingest/run", headers=operator)
    assert trigger.json() == dict(scanned=4, flagged=2, discarded=2, errors=0)
    assert sorted(fetched) == sorted(["openalex", "cat:cs.LG", "cat:q-bio.BM", "cat:econ.GN"])
    assert Counter(t for call in calls.await_args_list for t in call.kwargs["input"]) == Counter(
        ["protein", "market", "market background", "Ceramic glazes"])
    batches.create.assert_awaited_once()
    messages.create.assert_awaited_once()
    assert await store.count_seen() == 4
    for headers, doi, screened in [(protein, "10/protein", 1), (markets, "10/market", 2)]:
        paper, = (await api.get("/api/papers/flagged", headers=headers)).json()["items"]
        assert paper["doi"] == doi
        counters = (await api.get("/api/metrics/tenant", headers=headers)).json()["counters"]
        assert counters["screened"] == screened and counters["flagged"] == 1
    discard = await durable_db.fetchrow("SELECT tenant_id, label FROM training_log WHERE discarded")
    assert tuple(discard) == ("markets", "BACKGROUND")


async def test_relevance_survives_pruning_and_same_doi_rescreen(api, providers, durable_db):
    _, messages = providers
    owner = await sign_in(api, "protein")
    item = await add_context(api, owner, "protein folding")
    _, first = await guided_run(api, owner, item)
    old_id, = first["flagged_ids"]
    mark = dict(relevance="irrelevant", reason="Different experimental conditions")
    assert (await api.put(f"/api/papers/{old_id}/feedback", headers=owner, json=mark)).status_code == 200
    original = dict(messages.work)
    messages.work = dict(original, doi="10/new", title="Second protein study")
    _, second = await guided_run(api, owner, item)
    assert second["flagged"] == 1
    await store.prune_flagged(1)
    assert await store.get_flagged("protein", old_id) is None
    async def judgment(paper_id):
        return await durable_db.fetchval("SELECT relevance FROM training_log WHERE tenant_id=$1 AND paper_id=$2",
                                         "protein", paper_id)
    assert await judgment(old_id) == "irrelevant"
    # Advance the claim to its post-retention state before fetching the DOI again.
    await store.unmark_backfill_seen(original["doi"], "protein")
    messages.work = original
    _, repeated = await guided_run(api, owner, item)
    current_id, = repeated["flagged_ids"]
    current = await judgment(current_id)
    assert current_id == old_id
    assert current == "irrelevant"
