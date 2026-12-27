"""Request body limit for the mounted MCP app.

The MCP SDK reads a whole request into memory and parses it before any tool can
check anything, and has no size setting of its own. The API is one process, so
one oversized call would be everyone's problem.
"""

from __future__ import annotations

import structlog
from mcp.types import INVALID_REQUEST, ErrorData, JSONRPCError
from starlette import status
from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = structlog.get_logger(__name__)


class McpBodyLimit:
    """Answer 413 once a request body passes `max_bytes`, without reading the rest.

    The check runs inside `receive`, so a body is only measured when the MCP app
    asks for it: a request without a valid token still gets its 401 unread.
    Bytes are always counted, because `Content-Length` can be absent or wrong.

    Past the limit the app is told the client disconnected. A shortened body
    would be worse: a complete call followed by padding would still run. The SDK
    turns that disconnect into a 500, which is dropped in favour of the 413.
    """

    def __init__(self, app: ASGIApp, *, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        declared = Headers(scope=scope).get("content-length", "")
        too_large = declared.isdecimal() and int(declared) > self.max_bytes
        refused = False
        response_started = False
        received_bytes = 0

        async def limited_receive() -> Message:
            nonlocal too_large, refused, received_bytes
            if not too_large:
                message = await receive()
                received_bytes += len(message.get("body", b""))
                too_large = received_bytes > self.max_bytes
                if not too_large:
                    return message
            refused = True
            return {"type": "http.disconnect"}

        async def guarded_send(message: Message) -> None:
            nonlocal response_started
            if not refused:
                response_started = True
                await send(message)

        await self.app(scope, limited_receive, guarded_send)

        if refused and not response_started:
            log.warning("mcp.request_too_large", limit_bytes=self.max_bytes)
            await self._too_large_response()(scope, receive, send)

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
