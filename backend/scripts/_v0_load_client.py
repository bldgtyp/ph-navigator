"""MCP client plumbing for the V0 loader: credentials, environment guard, tool calls.

The loader talks to PH-Navigator only through MCP agent tools over the
streamable-HTTP transport with a bearer token. The token is read from an
explicit credential file and is never printed, logged or written elsewhere.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ConfigDict

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class LoadError(Exception):
    """The load stopped; the message says where and why."""


class Credentials(BaseModel):
    """The agent credential file shape documented in ``context/mcp.md``."""

    model_config = ConfigDict(extra="ignore")

    phn_api: str
    token: str

    def __repr__(self) -> str:  # never let a traceback or log line carry the token
        return f"Credentials(phn_api={self.phn_api!r}, token=<redacted>)"

    __str__ = __repr__


def read_credentials(path: Path) -> Credentials:
    if not path.is_file():
        raise LoadError(f"credential file not found: {path}")
    try:
        return Credentials.model_validate_json(path.read_text())
    except ValueError as exc:
        raise LoadError(f"credential file {path} is not the documented shape (phn_api, token)") from exc


def is_local_api(url: str) -> bool:
    """Only a loopback API counts as local. Everything else is treated as production."""
    return (urlparse(url).hostname or "") in LOOPBACK_HOSTS


def mcp_url(api: str) -> str:
    return api.rstrip("/") + "/mcp/"


class ToolError(Exception):
    def __init__(self, tool: str, text: str) -> None:
        self.tool = tool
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
    async with httpx.AsyncClient(headers=headers, timeout=600) as http:
        async with streamable_http_client(mcp_url(credentials.phn_api), http_client=http) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                await session.initialize()
                yield session


__all__ = [
    "CallRecord",
    "Credentials",
    "LoadError",
    "Phn",
    "ToolError",
    "ToolSession",
    "body_of",
    "is_local_api",
    "mcp_url",
    "open_session",
    "read_credentials",
]
