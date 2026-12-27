"""The request body limit on every API route, over the real app.

FastAPI reads and parses a body before it runs a route's dependencies, so these
requests carry no session. `/mcp` has its own limit: `test_mcp_body_limit.py`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest

from config import settings
from main import app

LIMIT = settings.max_request_body_bytes
CHUNK = 1024 * 1024
JSON_ROUTE = "/api/v1/auth/login"
UPLOAD_ROUTE = f"/api/v1/projects/{uuid4()}/versions/{uuid4()}/envelope/import/hbjson/preview"
UPLOAD_HEAD = b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.hbjson"\r\n\r\n'


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8000",
        headers={"Origin": "http://localhost:5173", "Content-Type": "application/json"},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "content_type", "head"),
    [(JSON_ROUTE, "application/json", b""), (UPLOAD_ROUTE, "multipart/form-data; boundary=b", UPLOAD_HEAD)],
    ids=["json", "upload"],
)
async def test_oversized_body_is_refused_while_reading(route: str, content_type: str, head: bytes) -> None:
    sent = 0

    async def chunks() -> AsyncIterator[bytes]:
        nonlocal sent
        yield head
        for _ in range(4 * LIMIT // CHUNK):
            sent += CHUNK
            yield b" " * CHUNK

    async with _client() as client:
        response = await client.post(route, content=chunks(), headers={"Content-Type": content_type})

    assert response.status_code == 413
    error = response.json()
    assert error["error_code"] == "request_body_too_large"
    assert error["details"] == {"limit_bytes": LIMIT}
    assert error["request_id"] == response.headers["X-Request-ID"]
    assert sent <= LIMIT + CHUNK


@pytest.mark.asyncio
@pytest.mark.parametrize(("size", "status_code"), [(LIMIT, 422), (LIMIT + 1, 413)], ids=["at-limit", "one-over"])
async def test_limit_is_exact_without_a_content_length(size: int, status_code: int) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        yield b" " * LIMIT
        yield b" " * (size - LIMIT)

    async with _client() as client:
        response = await client.post(JSON_ROUTE, content=chunks())

    assert response.status_code == status_code
