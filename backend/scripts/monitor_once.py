"""Probe readiness once; exit nonzero on failure. Suitable for an external runner."""
import argparse
import asyncio
import json
import os
import time
from urllib.parse import urlsplit

import httpx


async def probe(base_url: str, token: str) -> dict:
    parsed = urlsplit(base_url)
    if parsed.username or parsed.query or parsed.fragment or not parsed.hostname:
        raise ValueError('Use a plain server URL without credentials or query parameters')
    if parsed.scheme != 'https' and not (parsed.scheme == 'http' and parsed.hostname in ('localhost', '127.0.0.1', '::1')):
        raise ValueError('Remote monitoring requires HTTPS')
    if not token:
        raise ValueError('BASKR_MONITOR_TOKEN is required')
    start = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            response = await client.get(base_url.rstrip('/') + '/api/health/ready', headers={'Authorization': f'Bearer {token}'})
        ready = response.status_code == 200 and response.json().get('ready') is True
        return {'ready': ready, 'status_code': response.status_code, 'latency_ms': round((time.monotonic()-start)*1000)}
    except (httpx.HTTPError, ValueError):
        return {'ready': False, 'status_code': None, 'latency_ms': round((time.monotonic()-start)*1000)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('url')
    args = parser.parse_args()
    result = asyncio.run(probe(args.url, os.getenv('BASKR_MONITOR_TOKEN', '')))
    print(json.dumps(result))
    raise SystemExit(0 if result['ready'] else 1)
