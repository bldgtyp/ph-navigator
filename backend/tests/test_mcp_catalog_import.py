"""Contract tests for the MCP catalog import tools and their `catalog:write` scope (#136).

`preview_catalog_import` and `commit_catalog_import` wrap the import services the
browser uses, whose row rules are covered in `test_catalogs_*_import.py`. These
tests cover what the tools add: the scope and capability gates, the per-catalog
dispatch, and the error envelopes.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from mcp.server.fastmcp.exceptions import ToolError
from psycopg import sql
from psycopg.errors import CheckViolation

from database import connection, transaction
from features.access import user_capabilities
from features.access.capabilities import CATALOG_EDIT
from features.catalogs.frame_types.import_export import tokens as frame_tokens
from features.catalogs.frame_types.options_service import seed_frame_type_options
from features.catalogs.glazing_types.import_export import tokens as glazing_tokens
from features.catalogs.glazing_types.options_service import seed_glazing_type_options
from features.catalogs.materials.import_export import tokens as material_tokens
from features.mcp.models import ALL_MCP_SCOPES
from features.mcp.server import build_mcp_server
from tests.test_mcp import ORIGIN, clean_mcp_tables, create_project, signed_in_client
from tests.test_mcp_load_path import _device_grant as device_grant

__all__ = ["clean_mcp_tables"]

WRITE_SCOPES = ["project:read", "catalog:write"]
FRAME = {"manufacturer": "Synthetic Frames Co", "brand": "S1", "location": "Head", "u_value_w_m2k": 1.1}
GLAZING = {"manufacturer": "Synthetic Glass Co", "brand": "G1", "u_value_w_m2k": 0.6, "g_value": 0.5}
MATERIAL = {"name": "Synthetic Board", "category": "insulation", "conductivity_w_mk": 0.04}
TABLES = {
    "frame_types": "catalog_frame_types",
    "glazing_types": "catalog_glazing_types",
    "materials": "catalog_materials",
}


@pytest.fixture(autouse=True)
def clean_catalogs(clean_mcp_tables: None) -> Iterator[None]:
    """Empty catalogs, canonical option lists and no cached previews, before and after."""

    def _reset() -> None:
        for store in (frame_tokens, glazing_tokens, material_tokens):
            store.reset_for_tests()
        with transaction() as conn:
            conn.execute("TRUNCATE catalog_materials, catalog_frame_types, catalog_glazing_types CASCADE")
            seed_frame_type_options(conn)
            seed_glazing_type_options(conn)

    _reset()
    yield
    _reset()


def _use_token(client: TestClient, monkeypatch: pytest.MonkeyPatch, scopes: list[str], url: str | None = None) -> None:
    issued = client.post(
        url or "/api/v1/agent-tokens", headers={"Origin": ORIGIN}, json={"label": "Importer", "scopes": scopes}
    )
    assert issued.status_code == 201, issued.text
    monkeypatch.setenv("PHN_MCP_TOKEN", issued.json()["token"])


async def _call(tool: str, **arguments: object) -> dict[str, Any]:
    _, payload = await build_mcp_server(allow_env_token=True).call_tool(tool, arguments)
    return cast(dict[str, Any], payload)


async def _call_error(tool: str, **arguments: object) -> dict[str, Any]:
    with pytest.raises(ToolError) as excinfo:
        await _call(tool, **arguments)
    return json.loads(str(excinfo.value).removeprefix(f"Error executing tool {tool}: "))


def _rows(catalog: str) -> list[dict[str, Any]]:
    with connection() as conn:
        query = sql.SQL("SELECT * FROM {}").format(sql.Identifier(TABLES[catalog]))
        return list(conn.execute(query).fetchall())


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("catalog", "row", "name", "options_route"),
    [
        ("frame_types", FRAME, "Synthetic Frames Co | S1 | Head", "frame-types"),
        ("glazing_types", GLAZING, "Synthetic Glass Co | G1", "glazing-types"),
        ("materials", MATERIAL, "Synthetic Board", None),
    ],
)
async def test_import_adds_rows_and_options_as_the_issuer(
    catalog: str, row: dict[str, object], name: str, options_route: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = signed_in_client()
    issuer_id = client.get("/api/v1/auth/session").json()["user"]["id"]
    _use_token(client, monkeypatch, WRITE_SCOPES)

    preview = await _call("preview_catalog_import", catalog=catalog, rows=[row])

    assert preview["catalog"] == catalog
    assert (preview["counts"]["new"], preview["counts"]["errored"]) == (1, 0)
    assert _rows(catalog) == []
    if options_route is not None:
        assert "new_option:manufacturer" in [warning["reason"] for warning in preview["warnings"]]

    committed = await _call("commit_catalog_import", catalog=catalog, preview_token=preview["preview_token"])

    (stored,) = _rows(catalog)
    assert committed == {
        "catalog": catalog,
        "inserted": 1,
        "inserted_ids": [stored["id"]],
        "skipped_conflict_ids": [],
    }
    assert stored["name"] == name
    assert str(stored["created_by"]) == issuer_id
    if options_route is not None:
        options = client.get(f"/api/v1/catalogs/{options_route}/options").json()
        assert str(row["manufacturer"]) in json.dumps(options)
    with connection() as conn:
        audit = conn.execute(
            "SELECT user_id, details FROM user_action_log WHERE action = 'catalog_record_create'"
        ).fetchall()
    assert [(str(entry["user_id"]), entry["details"]["record_id"]) for entry in audit] == [(issuer_id, stored["id"])]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("principal", "code", "recoverability"),
    [
        ("default_grant", "mcp_scope_insufficient", "forbidden"),
        ("project_token", "mcp_project_scope_mismatch", "forbidden"),
        ("no_capability", "forbidden", "forbidden"),
        ("inactive_issuer", "mcp_issuing_user_not_found", "reauthenticate"),
        ("revoked_token", "not_authenticated", "reauthenticate"),
    ],
)
async def test_both_tools_refuse_a_caller_without_catalog_write(
    principal: str, code: str, recoverability: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = signed_in_client()
    _use_token(client, monkeypatch, WRITE_SCOPES)
    preview = await _call("preview_catalog_import", catalog="materials", rows=[MATERIAL])
    with monkeypatch.context() as refused_as:
        if principal == "default_grant":
            _use_token(client, refused_as, list(ALL_MCP_SCOPES))
        elif principal == "project_token":
            project_id = create_project(client)["id"]
            _use_token(client, refused_as, ["project:read"], f"/api/v1/projects/{project_id}/mcp-tokens")
        elif principal == "inactive_issuer":
            with transaction() as conn:
                conn.execute("UPDATE users SET deleted_at = now()")
        elif principal == "revoked_token":
            with transaction() as conn:
                conn.execute("UPDATE mcp_tokens SET revoked_at = now()")
        else:
            # Every member holds the capability today, so withdraw it at the resolver.
            real = user_capabilities.capabilities_for
            refused_as.setattr(user_capabilities, "capabilities_for", lambda user: real(user) - {CATALOG_EDIT})
        refusals = [
            # A malformed argument must not be reported to a caller who may not write.
            await _call_error("preview_catalog_import", catalog="nope", rows=5),
            await _call_error("commit_catalog_import", catalog="nope", preview_token=5),
            await _call_error("commit_catalog_import", catalog="materials", preview_token=preview["preview_token"]),
        ]

    assert [(error["code"], error["recoverability"]) for error in refusals] == [(code, recoverability)] * 3
    assert _rows("materials") == []
    # The refused commit did not use up the preview.
    with transaction() as conn:
        conn.execute("UPDATE users SET deleted_at = NULL")
        conn.execute("UPDATE mcp_tokens SET revoked_at = NULL")
    allowed = await _call("commit_catalog_import", catalog="materials", preview_token=preview["preview_token"])
    assert allowed["inserted"] == 1


@pytest.mark.anyio
async def test_preview_token_is_single_use_and_bound_to_user_and_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    client = signed_in_client()
    _use_token(client, monkeypatch, WRITE_SCOPES)
    token = (await _call("preview_catalog_import", catalog="materials", rows=[MATERIAL]))["preview_token"]

    other_catalog = await _call_error("commit_catalog_import", catalog="frame_types", preview_token=token)
    _use_token(signed_in_client("john@example.com", "John Mitchell"), monkeypatch, WRITE_SCOPES)
    other_user = await _call_error("commit_catalog_import", catalog="materials", preview_token=token)
    _use_token(client, monkeypatch, WRITE_SCOPES)
    committed = await _call("commit_catalog_import", catalog="materials", preview_token=token)
    again = await _call_error("commit_catalog_import", catalog="materials", preview_token=token)

    assert (other_catalog["code"], other_catalog["recoverability"]) == ("catalog_import_token_missing", "refresh")
    assert (other_user["code"], other_user["recoverability"]) == ("catalog_import_token_forbidden", "forbidden")
    assert committed["inserted"] == 1
    assert (again["code"], again["recoverability"]) == ("catalog_import_token_missing", "refresh")
    assert len(_rows("materials")) == 1


@pytest.mark.anyio
async def test_a_bad_row_is_reported_by_index_and_left_out(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_token(signed_in_client(), monkeypatch, WRITE_SCOPES)

    preview = await _call("preview_catalog_import", catalog="materials", rows=[MATERIAL, "not a row", {"name": "X"}])
    committed = await _call("commit_catalog_import", catalog="materials", preview_token=preview["preview_token"])

    assert {error["reason"]: error["row_indices"] for error in preview["errors"]} == {
        "bad_row_shape": [1],
        "missing_category": [2],
    }
    assert committed["inserted"] == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "arguments", "path"),
    [
        ("preview_catalog_import", {"catalog": "doors", "rows": [MATERIAL]}, "catalog"),
        ("preview_catalog_import", {"catalog": "materials", "rows": MATERIAL}, "rows"),
        ("preview_catalog_import", {"catalog": "materials", "rows": []}, "rows"),
        ("preview_catalog_import", {"catalog": "materials", "rows": [MATERIAL] * 501}, "rows"),
        ("commit_catalog_import", {"catalog": "doors", "preview_token": "x"}, "catalog"),
        ("commit_catalog_import", {"catalog": "materials", "preview_token": 5}, "preview_token"),
    ],
)
async def test_malformed_arguments_return_the_validation_envelope(
    tool: str, arguments: dict[str, object], path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_token(signed_in_client(), monkeypatch, WRITE_SCOPES)

    error = await _call_error(tool, **arguments)

    assert (error["code"], error["recoverability"]) == ("validation_error", "fatal")
    assert error["details"]["errors"][0].startswith(path)


def test_catalog_write_scope_is_opt_in_and_user_token_only() -> None:
    client = signed_in_client()
    project_id = create_project(client)["id"]
    assert "catalog:write" not in ALL_MCP_SCOPES

    refused = client.post(
        f"/api/v1/projects/{project_id}/mcp-tokens",
        headers={"Origin": ORIGIN},
        json={"label": "One project", "scopes": WRITE_SCOPES},
    )
    assert refused.status_code == 422
    assert refused.json()["error_code"] == "mcp_scope_user_token_only"

    # The database refuses it too, whatever path writes the row.
    with pytest.raises(CheckViolation), transaction() as conn:
        conn.execute(
            """
            INSERT INTO mcp_tokens (project_id, issued_by_user_id, label, token_hash, token_prefix, scopes)
            SELECT %(project_id)s, owner_id, 'raw', 'hash', 'prefix', ARRAY['project:read', 'catalog:write']
            FROM projects WHERE id = %(project_id)s
            """,
            {"project_id": project_id},
        )


def test_device_authorization_grants_catalog_write_when_asked() -> None:
    """The approval path has its own scope CHECK, separate from the token table's."""
    granted = device_grant(signed_in_client(), {"label": "Importer", "scopes": WRITE_SCOPES})

    assert granted["scopes"] == WRITE_SCOPES
    assert granted["project_id"] is None
