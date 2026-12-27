"""Project and status MCP tools."""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException
from mcp.server.fastmcp import Context
from pydantic import BaseModel, ConfigDict, Field

from features.mcp.helpers import (
    current_token,
    parse_uuid,
    project_access_or_error,
    raise_http_exception_as_mcp_error,
    raise_mcp_error,
    require_token_scope_or_error,
    validate_model_or_error,
)
from features.mcp.models import (
    McpProjectEnvelope,
    McpProjectListEnvelope,
    McpStatusItemListEnvelope,
    McpVersionListEnvelope,
)
from features.mcp.tools_shared import get_project_detail_or_error, token_user_or_error
from features.project_status.models import StatusItemCreateRequest, StatusItemPublic, StatusItemUpdateRequest
from features.project_status.service import create_status_items, list_project_status_items, update_status_item
from features.projects.access import user_may_reach_project
from features.projects.models import (
    CreateProjectRequest,
    ProjectDeleteRequest,
    ProjectDetail,
    ProjectHardDeleteRequest,
    ProjectSummary,
)
from features.projects.service import create_project, hard_delete_project, list_dashboard_projects, restore_project
from features.projects.service import delete_project as soft_delete_project

__all__ = [
    "MAX_STATUS_ITEMS_PER_CALL",
    "tool_create_project",
    "tool_create_status_items",
    "tool_delete_project",
    "tool_get_project",
    "tool_hard_delete_project",
    "tool_list_projects",
    "tool_list_status_items",
    "tool_list_versions",
    "tool_restore_project",
    "tool_update_status_item",
]

MAX_STATUS_ITEMS_PER_CALL = 50
_REQUIRED_STATUS_FIELDS = ("title", "state", "order_index")


class _StatusItemBatch(BaseModel):
    """Validates a whole create batch before the first write."""

    model_config = ConfigDict(extra="forbid")

    items: list[StatusItemCreateRequest] = Field(min_length=1, max_length=MAX_STATUS_ITEMS_PER_CALL)


def _project_envelope(detail: ProjectDetail) -> McpProjectEnvelope:
    return McpProjectEnvelope(
        project=ProjectSummary.model_validate(
            detail.model_dump(exclude={"versions", "active_version", "access_mode", "owner_display_name"})
        ),
        active_version=detail.active_version,
        versions=detail.versions,
    )


def tool_list_projects(ctx: Context, *, allow_env_token: bool) -> McpProjectListEnvelope:
    token = current_token(ctx, allow_env_token)
    if token.project_id is None:
        require_token_scope_or_error(token, None, "project:read", ctx)
        user = token_user_or_error(token.issued_by_user_id, ctx)
        return McpProjectListEnvelope(projects=list_dashboard_projects(user).projects)
    project_access_or_error(token, token.project_id, "project:read", ctx)
    detail = get_project_detail_or_error(token.project_id, "viewer", ctx)
    project = ProjectSummary.model_validate(
        detail.model_dump(exclude={"versions", "active_version", "access_mode", "owner_display_name"})
    )
    return McpProjectListEnvelope(projects=[project])


def tool_get_project(project_id: str, ctx: Context, *, allow_env_token: bool) -> McpProjectEnvelope:
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    project_access_or_error(token, parsed_project_id, "project:read", ctx)
    return _project_envelope(get_project_detail_or_error(parsed_project_id, "editor", ctx))


def tool_create_project(
    name: str,
    bt_number: str,
    ctx: Context,
    *,
    allow_env_token: bool,
    cert_programs: object = None,
    client: str | None = None,
    phius_number: str | None = None,
    phius_dropbox_url: str | None = None,
) -> McpProjectEnvelope:
    """Create a project owned by the token's issuer through the REST create service.

    Only a user-scoped token holding ``project:create`` may call this; a
    project-scoped token fails the project boundary check before any write.
    """
    token = current_token(ctx, allow_env_token)
    require_token_scope_or_error(token, None, "project:create", ctx)
    payload = validate_model_or_error(
        CreateProjectRequest,
        {
            "name": name,
            "bt_number": bt_number,
            "client": client,
            "cert_programs": [] if cert_programs is None else cert_programs,
            "phius_number": phius_number,
            "phius_dropbox_url": phius_dropbox_url,
        },
        "Project create request failed validation.",
        ctx,
    )
    user = token_user_or_error(token.issued_by_user_id, ctx)
    try:
        detail = create_project(payload, user, request_meta=None)
    except HTTPException as exc:
        if (holder := _bt_number_holder(exc)) is not None and not user_may_reach_project(user, holder):
            raise_mcp_error("bt_number_taken", "BT number is already assigned to another project.", "fatal", ctx)
        raise_http_exception_as_mcp_error(
            exc,
            ctx,
            default_code="project_create_failed",
            default_message="Project create failed.",
            default_recoverability="fatal",
        )
    return _project_envelope(detail)


def _bt_number_holder(exc: HTTPException) -> UUID | None:
    """The project id a ``bt_number_taken`` conflict names, if it names one."""
    detail = exc.detail if isinstance(exc.detail, dict) else {}
    details = detail.get("details")
    if detail.get("error_code") != "bt_number_taken" or not isinstance(details, dict):
        return None
    return UUID(str(details["project_id"])) if "project_id" in details else None


def tool_list_versions(project_id: str, ctx: Context, *, allow_env_token: bool) -> McpVersionListEnvelope:
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    project_access_or_error(token, parsed_project_id, "project:read", ctx)
    detail = get_project_detail_or_error(parsed_project_id, "editor", ctx)
    return McpVersionListEnvelope(versions=detail.versions)


def tool_delete_project(project_id: str, ctx: Context, *, allow_env_token: bool) -> dict[str, object]:
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    require_token_scope_or_error(token, parsed_project_id, "project:write", ctx)
    user = token_user_or_error(token.issued_by_user_id, ctx)
    try:
        return soft_delete_project(
            parsed_project_id,
            ProjectDeleteRequest(confirm=True),
            user,
            request_meta=None,
        ).model_dump(mode="json")
    except HTTPException as exc:
        raise_http_exception_as_mcp_error(
            exc,
            ctx,
            default_code="project_delete_failed",
            default_message="Project delete failed.",
            default_recoverability="fatal",
            recoverability_by_code={"project_not_found": "refresh"},
        )


def tool_restore_project(project_id: str, ctx: Context, *, allow_env_token: bool) -> dict[str, object]:
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    require_token_scope_or_error(token, parsed_project_id, "project:write", ctx)
    user = token_user_or_error(token.issued_by_user_id, ctx)
    try:
        return restore_project(parsed_project_id, user, request_meta=None).model_dump(mode="json")
    except HTTPException as exc:
        raise_http_exception_as_mcp_error(
            exc,
            ctx,
            default_code="project_restore_failed",
            default_message="Project restore failed.",
            default_recoverability="fatal",
            recoverability_by_code={"project_restore_expired": "fatal", "project_not_found": "refresh"},
        )


def tool_hard_delete_project(
    project_id: str,
    confirm_project_name: str,
    confirm_bt_number: str,
    ctx: Context,
    *,
    allow_env_token: bool,
) -> dict[str, object]:
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    require_token_scope_or_error(token, parsed_project_id, "project:write", ctx)
    user = token_user_or_error(token.issued_by_user_id, ctx)
    try:
        return hard_delete_project(
            parsed_project_id,
            ProjectHardDeleteRequest(
                confirm_project_name=confirm_project_name,
                confirm_bt_number=confirm_bt_number,
            ),
            user=user,
            request_meta=None,
        ).model_dump(mode="json")
    except HTTPException as exc:
        raise_http_exception_as_mcp_error(
            exc,
            ctx,
            default_code="project_hard_delete_failed",
            default_message="Project hard-delete failed.",
            default_recoverability="fatal",
            recoverability_by_code={
                "project_not_found": "refresh",
                "project_hard_delete_project_restored": "refresh",
                "project_hard_delete_storage_partial_failure": "retry",
            },
        )


def tool_list_status_items(project_id: str, ctx: Context, *, allow_env_token: bool) -> McpStatusItemListEnvelope:
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    access = project_access_or_error(token, parsed_project_id, "project:read", ctx)
    response = list_project_status_items(access)
    return McpStatusItemListEnvelope(items=response.items)


def tool_create_status_items(
    project_id: str,
    items: object,
    ctx: Context,
    *,
    allow_env_token: bool,
) -> McpStatusItemListEnvelope:
    """Create status items in order, all-or-nothing, through the status service.

    As in REST, a ``done`` item that omits ``completion_date`` gets today's
    date; an item that sends ``completion_date: null`` explicitly stays undated.
    """
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    access = project_access_or_error(token, parsed_project_id, "project:write", ctx)
    batch = validate_model_or_error(_StatusItemBatch, {"items": items}, "Status items failed validation.", ctx)
    try:
        return McpStatusItemListEnvelope(items=create_status_items(batch.items, access))
    except HTTPException as exc:
        raise_http_exception_as_mcp_error(
            exc,
            ctx,
            default_code="status_item_create_failed",
            default_message="Status item create failed.",
            default_recoverability="fatal",
        )


def tool_update_status_item(
    project_id: str,
    item_id: str,
    changes: object,
    ctx: Context,
    *,
    allow_env_token: bool,
) -> StatusItemPublic:
    """Patch one status item through the REST patch service (PATCH semantics).

    Only keys present in ``changes`` are written, so ``{"completion_date": null}``
    clears the date while an omitted key leaves it alone.
    """
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    parsed_item_id = parse_uuid(item_id, "item_id", ctx)
    token = current_token(ctx, allow_env_token)
    access = project_access_or_error(token, parsed_project_id, "project:write", ctx)
    payload = validate_model_or_error(
        StatusItemUpdateRequest, changes, "Status item changes failed validation.", ctx, path="changes"
    )
    # These columns are NOT NULL; REST lets an explicit null reach the database.
    if nulled := [
        key for key in _REQUIRED_STATUS_FIELDS if key in payload.model_fields_set and getattr(payload, key) is None
    ]:
        raise_mcp_error(
            "validation_error",
            "Status item changes failed validation.",
            "fatal",
            ctx,
            {"errors": [f"changes.{key}: may be omitted but not null" for key in nulled]},
        )
    try:
        return update_status_item(parsed_item_id, payload, access)
    except HTTPException as exc:
        raise_http_exception_as_mcp_error(
            exc,
            ctx,
            default_code="status_item_update_failed",
            default_message="Status item update failed.",
            default_recoverability="fatal",
            recoverability_by_code={"status_item_not_found": "refresh"},
        )
