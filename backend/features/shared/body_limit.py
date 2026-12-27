"""Request body limit for every API route."""

from __future__ import annotations

from starlette import status
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from features.shared.errors import api_error


class RequestBodyLimit:
    """Refuse a request body with a 413 once more than `max_bytes` of it has arrived.

    FastAPI reads and parses a whole body before it runs a route's dependencies,
    including the one that checks the session, so no route can do this itself.
    Bytes are counted rather than trusting `Content-Length`, which can be absent
    or wrong. FastAPI re-raises an `HTTPException` met while reading a body, so
    the refusal is an ordinary error response.

    `exempt_path` is the MCP mount, which applies its own limit and answers in
    JSON-RPC (`features/mcp/body_limit.py`).
    """

    def __init__(self, app: ASGIApp, *, max_bytes: int, exempt_path: str) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.exempt_path = exempt_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or f"{scope['path']}/".startswith(f"{self.exempt_path}/"):
            await self.app(scope, receive, send)
            return

        received_bytes = 0

        async def limited_receive() -> Message:
            nonlocal received_bytes
            message = await receive()
            received_bytes += len(message.get("body", b""))
            if received_bytes > self.max_bytes:
                raise api_error(
                    status.HTTP_413_CONTENT_TOO_LARGE,
                    "request_body_too_large",
                    f"Request body exceeds the {self.max_bytes} byte limit.",
                    {"limit_bytes": self.max_bytes},
                )
            return message

        await self.app(scope, limited_receive, send)
