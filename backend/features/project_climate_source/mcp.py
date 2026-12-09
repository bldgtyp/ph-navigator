"""Project-scoped MCP tools for climate sources.

The read tool mirrors the REST list surface. The only write is attaching the
weather source from already-uploaded files, which the migration loader needs;
other create/patch/delete paths stay browser-driven (matching the read-mostly
project_location MCP surface).
"""

from __future__ import annotations

from fastapi import HTTPException
from mcp.server.fastmcp import Context

from features.mcp.helpers import (
    current_token,
    parse_uuid,
    project_access_or_error,
    raise_http_exception_as_mcp_error,
    require_token_scope_or_error,
    validate_model_or_error,
)
from features.mcp.tools_assets import get_asset_service
from features.project_climate_source.models import AttachWeatherFromUploadRequest
from features.project_climate_source.service import attach_weather_source_from_upload, list_project_climate_sources
from features.projects.access import require_editor_user


def tool_list_project_climate_sources(project_id: str, ctx: Context, *, allow_env_token: bool) -> dict[str, object]:
    """List the climate sources attached to one token-visible project."""
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    project_access_or_error(token, parsed_project_id, "project:read", ctx)
    return list_project_climate_sources(parsed_project_id).model_dump(mode="json")


def tool_attach_weather_source(
    project_id: str,
    epw_asset_id: str,
    ctx: Context,
    *,
    allow_env_token: bool,
    stat_asset_id: str | None = None,
    ddy_asset_id: str | None = None,
) -> dict[str, object]:
    """Attach the project's weather source from uploaded EPW (+ optional STAT, DDY) assets.

    Same service as REST ``POST .../climate/sources/weather/from-upload``: it
    replaces any existing weather source and also sets the project location's
    ``epw_asset_id``. Requires ``project:write`` and ``asset:write``.
    """
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    access = project_access_or_error(token, parsed_project_id, "project:write", ctx)
    require_token_scope_or_error(token, parsed_project_id, "asset:write", ctx)
    payload = validate_model_or_error(
        AttachWeatherFromUploadRequest,
        {"epw_asset_id": epw_asset_id, "stat_asset_id": stat_asset_id, "ddy_asset_id": ddy_asset_id},
        "Weather source request failed validation.",
        ctx,
    )
    try:
        user = require_editor_user(access)
        return attach_weather_source_from_upload(
            access,
            epw_asset_id=payload.epw_asset_id,
            stat_asset_id=payload.stat_asset_id,
            ddy_asset_id=payload.ddy_asset_id,
            user=user,
            request_meta=None,
            asset_service=get_asset_service(),
        ).model_dump(mode="json")
    except HTTPException as exc:
        raise_http_exception_as_mcp_error(
            exc,
            ctx,
            default_code="weather_source_attach_failed",
            default_message="Weather source attach failed.",
            default_recoverability="fatal",
            # Finish the upload (complete_asset_uploads), then retry.
            recoverability_by_code={"asset_upload_incomplete": "refresh"},
        )
