"""Contract tests for the MCP load-path tools.

`create_project`, `create_asset_upload_intents`, `complete_asset_uploads`,
`create_status_items`, `update_status_item`, and `attach_weather_source` wrap
the same services as their REST routes. These tests cover each tool's happy
path, its scope gate, and the behaviours the tools add on top of REST
(per-item asset results, an explicitly undated "done" status item), plus the
user-token-only `project:create` scope.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from mcp.server.fastmcp import Context
from mcp.server.fastmcp.exceptions import ToolError
from psycopg.errors import CheckViolation

from database import transaction
from features.assets.service import AssetService
from features.mcp.server import build_mcp_server
from features.mcp.tools import (
    tool_attach_weather_source,
    tool_complete_asset_uploads,
    tool_create_asset_upload_intents,
    tool_create_project,
    tool_create_status_items,
    tool_get_project,
    tool_update_status_item,
)
from features.project_status import repository as status_repository
from tests.test_assets_service import FakeR2Client, NoopThumbnailer
from tests.test_mcp import ORIGIN, clean_mcp_tables, create_project, mcp_error, signed_in_client
from tests.test_project_location import epw_bytes

__all__ = ["clean_mcp_tables"]

CTX = cast(Context, None)
PDF = b"%PDF-1.4\nload path"
FULL_USER_SCOPES = ["project:read", "project:write", "asset:read", "asset:write"]


def _use_user_token(client: TestClient, monkeypatch: pytest.MonkeyPatch, scopes: list[str]) -> dict[str, Any]:
    issued = client.post("/api/v1/agent-tokens", headers={"Origin": ORIGIN}, json={"label": "Loader", "scopes": scopes})
    assert issued.status_code == 201, issued.text
    monkeypatch.setenv("PHN_MCP_TOKEN", issued.json()["token"])
    return cast(dict[str, Any], issued.json()["token_record"])


def _use_project_token(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, project_id: object, scopes: list[str]
) -> None:
    issued = client.post(
        f"/api/v1/projects/{project_id}/mcp-tokens",
        headers={"Origin": ORIGIN},
        json={"label": "One project", "scopes": scopes},
    )
    assert issued.status_code == 201, issued.text
    monkeypatch.setenv("PHN_MCP_TOKEN", issued.json()["token"])


def _error(excinfo: pytest.ExceptionInfo[ToolError]) -> dict[str, object]:
    return mcp_error(excinfo.value)


@pytest.fixture()
def fake_r2(monkeypatch: pytest.MonkeyPatch) -> FakeR2Client:
    r2 = FakeR2Client()
    service = AssetService(r2, NoopThumbnailer())
    monkeypatch.setattr("features.mcp.tools.get_asset_service", lambda: service)
    return r2


def _intent(
    body: bytes, *, kind: str = "datasheet", filename: str = "sheet.pdf", content_type: str = "application/pdf"
):
    return {
        "asset_kind": kind,
        "original_filename": filename,
        "content_type": content_type,
        "size_bytes": len(body),
        "content_hash_sha256": hashlib.sha256(body).hexdigest(),
    }


def _upload(fake_r2: FakeR2Client, project_id: str, body: bytes, **intent: str) -> str:
    """Intent, PUT (into the fake store), complete; returns the uploaded asset id."""
    created = tool_create_asset_upload_intents(project_id, [_intent(body, **intent)], CTX, allow_env_token=True)
    asset = created.items[0].asset
    assert asset is not None
    fake_r2.put_object(asset.object_key, body, asset.content_type)
    completed = tool_complete_asset_uploads(project_id, [asset.id], CTX, allow_env_token=True)
    assert completed.items[0].ok, completed
    return asset.id


# ------------------------------ project:create ------------------------------


def test_create_project_owned_by_issuer_returns_get_project_envelope(
    clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = signed_in_client()
    _use_user_token(client, monkeypatch, ["project:read", "project:create"])

    created = tool_create_project(
        "Loaded House",
        "9001",
        CTX,
        allow_env_token=True,
        cert_programs=["phius"],
        client="A client",
        phius_number="P-1",
    )
    # cert_programs defaults to an empty list, as in REST.
    bare = tool_create_project("Bare House", "9004", CTX, allow_env_token=True)

    assert bare.project.cert_programs == []
    assert created.project.bt_number == "9001"
    assert created.project.phius_number == "P-1"
    assert created.active_version is not None
    assert created.project.active_version_id == created.active_version.id
    me = client.get("/api/v1/auth/session").json()["user"]
    assert str(created.project.owner_id) == me["id"]
    assert created == tool_get_project(str(created.project.id), CTX, allow_env_token=True)


def test_create_project_requires_project_create_scope(clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch) -> None:
    client = signed_in_client()
    # Neither the full default grant nor a token issued with no scope list gains it.
    for scopes in (FULL_USER_SCOPES + ["catalog:read"], None):
        body: dict[str, object] = {"label": "Loader"} if scopes is None else {"label": "Loader", "scopes": scopes}
        issued = client.post("/api/v1/agent-tokens", headers={"Origin": ORIGIN}, json=body)
        assert issued.status_code == 201, issued.text
        assert "project:create" not in issued.json()["token_record"]["scopes"]
        monkeypatch.setenv("PHN_MCP_TOKEN", issued.json()["token"])

        with pytest.raises(ToolError) as excinfo:
            tool_create_project("Nope", "9002", CTX, allow_env_token=True)

        assert _error(excinfo)["code"] == "mcp_scope_insufficient"
    assert client.get("/api/v1/projects/check-bt-number", params={"value": "9002"}).json()["available"] is True


def test_create_project_refuses_project_scoped_token(clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch) -> None:
    client = signed_in_client()
    project = create_project(client)
    _use_project_token(client, monkeypatch, project["id"], ["project:read", "project:write"])

    with pytest.raises(ToolError) as excinfo:
        tool_create_project("Nope", "9003", CTX, allow_env_token=True)

    assert _error(excinfo)["code"] == "mcp_project_scope_mismatch"
    assert _error(excinfo)["recoverability"] == "forbidden"


def test_create_project_with_taken_number_is_a_conflict(
    clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = signed_in_client()
    existing = create_project(client, "2426")
    other_user = signed_in_client("john@example.com", "John Mitchell")
    unreachable = create_project(other_user, "2427")
    _use_user_token(client, monkeypatch, ["project:read", "project:create"])

    with pytest.raises(ToolError) as own:
        tool_create_project("Other name", "2426", CTX, allow_env_token=True)
    with pytest.raises(ToolError) as foreign:
        tool_create_project("Other name", "2427", CTX, allow_env_token=True)

    error = _error(own)
    assert error["code"] == "bt_number_taken"
    assert error["recoverability"] == "fatal"
    assert cast(dict[str, object], error["details"])["project_id"] == existing["id"]
    assert client.get(f"/api/v1/projects/{existing['id']}").json()["name"] == existing["name"]
    # A holder outside the issuer's reach is not named.
    assert _error(foreign)["code"] == "bt_number_taken"
    assert _error(foreign)["details"] == {}
    assert str(unreachable["id"]) not in str(foreign.value)


def test_project_create_scope_cannot_be_put_on_a_project_token(clean_mcp_tables: None) -> None:
    client = signed_in_client()
    project = create_project(client)

    refused = client.post(
        f"/api/v1/projects/{project['id']}/mcp-tokens",
        headers={"Origin": ORIGIN},
        json={"label": "One project", "scopes": ["project:read", "project:create"]},
    )
    assert refused.status_code == 422
    assert refused.json()["error_code"] == "mcp_scope_user_token_only"

    # The database refuses it too, whatever path writes the row.
    with pytest.raises(CheckViolation), transaction() as conn:
        conn.execute(
            """
            INSERT INTO mcp_tokens (project_id, issued_by_user_id, label, token_hash, token_prefix, scopes)
            SELECT %(project_id)s, owner_id, 'raw', 'hash', 'prefix', ARRAY['project:read', 'project:create']
            FROM projects WHERE id = %(project_id)s
            """,
            {"project_id": project["id"]},
        )


def _device_grant(approver: TestClient, request: dict[str, object]) -> dict[str, Any]:
    """Start, approve and redeem one device authorization; return the token record."""
    started = TestClient(approver.app).post("/api/v1/agent-tokens/device", json=request)
    assert started.status_code == 201, started.text
    body = started.json()
    decided = approver.post(
        f"/api/v1/agent-tokens/device/{body['user_code']}",
        headers={"Origin": ORIGIN},
        json={"decision": "approve"},
    )
    assert decided.status_code == 200, decided.text
    polled = TestClient(approver.app).post(
        "/api/v1/agent-tokens/device/poll", json={"device_code": body["device_code"]}
    )
    assert polled.json()["status"] == "approved"
    return cast(dict[str, Any], polled.json()["token_record"])


def test_device_authorization_grants_project_create_only_when_asked(clean_mcp_tables: None) -> None:
    approver = signed_in_client()

    asked = _device_grant(approver, {"label": "Loader", "scopes": ["project:read", "project:create"]})
    default = _device_grant(approver, {"label": "Everyday"})
    full = _device_grant(approver, {"label": "Everyday", "scopes": FULL_USER_SCOPES + ["catalog:read"]})

    assert asked["scopes"] == ["project:read", "project:create"]
    assert asked["project_id"] is None
    assert "project:create" not in default["scopes"]
    assert "project:create" not in full["scopes"]


# ------------------------------- asset uploads -------------------------------


def test_upload_intents_and_completion_round_trip(
    clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch, fake_r2: FakeR2Client
) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, FULL_USER_SCOPES)

    created = tool_create_asset_upload_intents(project_id, [_intent(PDF)], CTX, allow_env_token=True)

    item = created.items[0]
    assert item.ok and not created.partial_failure
    assert item.asset is not None and item.asset.upload_status == "pending"
    assert item.upload_url is not None and item.expires_at is not None
    assert item.duplicate_of is None

    fake_r2.put_object(item.asset.object_key, PDF, "application/pdf")
    completed = tool_complete_asset_uploads(project_id, [item.asset.id], CTX, allow_env_token=True)

    assert completed.items[0].ok
    assert completed.items[0].asset is not None
    assert completed.items[0].asset.upload_status == "uploaded"


def test_duplicate_intent_reports_existing_asset_and_its_status(
    clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch, fake_r2: FakeR2Client
) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, FULL_USER_SCOPES)
    uploaded_id = _upload(fake_r2, project_id, PDF)
    pending = tool_create_asset_upload_intents(
        project_id, [_intent(PDF + b"pending", filename="b.pdf")], CTX, allow_env_token=True
    )
    pending_id = cast(Any, pending.items[0].asset).id

    again = tool_create_asset_upload_intents(
        project_id,
        [_intent(PDF, filename="a-copy.pdf"), _intent(PDF + b"pending", filename="b-copy.pdf")],
        CTX,
        allow_env_token=True,
    )

    finished, unfinished = again.items
    assert finished.duplicate_of == uploaded_id and finished.upload_url is None
    assert finished.asset is not None and finished.asset.upload_status == "uploaded"
    assert unfinished.duplicate_of == pending_id and unfinished.upload_url is None
    assert unfinished.asset is not None and unfinished.asset.upload_status == "pending"


def test_completion_failure_does_not_fail_other_items(
    clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch, fake_r2: FakeR2Client
) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, FULL_USER_SCOPES)
    created = tool_create_asset_upload_intents(
        project_id, [_intent(PDF), _intent(PDF + b"never put", filename="b.pdf")], CTX, allow_env_token=True
    )
    first, never_put = (cast(Any, item.asset) for item in created.items)
    fake_r2.put_object(first.object_key, PDF, "application/pdf")

    completed = tool_complete_asset_uploads(
        project_id, [first.id, never_put.id, "asset_missing"], CTX, allow_env_token=True
    )

    assert completed.partial_failure
    assert [item.ok for item in completed.items] == [True, False, False]
    assert cast(Any, completed.items[1].error).code == "asset_mime_not_allowed"
    assert cast(Any, completed.items[2].error).code == "asset_not_found"


def test_unexpected_completion_failure_does_not_abort_the_batch(
    clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, FULL_USER_SCOPES)
    r2 = FakeR2Client()
    rendered: list[str] = []

    class RecordingThumbnailer(NoopThumbnailer):
        def render_for_asset(self, project_id: Any, asset_id: str) -> None:
            rendered.append(asset_id)

    service = AssetService(r2, RecordingThumbnailer())
    monkeypatch.setattr("features.mcp.tools.get_asset_service", lambda: service)
    created = tool_create_asset_upload_intents(
        project_id, [_intent(PDF), _intent(PDF + b"c", filename="c.pdf")], CTX, allow_env_token=True
    )
    first, last = (cast(Any, item.asset) for item in created.items)
    r2.put_object(first.object_key, PDF, "application/pdf")
    r2.put_object(last.object_key, PDF + b"c", "application/pdf")

    # A NUL byte in the id makes PostgreSQL raise a DataError, not an HTTPException.
    completed = tool_complete_asset_uploads(project_id, [first.id, "asset_\x00bad", last.id], CTX, allow_env_token=True)

    assert [item.ok for item in completed.items] == [True, False, True]
    error = cast(Any, completed.items[1].error)
    assert error.code == "asset_upload_complete_failed"
    assert "NUL" not in error.message and "\x00" not in error.message
    assert rendered == [first.id, last.id]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "arguments", "path"),
    [
        ("create_project", {"name": "X", "bt_number": "9100", "cert_programs": ["invalid"]}, "cert_programs.0"),
        ("create_status_items", {"items": ["not an object"]}, "items.0"),
        (
            "update_status_item",
            {"item_id": "00000000-0000-0000-0000-000000000000", "changes": {"state": "x"}},
            "changes.state",
        ),
        ("create_asset_upload_intents", {"items": [{"asset_kind": "nope"}]}, "items.0.asset_kind"),
        ("complete_asset_uploads", {"asset_ids": [5]}, "asset_ids.0"),
        # Wrong container types, one per structured argument.
        ("create_project", {"name": "X", "bt_number": "9101", "cert_programs": {}}, "cert_programs"),
        ("create_status_items", {"items": {}}, "items"),
        ("update_status_item", {"item_id": "00000000-0000-0000-0000-000000000000", "changes": 5}, "changes"),
        ("create_asset_upload_intents", {"items": None}, "items"),
        ("complete_asset_uploads", {"asset_ids": 5}, "asset_ids"),
    ],
)
async def test_registered_tools_return_validation_envelope_for_malformed_arguments(
    tool: str,
    arguments: dict[str, object],
    path: str,
    clean_mcp_tables: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, FULL_USER_SCOPES + ["project:create"])
    server = build_mcp_server(allow_env_token=True)
    if tool != "create_project":
        arguments = {"project_id": project_id, **arguments}

    with pytest.raises(ToolError) as excinfo:
        await server.call_tool(tool, arguments)

    error = json.loads(str(excinfo.value).removeprefix(f"Error executing tool {tool}: "))
    assert error["code"] == "validation_error"
    assert any(message.startswith(path) for message in error["details"]["errors"])


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("create_project", {"name": "X", "bt_number": "9102", "cert_programs": {}}),
        ("create_status_items", {"items": {}}),
        ("update_status_item", {"item_id": "00000000-0000-0000-0000-000000000000", "changes": 5}),
        ("create_asset_upload_intents", {"items": None}),
        ("complete_asset_uploads", {"asset_ids": 5}),
    ],
)
async def test_scope_is_checked_before_malformed_arguments(
    tool: str,
    arguments: dict[str, object],
    clean_mcp_tables: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, ["project:read", "asset:read"])
    server = build_mcp_server(allow_env_token=True)
    if tool != "create_project":
        arguments = {"project_id": project_id, **arguments}

    with pytest.raises(ToolError, match="mcp_scope_insufficient"):
        await server.call_tool(tool, arguments)


@pytest.mark.anyio
async def test_load_path_tools_publish_their_argument_types() -> None:
    tools = {tool.name: tool.inputSchema["properties"] for tool in await build_mcp_server().list_tools()}

    assert tools["create_project"]["cert_programs"]["type"] == "array"
    assert tools["create_project"]["cert_programs"]["items"] == {"enum": ["phi", "phius"], "type": "string"}
    assert tools["create_project"]["cert_programs"]["default"] == []
    for tool, arg, element in (
        ("create_status_items", "items", "object"),
        ("create_asset_upload_intents", "items", "object"),
        ("complete_asset_uploads", "asset_ids", "string"),
    ):
        assert tools[tool][arg]["type"] == "array"
        assert tools[tool][arg]["items"] == {"type": element}
        assert (tools[tool][arg]["minItems"], tools[tool][arg]["maxItems"]) == (1, 50)
    assert tools["update_status_item"]["changes"]["type"] == "object"


def test_unexpected_intent_failure_does_not_abort_the_batch(
    clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch, fake_r2: FakeR2Client
) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, FULL_USER_SCOPES)
    real_intent = AssetService.create_upload_intent

    def fail_on_second_file(self: AssetService, access: Any, payload: Any) -> Any:
        if payload.original_filename == "b.pdf":
            raise RuntimeError("internal detail")
        return real_intent(self, access, payload)

    monkeypatch.setattr(AssetService, "create_upload_intent", fail_on_second_file)

    created = tool_create_asset_upload_intents(
        project_id,
        [_intent(PDF), _intent(PDF + b"b", filename="b.pdf"), _intent(PDF + b"c", filename="c.pdf")],
        CTX,
        allow_env_token=True,
    )

    assert [item.ok for item in created.items] == [True, False, True]
    assert all(item.upload_url for item in created.items if item.ok)
    assert cast(Any, created.items[1].error).code == "asset_upload_intent_failed"
    assert "internal detail" not in created.model_dump_json()


def test_asset_upload_tools_require_asset_write(clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, ["project:read", "project:write", "asset:read"])

    with pytest.raises(ToolError, match="mcp_scope_insufficient"):
        tool_create_asset_upload_intents(project_id, [_intent(PDF)], CTX, allow_env_token=True)
    with pytest.raises(ToolError, match="mcp_scope_insufficient"):
        tool_complete_asset_uploads(project_id, ["asset_x"], CTX, allow_env_token=True)


# -------------------------------- status items -------------------------------


def test_create_status_items_distinguishes_explicit_null_date(
    clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, FULL_USER_SCOPES)

    created = tool_create_status_items(
        project_id,
        [
            {"title": "Done, date unknown", "state": "done", "completion_date": None},
            {"title": "Done today", "state": "done"},
            {"title": "Dated", "state": "done", "completion_date": "2018-05-01", "description": "From V0"},
            {"title": "Open"},
        ],
        CTX,
        allow_env_token=True,
    )

    dates = [item.completion_date for item in created.items]
    assert dates == [None, date.today(), date(2018, 5, 1), None]
    assert [item["title"] for item in client.get(f"/api/v1/projects/{project_id}/status-items").json()["items"]] == [
        "Done, date unknown",
        "Done today",
        "Dated",
        "Open",
    ]


def test_create_status_items_validates_whole_batch_before_writing(
    clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, FULL_USER_SCOPES)

    with pytest.raises(ToolError) as excinfo:
        tool_create_status_items(project_id, [{"title": "Fine"}, {"title": ""}], CTX, allow_env_token=True)

    error = _error(excinfo)
    assert error["code"] == "validation_error"
    messages = cast(dict[str, list[str]], error["details"])["errors"]
    assert any(message.startswith("items.1.title") for message in messages)
    assert client.get(f"/api/v1/projects/{project_id}/status-items").json()["items"] == []


@pytest.mark.anyio
async def test_update_status_item_patch_semantics_through_registered_tool(
    clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, FULL_USER_SCOPES)
    server = build_mcp_server(allow_env_token=True)
    _, created = await server.call_tool(
        "create_status_items",
        {
            "project_id": project_id,
            "items": [
                {"title": "Step", "state": "done", "description": "Keep me"},
                {"title": "Undated", "state": "done", "completion_date": None},
            ],
        },
    )
    item, undated = cast(dict[str, Any], created)["items"]
    assert item["completion_date"] == date.today().isoformat()
    assert undated["completion_date"] is None

    _, cleared = await server.call_tool(
        "update_status_item",
        {"project_id": project_id, "item_id": item["id"], "changes": {"completion_date": None}},
    )

    cleared_item = cast(dict[str, Any], cleared)
    assert cleared_item["completion_date"] is None
    assert cleared_item["state"] == "done"
    assert cleared_item["description"] == "Keep me"


def test_update_status_item_in_another_project_is_refused(
    clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = signed_in_client()
    first = cast(str, create_project(client, "2426")["id"])
    second = cast(str, create_project(client, "2427")["id"])
    _use_user_token(client, monkeypatch, FULL_USER_SCOPES)
    item = tool_create_status_items(first, [{"title": "Mine"}], CTX, allow_env_token=True).items[0]

    with pytest.raises(ToolError) as excinfo:
        tool_update_status_item(second, str(item.id), {"title": "Hijack"}, CTX, allow_env_token=True)

    assert _error(excinfo)["code"] == "status_item_not_found"
    assert client.get(f"/api/v1/projects/{first}/status-items").json()["items"][0]["title"] == "Mine"


def test_status_item_tools_require_project_write(clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, ["project:read", "asset:read", "asset:write"])

    with pytest.raises(ToolError, match="mcp_scope_insufficient"):
        tool_create_status_items(project_id, [{"title": "x"}], CTX, allow_env_token=True)
    with pytest.raises(ToolError, match="mcp_scope_insufficient"):
        tool_update_status_item(project_id, "00000000-0000-0000-0000-000000000000", {}, CTX, allow_env_token=True)


# ------------------------------- weather source ------------------------------


EPW_INTENT = {"kind": "epw", "filename": "station.epw", "content_type": "text/plain"}


def test_attach_weather_source_from_uploaded_epw(
    clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch, fake_r2: FakeR2Client
) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, FULL_USER_SCOPES)
    body = epw_bytes()
    epw_id = _upload(fake_r2, project_id, body, **EPW_INTENT)

    source = tool_attach_weather_source(project_id, epw_id, CTX, allow_env_token=True)

    assert source["kind"] == "weather"
    assert source["ref"] == epw_id
    assert cast(dict[str, Any], source["data"])["provider"] == "upload"
    assert client.get(f"/api/v1/projects/{project_id}/location").json()["epw_asset_id"] == epw_id


@pytest.mark.parametrize("case", ["missing", "wrong_kind", "pending"])
def test_attach_weather_source_rejects_unusable_asset(
    case: str, clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch, fake_r2: FakeR2Client
) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, FULL_USER_SCOPES)
    body = epw_bytes()
    if case == "missing":
        asset_id, expected = "asset_missing", "asset_not_found"
    elif case == "wrong_kind":
        asset_id, expected = _upload(fake_r2, project_id, PDF), "asset_kind_mismatch"
    else:
        intent = tool_create_asset_upload_intents(project_id, [_intent(body, **EPW_INTENT)], CTX, allow_env_token=True)
        asset_id, expected = cast(Any, intent.items[0].asset).id, "asset_upload_incomplete"

    with pytest.raises(ToolError) as excinfo:
        tool_attach_weather_source(project_id, asset_id, CTX, allow_env_token=True)

    assert _error(excinfo)["code"] == expected
    assert client.get(f"/api/v1/projects/{project_id}/climate/sources").json()["items"] == []


@pytest.mark.parametrize(
    "scopes",
    [["project:read", "project:write", "asset:read"], ["project:read", "asset:read", "asset:write"]],
    ids=["no_asset_write", "no_project_write"],
)
def test_attach_weather_source_requires_both_write_scopes(
    scopes: list[str], clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, scopes)

    with pytest.raises(ToolError) as excinfo:
        tool_attach_weather_source(project_id, "asset_x", CTX, allow_env_token=True)

    assert json.loads(str(excinfo.value))["code"] == "mcp_scope_insufficient"


# --------------------------- boundaries and caps -----------------------------


def test_project_token_is_refused_on_another_project(clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch) -> None:
    client = signed_in_client()
    project_a = create_project(client, "2426")
    project_b = cast(str, create_project(client, "2427")["id"])
    _use_project_token(client, monkeypatch, project_a["id"], FULL_USER_SCOPES)

    calls = [
        lambda: tool_create_status_items(project_b, [{"title": "x"}], CTX, allow_env_token=True),
        lambda: tool_create_asset_upload_intents(project_b, [_intent(PDF)], CTX, allow_env_token=True),
        lambda: tool_attach_weather_source(project_b, "asset_x", CTX, allow_env_token=True),
    ]
    for call in calls:
        with pytest.raises(ToolError) as excinfo:
            call()
        assert _error(excinfo)["code"] == "mcp_project_scope_mismatch"
    assert client.get(f"/api/v1/projects/{project_b}/status-items").json()["items"] == []


def test_batches_over_fifty_are_rejected_whole(clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, FULL_USER_SCOPES)
    intents = [_intent(PDF + str(index).encode(), filename=f"{index}.pdf") for index in range(51)]

    calls = [
        lambda: tool_create_asset_upload_intents(project_id, intents, CTX, allow_env_token=True),
        lambda: tool_complete_asset_uploads(project_id, [f"asset_{i}" for i in range(51)], CTX, allow_env_token=True),
        lambda: tool_create_status_items(project_id, [{"title": f"{i}"} for i in range(51)], CTX, allow_env_token=True),
    ]
    for call in calls:
        with pytest.raises(ToolError) as excinfo:
            call()
        assert _error(excinfo)["code"] == "validation_error"
    assert client.get(f"/api/v1/projects/{project_id}/assets").json() == []
    assert client.get(f"/api/v1/projects/{project_id}/status-items").json()["items"] == []


def test_revoked_token_is_refused(clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    record = _use_user_token(client, monkeypatch, FULL_USER_SCOPES)
    revoked = client.post(f"/api/v1/agent-tokens/{record['id']}/revoke", headers={"Origin": ORIGIN})
    assert revoked.status_code == 200, revoked.text

    with pytest.raises(ToolError) as excinfo:
        tool_create_status_items(project_id, [{"title": "x"}], CTX, allow_env_token=True)

    assert _error(excinfo)["code"] == "not_authenticated"
    assert client.get(f"/api/v1/projects/{project_id}/status-items").json()["items"] == []


def test_status_batch_is_all_or_nothing(clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, FULL_USER_SCOPES)
    real_insert = status_repository.insert_status_item
    calls = {"count": 0}

    def fail_on_second(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("simulated mid-batch failure")
        return real_insert(*args, **kwargs)

    monkeypatch.setattr(status_repository, "insert_status_item", fail_on_second)

    with pytest.raises(RuntimeError):
        tool_create_status_items(project_id, [{"title": "one"}, {"title": "two"}], CTX, allow_env_token=True)

    assert calls["count"] == 2
    assert client.get(f"/api/v1/projects/{project_id}/status-items").json()["items"] == []


@pytest.mark.parametrize("field", ["title", "state", "order_index"])
def test_update_status_item_rejects_null_on_required_field(
    field: str, clean_mcp_tables: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = signed_in_client()
    project_id = cast(str, create_project(client)["id"])
    _use_user_token(client, monkeypatch, FULL_USER_SCOPES)
    item = tool_create_status_items(project_id, [{"title": "Keep"}], CTX, allow_env_token=True).items[0]

    with pytest.raises(ToolError) as excinfo:
        tool_update_status_item(project_id, str(item.id), {field: None}, CTX, allow_env_token=True)

    error = _error(excinfo)
    assert error["code"] == "validation_error"
    assert cast(dict[str, list[str]], error["details"])["errors"] == [f"changes.{field}: may be omitted but not null"]
    assert client.get(f"/api/v1/projects/{project_id}/status-items").json()["items"][0]["title"] == "Keep"
