"""Request body limit for the MCP HTTP app.

The MCP SDK reads a whole request into memory and parses it before any tool can
check anything, and has no size setting of its own. The API is one process, so
one oversized call would be everyone's problem.
"""

from __future__ import annotations

from collections import deque

import structlog
from mcp.server.fastmcp import FastMCP
from mcp.types import INVALID_REQUEST, ErrorData, JSONRPCError
from starlette import status
from starlette.applications import Starlette
from starlette.authentication import UnauthenticatedUser
from starlette.middleware import Middleware
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = structlog.get_logger(__name__)


def limited_mcp_http_app(server: FastMCP, *, max_bytes: int) -> Starlette:
    """The server's HTTP app, answering 413 to any call larger than `max_bytes`."""
    app = server.streamable_http_app()
    # Last is innermost: after the SDK's authentication, so the limiter can see who is calling.
    app.user_middleware.append(Middleware(McpBodyLimit, max_bytes=max_bytes))
    return app


class McpBodyLimit:
    """Hold a call back until its whole body has arrived within the limit.

    Bytes are counted rather than trusting `Content-Length`, which can be absent
    or wrong. An unauthenticated call passes straight through: the SDK answers
    401 without reading its body. Only POST carries MCP messages.
    """

    def __init__(self, app: ASGIApp, *, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or isinstance(scope.get("user"), UnauthenticatedUser):
            await self.app(scope, receive, send)
            return

        held: deque[Message] = deque()
        received_bytes = 0
        more_body = True
        while more_body:
            message = await receive()
            received_bytes += len(message.get("body", b""))
            if received_bytes > self.max_bytes:
                log.warning("mcp.request_too_large", limit_bytes=self.max_bytes)
                await self._too_large_response()(scope, receive, send)
                return
            held.append(message)
            # Absent on a disconnect, which is passed on for the SDK to handle.
            more_body = message.get("more_body", False)

        async def replay() -> Message:
            return held.popleft() if held else await receive()

        await self.app(scope, replay, send)

    def _too_large_response(self) -> Response:
        error = JSONRPCError(
            jsonrpc="2.0",
            # The body was never parsed, so the call's own id is unknown. The SDK uses this id too.
            id="server-error",
            error=ErrorData(
                code=INVALID_REQUEST,
                message=f"Request body exceeds the {self.max_bytes} byte limit. Send less data per call.",
                data={
                    "code": "mcp_request_too_large",
                    "recoverability": "fatal",
                    "details": {"limit_bytes": self.max_bytes},
                },
            ),
        )
        return Response(
            error.model_dump_json(by_alias=True, exclude_none=True),
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            media_type="application/json",
        )
