from unittest.mock import AsyncMock

import httpx
import pytest

from app import public_fetch as guard


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.1.2.3", "172.16.1.1", "192.168.1.1", "169.254.169.254",
    "100.64.0.1", "224.0.0.1", "0.0.0.0", "240.0.0.1", "::1", "::",
    "fe80::1", "fd00::1", "ff02::1", "::ffff:127.0.0.1", "::ffff:100.64.0.1",
    "::ffff:169.254.169.254", "::ffff:224.0.0.1",
])
def test_nonpublic(address):
    assert not guard._public(address)


@pytest.mark.parametrize("url", [
    "file:///file", "ftp://example.org/file", "http://user@example.org",
    "http://@example.org", "https://example.org:8080/",
])
async def test_invalid_url(monkeypatch, url):
    resolver = AsyncMock()
    monkeypatch.setattr(guard, "_resolve", resolver)
    with pytest.raises(ValueError):
        await guard.fetch_public(url, 100, 1)
    resolver.assert_not_called()


@pytest.mark.parametrize("host", ["2130706433", "0x7f000001", "0177.0.0.1"])
async def test_numeric_alias(monkeypatch, host):
    # AI_NUMERICHOST performs only local numeric parsing, never DNS.
    async def numeric(host, port):
        entries = guard.socket.getaddrinfo(host, port, flags=guard.socket.AI_NUMERICHOST)
        return [entry[4][0] for entry in entries]

    monkeypatch.setattr(guard, "_resolve", numeric)
    with pytest.raises((ValueError, httpx.InvalidURL, guard.socket.gaierror)):
        await guard.fetch_public("http://" + host, 100, 1)


async def test_mixed_resolution(monkeypatch):
    monkeypatch.setattr(guard, "_resolve", AsyncMock(return_value=["1.1.1.1", "10.0.0.1"]))
    with pytest.raises(ValueError, match="Non-public"):
        await guard.fetch_public("https://paper.example", 100, 1)


@pytest.mark.parametrize("mode", ["rebind", "redirect", "limit"])
async def test_pinned_hops(monkeypatch, mode):
    resolver = AsyncMock(side_effect=[["1.1.1.1"], ["127.0.0.1"]])
    if mode == "limit":
        resolver = AsyncMock(return_value=["1.1.1.1"])
    monkeypatch.setattr(guard, "_resolve", resolver)
    seen = []

    def reply(request):
        seen.append(request)
        assert request.url.host == "1.1.1.1"
        assert request.headers["host"] == request.extensions["sni_hostname"] == "paper.example"
        if mode == "rebind":
            return httpx.Response(200, stream=httpx.ByteStream(b"paper"))
        return httpx.Response(302, headers={"location": "/next"})

    monkeypatch.setattr(guard.httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(reply))
    if mode == "rebind":
        assert await guard.fetch_public("https://paper.example", 100, 1) == b"paper"
        resolver.assert_awaited_once()
    else:
        with pytest.raises(ValueError):
            await guard.fetch_public("https://paper.example", 100, 1)
        assert len(seen) == (6 if mode == "limit" else 1)
