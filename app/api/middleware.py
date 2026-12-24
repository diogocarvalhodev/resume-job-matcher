import logging
from hmac import compare_digest

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)
PUBLIC_PATHS = frozenset({"/health", "/docs", "/openapi.json"})
MAX_BODY_BYTES = 256 * 1024
API_KEY_HEADER = "X-API-Key"


class RequestBoundary:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = False

        async def track_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            request = Request(scope)
            if scope["path"] not in PUBLIC_PATHS:
                keys = request.headers.getlist(API_KEY_HEADER)
                # Header values arrive as latin-1. Compare the bytes before reading the body.
                if len(keys) != 1 or not compare_digest(
                    keys[0].encode("latin-1"), request.app.state.api_key
                ):
                    await JSONResponse({"detail": "unauthorized"}, status_code=401)(
                        scope, receive, track_send
                    )
                    return

            body = bytearray()
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                chunk = message.get("body", b"")
                # Content-Length is untrusted. Refuse the chunk before appending any excess.
                if len(body) + len(chunk) > MAX_BODY_BYTES:
                    await JSONResponse({"detail": "request_too_large"}, status_code=413)(
                        scope, receive, track_send
                    )
                    return
                body.extend(chunk)
                if not message.get("more_body", False):
                    break

            delivered = False

            async def bounded_receive() -> Message:
                nonlocal delivered
                if delivered:
                    return await receive()
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}

            await self.app(scope, bounded_receive, track_send)
        except Exception:
            # An exception or traceback may quote the request or a cached result.
            logger.error("internal_error")
            if not started:
                await JSONResponse({"detail": "internal_error"}, status_code=500)(
                    scope, receive, send
                )
