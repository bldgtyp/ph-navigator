"""MCP client plumbing for the V0 loader: credentials, environment guard, tool calls.

The loader talks to PH-Navigator only through MCP agent tools over the
streamable-HTTP transport with a bearer token. The token is read from an
explicit credential file and is never printed, logged or written elsewhere.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

import anyio
import httpx
from anyio.abc import TaskGroup
from pydantic import BaseModel, ConfigDict, field_validator

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
TOKEN_SHAPE = re.compile(r"[A-Za-z0-9._~+/=-]+")
TOOL_TIMEOUT = timedelta(minutes=10)  # per tool reply; a dropped stream must not hang the load


class LoadError(Exception):
    """The load stopped; the message says where and why."""


class Credentials(BaseModel):
    """The agent credential file shape documented in ``context/mcp.md``."""

    model_config = ConfigDict(extra="ignore")

    phn_api: str
    token: str

    @field_validator("token")
    @classmethod
    def _token_shape(cls, value: str) -> str:
        # A stray newline or space would reach the HTTP header encoder, whose error text echoes the header.
        if not TOKEN_SHAPE.fullmatch(value):
            raise ValueError("token holds characters a bearer token cannot (value not shown)")
        return value

    @field_validator("phn_api")
    @classmethod
    def _api_origin(cls, value: str) -> str:
        url = urlparse(value)
        if url.scheme not in ("http", "https") or not url.hostname:
            raise ValueError("phn_api must be an http(s) origin")
        if url.username or url.password or url.query or url.fragment or url.path not in ("", "/"):
            raise ValueError("phn_api must be a bare origin (no credentials, path, query or fragment; value not shown)")
        if url.scheme == "http" and url.hostname not in LOOPBACK_HOSTS:
            raise ValueError("phn_api must use https unless it is a loopback address")
        return value

    def __repr__(self) -> str:  # never let a traceback or log line carry the token
        return f"Credentials(phn_api={self.phn_api!r}, token=<redacted>)"

    __str__ = __repr__


def read_credentials(path: Path) -> Credentials:
    if not path.is_file():
        raise LoadError(f"credential file not found: {path}")
    try:
        return Credentials.model_validate_json(path.read_text())
    except ValueError as exc:
        reasons = "; ".join(str(e.get("msg")) for e in getattr(exc, "errors", lambda: [])())
        raise LoadError(f"credential file {path} is not the documented shape (phn_api, token): {reasons}") from None


def is_local_api(url: str) -> bool:
    """Only a loopback API counts as local. Everything else is treated as production."""
    return (urlparse(url).hostname or "") in LOOPBACK_HOSTS


def mcp_url(api: str) -> str:
    return api.rstrip("/") + "/mcp/"


_SECRETS = re.compile(r"(?i)(bearer\s+)[^\s\"']+|(https?://[^\s\"'?]+)\?[^\s\"']*")


def redact(text: str) -> str:
    """Drop bearer values and URL query strings (signed-URL signatures) from server text before it is shown."""
    return _SECRETS.sub(lambda m: f"{m.group(1)}<redacted>" if m.group(1) else f"{m.group(2)}?<redacted>", text)


class ToolError(Exception):
    def __init__(self, tool: str, text: str) -> None:
        self.tool = tool
        text = redact(text)
        self.text = text
        match = re.search(r"\{.*\}", text, re.S)
        try:
            parsed = json.loads(match.group(0)) if match else {}
        except json.JSONDecodeError:
            parsed = {}
        self.code: str = parsed.get("code", "") if isinstance(parsed, dict) else ""
        super().__init__(f"{tool}: {text[:1500]}")


class ToolSession(Protocol):
    """The one method of ``mcp.ClientSession`` the loader uses; tests pass a fake."""

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any: ...


@dataclass
class CallRecord:
    tool: str
    secs: float
    request_bytes: int
    response_bytes: int
    ok: bool


@dataclass
class Phn:
    """Tool calls with JSON in and out, error parsing, timing, and draft/version etag tracking."""

    session: ToolSession
    project_id: str = ""
    version_id: str = ""
    version_etag: str | None = None
    draft_etag: str | None = None
    calls: list[CallRecord] = field(default_factory=list)

    async def call(self, tool: str, args: dict[str, Any]) -> Any:
        started = time.perf_counter()
        result = await self.session.call_tool(tool, args)
        text = "".join(getattr(c, "text", "") for c in result.content)
        is_error = bool(getattr(result, "isError", False))
        self.calls.append(
            CallRecord(tool, time.perf_counter() - started, len(json.dumps(args)), len(text), not is_error)
        )
        if is_error:
            raise ToolError(tool, text)
        data = json.loads(text) if text else None
        if isinstance(data, dict):
            self._track(data)
            nested = data.get("response")
            if isinstance(nested, dict):
                self._track(nested)
        return data

    def _track(self, data: dict[str, Any]) -> None:
        if data.get("draft_etag"):
            self.draft_etag = data["draft_etag"]
        for key in ("version_etag", "version_body_etag"):
            if data.get(key):
                self.version_etag = data[key]

    @property
    def ids(self) -> dict[str, str]:
        return {"project_id": self.project_id, "version_id": self.version_id}

    async def document(self) -> dict[str, Any]:
        """The token owner's current view (the draft when one exists), with fresh etags."""
        doc = await self.call("get_document", self.ids)
        self.version_etag = doc.get("version_body_etag") or self.version_etag
        self.draft_etag = doc.get("draft_etag")
        return doc

    def command_etags(self) -> dict[str, Any]:
        return {"if_match": self.draft_etag, "if_match_version": self.version_etag}

    def table_etags(self) -> dict[str, Any]:
        return {"draft_etag": self.draft_etag} if self.draft_etag else {"base_version_etag": self.version_etag}

    async def replace_table(self, name: str, rows: Any) -> Any:
        return await self.call("replace_table", {**self.ids, "table_name": name, "rows": rows, **self.table_etags()})

    async def envelope(self, commands: list[dict[str, Any]]) -> Any:
        return await self.call(
            "apply_envelope_command", {**self.ids, "commands": commands, "response": "summary", **self.command_etags()}
        )

    async def aperture(self, command: dict[str, Any]) -> Any:
        return await self.call("apply_aperture_command", {**self.ids, "command": command, **self.command_etags()})


def body_of(doc: dict[str, Any]) -> dict[str, Any]:
    """The document body inside a ``get_document`` envelope."""
    for key in ("body", "document"):
        if isinstance(doc.get(key), dict) and "tables" in doc[key]:
            return doc[key]
    if "tables" in doc:
        return doc
    raise LoadError(f"no document body in get_document keys {sorted(doc)}")


@asynccontextmanager
async def open_session(credentials: Credentials) -> AsyncIterator[ToolSession]:
    """An initialized MCP client session on the credential's API."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    headers = {"Authorization": f"Bearer {credentials.token}"}
    # trust_env=False: no environment proxy may carry the bearer token or reroute a "local" run.
    async with httpx.AsyncClient(headers=headers, timeout=600, trust_env=False) as http:
        async with streamable_http_client(mcp_url(credentials.phn_api), http_client=http) as streams:
            async with ClientSession(streams[0], streams[1], read_timeout_seconds=TOOL_TIMEOUT) as session:
                await session.initialize()
                yield session


# Tools that only read: a call broken in flight is sent again on a fresh session.
# Writes are not (a write may have landed); ``load_status_items`` checks its own.
READ_TOOLS = frozenset(
    {
        "calculate_aperture_u_values",
        "get_document",
        "get_envelope_assembly_thermal",
        "get_project",
        "list_assets",
        "list_catalog_frame_types",
        "list_catalog_glazing_types",
        "list_hbjson_files",
        "list_hbjson_spaces",  # reads the model (runs extraction once; a second read returns the same spaces)
        "list_project_climate_sources",
        "list_projects",
        "list_status_items",
        "search_catalog_materials",
    }
)


def leaf_exceptions(exc: BaseException) -> list[BaseException]:
    """The exceptions inside (nested) exception groups; the exception itself when it is not a group."""
    if isinstance(exc, BaseExceptionGroup):
        return [leaf for sub in exc.exceptions for leaf in leaf_exceptions(sub)]
    return [exc]


def class_names(exc: BaseException) -> str:
    """Leaf class names only: transport and SDK text can carry the bearer token or signed URLs."""
    return ", ".join(sorted({type(leaf).__name__ for leaf in leaf_exceptions(exc)}))


class TransportError(LoadError):
    """The MCP session broke under a tool call. ``sent`` is False when the request never left the client."""

    def __init__(self, tool: str, failure: BaseException | None, sent: bool) -> None:
        self.tool = tool
        self.sent = sent
        cause = class_names(failure) if failure is not None else "connection closed"
        when = "with the call in flight; it may have reached the server" if sent else "before the call was sent"
        super().__init__(f"{tool}: the MCP session broke {when} ({cause})")


SessionOpener = Callable[[], AbstractAsyncContextManager[ToolSession]]


@dataclass
class _Connection:
    """One opened session's state. Each connection has its own, so a closing one cannot touch the next."""

    session: ToolSession | None = None
    failure: BaseException | None = None
    dead: anyio.Event = field(default_factory=anyio.Event)
    stop: anyio.Event = field(default_factory=anyio.Event)


class ReconnectingSession:
    """One MCP session held open by its own task, reopened once when it breaks under a call.

    The SDK runs the HTTP transport in a task group: a failed request cancels whatever
    task holds the session open and surfaces only as an exception group at its exit.
    Holding the session in a child task keeps that cancellation away from the load; the
    pending call is raced against the session's death and fails as ``TransportError``.
    A call is retried once on a fresh session when it was never sent or only reads.
    """

    def __init__(self, opener: SessionOpener, tg: TaskGroup) -> None:
        self._opener = opener
        self._tg = tg
        self._conn = _Connection()
        self.reconnects = 0

    async def connect(self) -> None:
        conn = self._conn = _Connection()
        ready = anyio.Event()

        async def hold() -> None:
            try:
                async with self._opener() as session:
                    conn.session = session
                    ready.set()
                    await conn.stop.wait()
            except anyio.get_cancelled_exc_class():
                raise
            except BaseException as exc:  # the transport's group: kept for its class names, never re-raised here
                conn.failure = exc
            finally:
                conn.dead.set()
                ready.set()

        self._tg.start_soon(hold)
        await ready.wait()
        if conn.session is None:
            raise TransportError("initialize", conn.failure, sent=False)

    def close(self) -> None:
        self._conn.stop.set()

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        try:
            return await self._attempt(name, arguments)
        except TransportError as exc:
            self.close()  # retire the broken connection: the next call, recovery reads included, opens a fresh one
            if exc.sent and name not in READ_TOOLS:
                raise
            self.reconnects += 1
            await self.connect()
            return await self._attempt(name, arguments)

    async def _attempt(self, name: str, arguments: dict[str, Any] | None) -> Any:
        conn = self._conn
        session = conn.session
        if session is None or conn.dead.is_set() or conn.stop.is_set():
            raise TransportError(name, conn.failure, sent=False)
        outcome: dict[str, Any] = {}
        async with anyio.create_task_group() as race:

            async def call() -> None:
                try:
                    outcome["result"] = await session.call_tool(name, arguments)
                except Exception as exc:  # handed to the caller below, after the race ends
                    outcome["error"] = exc
                race.cancel_scope.cancel()

            async def watch() -> None:
                await conn.dead.wait()
                race.cancel_scope.cancel()

            race.start_soon(call)
            race.start_soon(watch)
        if "result" in outcome:
            return outcome["result"]
        error = outcome.get("error")
        if error is not None and not _is_transport(error):
            raise error
        raise TransportError(name, conn.failure or error, sent=True)


def _is_transport(exc: BaseException) -> bool:
    from mcp.shared.exceptions import McpError
    from mcp.types import CONNECTION_CLOSED

    if isinstance(exc, McpError):
        return exc.error.code == CONNECTION_CLOSED
    return isinstance(
        exc, (httpx.TransportError, anyio.ClosedResourceError, anyio.BrokenResourceError, anyio.EndOfStream)
    )


@asynccontextmanager
async def reconnecting_session(opener: SessionOpener) -> AsyncIterator[ReconnectingSession]:
    async with anyio.create_task_group() as tg:
        session = ReconnectingSession(opener, tg)
        await session.connect()
        try:
            yield session
        finally:
            session.close()


__all__ = [
    "CallRecord",
    "Credentials",
    "LoadError",
    "Phn",
    "READ_TOOLS",
    "ReconnectingSession",
    "ToolError",
    "ToolSession",
    "TransportError",
    "body_of",
    "class_names",
    "is_local_api",
    "leaf_exceptions",
    "mcp_url",
    "open_session",
    "read_credentials",
    "reconnecting_session",
    "redact",
]
