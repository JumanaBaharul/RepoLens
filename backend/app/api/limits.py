import asyncio
from time import monotonic

from fastapi import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from app.api.errors import APIError, error_response


class RequestLimits:
    """Process-local admission control for the single-worker demo."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.windows: dict[str, tuple[int, int]] = {}
        self.window = -1

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive)
        settings = request.app.state.settings
        now = int(monotonic() // 60)
        if now != self.window:
            self.windows.clear()
            self.window = now
        peer = request.client.host if request.client else "unknown"
        count, imports = self.windows.get(peer, (0, 0))
        path = scope["path"].rstrip("/")
        expensive = path in {"/api/v1/repositories/github", "/api/v1/repositories/zip"} or (
            path.startswith("/api/v1/jobs/") and path.endswith("/retry")
        )
        if (
            count >= settings.mutation_limit_per_minute
            or (expensive and imports >= settings.import_limit_per_minute)
            or (peer not in self.windows and len(self.windows) >= 4096)
        ):
            response = error_response(request, APIError(429, "rate_limited", "Retry shortly."))
            response.headers["Retry-After"] = str(max(1, 60 - int(monotonic() % 60)))
            await response(scope, receive, send)
            return
        self.windows[peer] = (count + 1, imports + int(expensive))
        if path == "/api/v1/repositories/zip":
            await self.app(scope, receive, send)
            return
        body = bytearray()
        try:
            async with asyncio.timeout(15):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    fragment = message.get("body", b"")
                    if len(body) + len(fragment) > settings.json_body_max_bytes:
                        error = APIError(
                            413, "body_too_large", "The request body exceeds its limit."
                        )
                        await error_response(request, error)(scope, receive, send)
                        return
                    body.extend(fragment)
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            error = APIError(408, "body_timeout", "The request body did not finish in time.")
            await error_response(request, error)(scope, receive, send)
            return

        # FastAPI consumes this buffered request once. Forward later disconnect notifications.
        buffered: bytes | None = bytes(body)

        async def receive_buffered():
            nonlocal buffered
            if buffered is None:
                return await receive()
            data, buffered = buffered, None
            return {"type": "http.request", "body": data, "more_body": False}

        await self.app(scope, receive_buffered, send)
