"""The `/mcp` request body limit, over the real Streamable HTTP transport.

`test_mcp.py` covers the mount in `main.py`; these use a fresh server so the
limit can be small.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from starlette.types import Message, Receive, Scope, Send

from config import Settings
from features.mcp.body_limit import McpBodyLimit, limited_mcp_http_app
from features.mcp.server import build_mcp_server
from tests.test_mcp import ORIGIN, clean_mcp_tables, create_project, signed_in_client

__all__ = ["clean_mcp_tables"]

LIMIT = 4096
CHUNK = 512


def _padded_tools_list(size: int) -> bytes:
    """A valid call padded to `size`: cut short instead of refused, it would still run."""
    call = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
    return call + b" " * (size - len(call))


def _token() -> str:
    client = signed_in_client()
    project = create_project(client)
    issued = client.post(
        f"/api/v1/projects/{project['id']}/mcp-tokens",
        headers={"Origin": ORIGIN},
        json={"label": "Body limit", "scopes": ["project:read"]},
    )
    assert issued.status_code == 201, issued.text
    return issued.json()["token"]


@asynccontextmanager
async def _mcp_client(token: str) -> AsyncIterator[httpx.AsyncClient]:
    server = build_mcp_server()
    app = limited_mcp_http_app(server, max_bytes=LIMIT)
    async with (
        server.session_manager.run(),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
        ) as client,
    ):
        yield client


def _assert_too_large(response: httpx.Response) -> None:
    assert response.status_code == 413
    error = response.json()["error"]
    assert str(LIMIT) in error["message"]
    assert error["data"] == {
        "code": "mcp_request_too_large",
        "recoverability": "fatal",
        "details": {"limit_bytes": LIMIT},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{}, {"Content-Length": "10"}], ids=["no-length", "understated-length"])
async def test_body_at_the_limit_runs_and_one_byte_over_is_refused(
    clean_mcp_tables: None, headers: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    async def chunks(size: int) -> AsyncIterator[bytes]:
        body = _padded_tools_list(size)
        yield body[:LIMIT]
        yield body[LIMIT:]

    async with _mcp_client(_token()) as client:
        at_limit = await client.post("/", content=chunks(LIMIT), headers=headers)
        over = await client.post("/", content=chunks(LIMIT + 1), headers=headers)

    assert at_limit.status_code == 200
    assert at_limit.json()["result"]["tools"]
    _assert_too_large(over)
    # A refusal is the client's mistake, not a server failure.
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


@pytest.mark.asyncio
async def test_oversized_body_is_refused_while_reading(clean_mcp_tables: None) -> None:
    sent = 0

    async def chunks() -> AsyncIterator[bytes]:
        nonlocal sent
        for _ in range(4 * LIMIT // CHUNK):
            sent += CHUNK
            yield b" " * CHUNK

    async with _mcp_client(_token()) as client:
        response = await client.post("/", content=chunks())

    _assert_too_large(response)
    assert sent == LIMIT + CHUNK


@pytest.mark.asyncio
@pytest.mark.parametrize(("scopes", "status_code"), [(None, 401), (["catalog:read"], 403)])
async def test_call_the_token_does_not_allow_is_refused_before_its_body_is_read(
    clean_mcp_tables: None, scopes: list[str] | None, status_code: int
) -> None:
    token = "not-a-token"
    if scopes is not None:
        issued = signed_in_client().post(
            "/api/v1/agent-tokens", headers={"Origin": ORIGIN}, json={"label": "Catalog", "scopes": scopes}
        )
        assert issued.status_code == 201, issued.text
        token = issued.json()["token"]

    async def unread() -> AsyncIterator[bytes]:
        raise AssertionError("body was read before the token was checked")
        yield b""

    async with _mcp_client(token) as client:
        response = await client.post("/", content=unread())

    assert response.status_code == status_code
    assert "WWW-Authenticate" in response.headers


@pytest.mark.asyncio
async def test_other_methods_are_left_to_the_sdk() -> None:
    """GET opens an event stream that listens for a disconnect; holding its body back would break it."""
    seen: list[object] = []

    async def inner(_scope: Scope, receive: Receive, _send: Send) -> None:
        seen.append(receive)

    async def receive() -> Message:
        raise AssertionError("the limiter read a GET body")

    async def send(_message: Message) -> None: ...

    await McpBodyLimit(inner, max_bytes=LIMIT)({"type": "http", "method": "GET"}, receive, send)

    assert seen == [receive]


def test_limit_stays_above_the_largest_document_a_table_can_come_from() -> None:
    raised = Settings(project_document_max_body_bytes=20_000_000)

    assert raised.max_request_body_bytes == 40_000_000
