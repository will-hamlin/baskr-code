from starlette.datastructures import Headers, MutableHeaders
from starlette.formparsers import MultiPartException
from starlette.responses import JSONResponse

from .config import get_config


class RequestBodyLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"].rstrip("/")
        cfg = get_config()
        limit = cfg.request_max_bytes
        if path == "/api/context/pdf":
            limit = cfg.pdf_max_bytes + 65536
        elif path in {"/api/library/import", "/api/library/preview"}:
            # Match the library content cap, with room for its JSON envelope.
            limit = 1_000_000 + 65536

        async def send_headers(message):
            if message["type"] == "http.response.start" and path in {
                "/api/digests/confirm", "/api/digests/unsubscribe"
            }:
                headers = MutableHeaders(scope=message)
                headers["Referrer-Policy"] = "no-referrer"
                headers["Cache-Control"] = "no-store"
            await send(message)

        error = JSONResponse({"detail": "Request body too large"}, status_code=413)
        length = Headers(scope=scope).get("content-length")
        if length is not None:
            if not length.isascii() or not length.isdecimal():
                return await JSONResponse({"detail": "Invalid Content-Length"}, 400)(scope, receive, send_headers)
            digits = length.lstrip("0")
            if len(digits) > len(str(limit)) or int(digits or "0") > limit:
                return await error(scope, receive, send_headers)

        size = 0

        async def bounded_receive():
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > limit:
                # MultipartParser closes partial temporary files on this exception.
                raise MultiPartException("Request body too large")
            return message

        async def bounded_send(message):
            if size <= limit:
                await send_headers(message)
            elif message["type"] == "http.response.start":
                await error(scope, receive, send_headers)

        await self.app(scope, bounded_receive, bounded_send)
