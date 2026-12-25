"""Fetch metadata-supplied URLs directly, pinning each connection to a public IP."""
import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

import httpx


async def _resolve(host, port):
    records = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [record[4][0] for record in records]


def _public(address):
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip.is_site_local or ip.sixtofour or ip.teredo:
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_link_local)


async def fetch_public(url: str, max_bytes: int, timeout: float) -> bytes:
    async with asyncio.timeout(timeout):
        for hop in range(6):
            if "@" in urlsplit(url).netloc:
                raise ValueError("URL credentials are forbidden")
            target = httpx.URL(url)
            if target.scheme not in ("http", "https") or not target.host or target.userinfo:
                raise ValueError("Unsupported destination")
            port = 443 if target.scheme == "https" else 80
            if target.port not in (None, port):
                raise ValueError("Unsupported port")
            host = target.raw_host.decode("ascii")
            addresses = await _resolve(host, port)
            if not addresses or not all(_public(address) for address in addresses):
                raise ValueError("Non-public destination")

            # One direct transport per hop prevents proxying and cross-origin pool reuse.
            request = httpx.Request("GET", target.copy_with(host=addresses[0]),
                                    headers={"Host": target.netloc, "Accept-Encoding": "identity"},
                                    extensions={"sni_hostname": host,
                                                "timeout": httpx.Timeout(timeout).as_dict()})
            async with httpx.AsyncHTTPTransport(trust_env=False) as transport:
                response = await transport.handle_async_request(request)
                try:
                    if response.is_redirect and "location" in response.headers and hop < 5:
                        location = response.headers["location"]
                        if "@" in urlsplit(location).netloc:
                            raise ValueError("Redirect credentials are forbidden")
                        url = str(target.join(location))
                        continue
                    if not response.is_success or response.headers.get("content-encoding", "identity").lower() != "identity":
                        raise ValueError("Unsupported download response")
                    data = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(data) + len(chunk) > max_bytes:
                            raise ValueError("Download exceeds byte limit")
                        data.extend(chunk)
                    return bytes(data)
                finally:
                    await response.aclose()
