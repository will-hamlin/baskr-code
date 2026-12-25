import logging

import pytest

from app.config import get_config
from app.request_limits import RequestBodyLimit


@pytest.mark.parametrize("declared", [True, False])
async def test_body_limit(monkeypatch, declared):
    from starlette.formparsers import MultiPartException
    from starlette.responses import Response

    monkeypatch.setattr(get_config(), "request_max_bytes", 4)
    calls = []
    chunks = iter([b"1234", b"5", b"unread"])
    sent = []

    async def receive():
        calls.append("receive")
        return {"type": "http.request", "body": next(chunks), "more_body": True}

    async def send(message):
        sent.append(message)

    async def app(scope, receive, send):
        calls.append("app")
        try:
            while True:
                await receive()
        except MultiPartException:
            await Response(status_code=400)(scope, receive, send)

    scope = {"type": "http", "path": "/api/search", "headers": [(b"content-length", b"5")] if declared else []}
    await RequestBodyLimit(app)(scope, receive, send)
    assert sent[0]["status"] == 413
    assert calls == ([] if declared else ["app", "receive", "receive"])


@pytest.mark.parametrize("action", ["confirm", "unsubscribe"])
async def test_digest_link_privacy(action, caplog, fake_db):
    import httpx
    from app.main import app

    path = f"/api/digests/{action}"
    target = path + "?tenant=test&token=private-link"
    with caplog.at_level(logging.INFO, logger="uvicorn.access"):
        logging.getLogger("uvicorn.access").info('%s - "%s %s HTTP/%s" %d', "client", "GET", target, "1.1", 200)
    assert path in caplog.text and "private-link" not in caplog.text
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        for method in ("GET", "POST"):
            response = await client.request(method, target)
            assert response.headers["referrer-policy"] == "no-referrer"
            assert response.headers["cache-control"] == "no-store"


async def test_chunked_limit_in_application(fake_db, monkeypatch):
    import httpx
    from app.main import app

    monkeypatch.setattr(get_config(), "request_max_bytes", 5)

    async def chunks():
        yield b'{"q"'
        yield b': "too much"}'
        pytest.fail("read past the cap")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        response = await client.post("/api/search", content=chunks(), headers={"Content-Type": "application/json"})
        assert response.status_code == 413


async def test_pdf_authentication_precedes_body(fake_db, monkeypatch):
    import httpx
    from app.main import app

    monkeypatch.setattr(get_config(), "auth_disabled", False)

    async def chunks():
        pytest.fail("read an unauthenticated upload")
        yield b""

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        response = await client.post("/api/context/pdf", content=chunks())
        assert response.status_code == 401
