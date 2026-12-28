"""Paging and inactive-row reads on the shared-catalog MCP tools (#127)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any, cast

import pytest
from mcp.server.fastmcp.exceptions import ToolError
from psycopg import sql

from database import transaction
from features.mcp.server import build_mcp_server
from tests.test_mcp import clean_mcp_tables, issue_mcp_token
from tests.test_project_document import create_project, signed_in_client

__all__ = ["clean_mcp_tables"]

QUERY = "McpPageTok"
LIVE_IDS = ["recMcpPageLive001", "recMcpPageLive002", "recMcpPageLive003"]
INACTIVE_ID = "recMcpPageDead001"

CATALOG_TOOLS = pytest.mark.parametrize(
    ("tool", "table"),
    [
        ("search_catalog_materials", "catalog_materials"),
        ("list_catalog_frame_types", "catalog_frame_types"),
        ("list_catalog_glazing_types", "catalog_glazing_types"),
    ],
)


@pytest.fixture
def catalog_rows(clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch, table: str) -> Iterator[None]:
    """Three active rows and one inactive row, all sharing a name so only ``id`` orders them."""
    client = signed_in_client()
    project = create_project(client)
    monkeypatch.setenv("PHN_MCP_TOKEN", issue_mcp_token(client, cast(str, project["id"]), scopes=["project:read"]))

    ids = [*LIVE_IDS, INACTIVE_ID]
    target = sql.Identifier(table)
    # Materials alone require a category.
    extra_column, extra_value = (
        (sql.SQL(", category"), sql.SQL(", 'insulation'")) if table == "catalog_materials" else (sql.SQL(""),) * 2
    )

    def _cleanup() -> None:
        with transaction() as conn:
            conn.execute(sql.SQL("DELETE FROM {} WHERE id = ANY(%(ids)s)").format(target), {"ids": ids})

    _cleanup()
    try:
        with transaction() as conn:
            conn.execute(
                sql.SQL(
                    "INSERT INTO {} (id, name, deleted_at{}) "
                    "SELECT id, %(name)s, CASE WHEN id = %(inactive)s THEN NOW() END{} "
                    "FROM UNNEST(%(ids)s::text[]) AS id"
                ).format(target, extra_column, extra_value),
                {"name": f"{QUERY} Row", "inactive": INACTIVE_ID, "ids": ids},
            )
        yield
    finally:
        _cleanup()


async def _call(tool: str, **arguments: object) -> dict[str, Any]:
    _, payload = await build_mcp_server(allow_env_token=True).call_tool(tool, {"query": QUERY, **arguments})
    return cast(dict[str, Any], payload)


@CATALOG_TOOLS
@pytest.mark.anyio
async def test_following_next_offset_reads_every_row_once(catalog_rows: None, tool: str) -> None:
    pages = [await _call(tool, limit=2)]
    while pages[-1]["next_offset"] is not None and len(pages) < 5:
        pages.append(await _call(tool, limit=2, offset=pages[-1]["next_offset"]))

    assert [[row["id"] for row in page["items"]] for page in pages] == [LIVE_IDS[:2], LIVE_IDS[2:]]
    assert [(page["offset"], page["next_offset"], page["truncated"]) for page in pages] == [
        (0, 2, True),
        (2, None, False),
    ]
    assert {page["total_matched"] for page in pages} == {3}


@CATALOG_TOOLS
@pytest.mark.anyio
async def test_offset_at_or_past_the_end_returns_an_empty_last_page(catalog_rows: None, tool: str) -> None:
    for offset in (3, 1000):
        page = await _call(tool, offset=offset)
        assert page["items"] == []
        assert (page["total_matched"], page["truncated"], page["next_offset"]) == (3, False, None)


@CATALOG_TOOLS
@pytest.mark.anyio
async def test_include_inactive_adds_deactivated_rows(catalog_rows: None, tool: str) -> None:
    default = await _call(tool)
    assert {row["id"]: row["is_active"] for row in default["items"]} == dict.fromkeys(LIVE_IDS, True)

    everything = await _call(tool, include_inactive=True)
    assert {row["id"]: row["is_active"] for row in everything["items"]} == {
        **dict.fromkeys(LIVE_IDS, True),
        INACTIVE_ID: False,
    }
    assert everything["total_matched"] == 4


@CATALOG_TOOLS
@pytest.mark.anyio
async def test_invalid_paging_arguments_are_rejected(catalog_rows: None, tool: str) -> None:
    with pytest.raises(ToolError) as negative:
        await _call(tool, offset=-1)
    error = json.loads(str(negative.value).removeprefix(f"Error executing tool {tool}: "))
    assert (error["code"], error["recoverability"]) == ("validation_error", "fatal")
    assert error["details"]["field"] == "offset"

    for arguments in ({"offset": True}, {"offset": "1"}, {"include_inactive": "yes"}):
        with pytest.raises(ToolError):
            await _call(tool, **arguments)
