"""The `/mcp` request body limit, over the real Streamable HTTP transport.

`test_mcp.py` covers the mount in `main.py`; these use a fresh server so the
limit can be small.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest

from config import Settings
from features.mcp.body_limit import McpBodyLimit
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
    app = McpBodyLimit(server.streamable_http_app(), max_bytes=LIMIT)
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
async def test_body_at_the_limit_runs_and_one_byte_over_is_refused(clean_mcp_tables: None) -> None:
    async with _mcp_client(_token()) as client:
        at_limit = await client.post("/", content=_padded_tools_list(LIMIT))
        over = await client.post("/", content=_padded_tools_list(LIMIT + 1))

    assert at_limit.status_code == 200
    assert at_limit.json()["result"]["tools"]
    _assert_too_large(over)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "bytes_read"),
    [({}, LIMIT + CHUNK), ({"Content-Length": "10"}, LIMIT + CHUNK), ({"Content-Length": str(LIMIT * 4)}, 0)],
    ids=["no-length", "understated-length", "declared-too-large"],
)
async def test_streamed_body_is_refused_while_reading(
    clean_mcp_tables: None, headers: dict[str, str], bytes_read: int
) -> None:
    body = _padded_tools_list(LIMIT * 4)
    sent = 0

    async def chunks() -> AsyncIterator[bytes]:
        nonlocal sent
        for start in range(0, len(body), CHUNK):
            sent += CHUNK
            yield body[start : start + CHUNK]

    async with _mcp_client(_token()) as client:
        request = client.build_request("POST", "/", content=chunks(), headers=headers)
        assert request.headers.get("Content-Length") == headers.get("Content-Length")
        response = await client.send(request)

    _assert_too_large(response)
    assert sent == bytes_read


@pytest.mark.asyncio
async def test_unauthenticated_request_is_refused_before_its_body_is_read(clean_mcp_tables: None) -> None:
    async def unread() -> AsyncIterator[bytes]:
        raise AssertionError("body was read before authentication")
        yield b""

    async with _mcp_client("not-a-token") as client:
        response = await client.post("/", content=unread())

    assert response.status_code == 401


def test_limit_stays_above_the_largest_document_a_table_can_come_from() -> None:
    raised = Settings(project_document_max_body_bytes=20_000_000)

    assert raised.mcp_max_request_bytes == 40_000_000
