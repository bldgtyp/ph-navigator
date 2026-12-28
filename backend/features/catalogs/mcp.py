"""MCP tools for the shared PH-Navigator reference catalogs.

Catalog rows (materials, window frames, window glazings) are shared
reference data across projects, so reads require a valid MCP token
(project-scoped or user-scoped) without gating on a single project.

Writes are import-only: preview, then commit, through the same services as the
browser's Import JSON. They need a user-scoped token holding ``catalog:write``
whose issuer still holds ``catalog.edit``. Changing or removing a row stays a
human action in the UI, because every project shares it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from fastapi import HTTPException, Request
from mcp.server.fastmcp import Context
from pydantic import BaseModel, ConfigDict, Field

from features.access.capabilities import CATALOG_EDIT
from features.access.user_capabilities import require_user_capability
from features.auth.models import UserPublic
from features.catalogs._shared import CATALOG_SCHEMA_VERSION
from features.catalogs.frame_types.import_export import file_format as frame_format
from features.catalogs.frame_types.import_export import service as frame_import
from features.catalogs.frame_types.service import list_frame_types
from features.catalogs.glazing_types.import_export import file_format as glazing_format
from features.catalogs.glazing_types.import_export import service as glazing_import
from features.catalogs.glazing_types.service import list_glazing_types
from features.catalogs.materials.import_export import file_format as material_format
from features.catalogs.materials.import_export import service as material_import
from features.catalogs.materials.models import MATERIAL_CATEGORY_IDS
from features.catalogs.materials.service import list_materials
from features.mcp.helpers import (
    current_token,
    raise_http_exception_as_mcp_error,
    raise_mcp_error,
    require_token_scope_or_error,
    validate_model_or_error,
)
from features.mcp.models import McpRecoverability
from features.mcp.tools_shared import token_user_or_error

__all__ = [
    "MAX_IMPORT_ROWS_PER_CALL",
    "CatalogName",
    "tool_commit_catalog_import",
    "tool_list_catalog_frame_types",
    "tool_list_catalog_glazing_types",
    "tool_preview_catalog_import",
    "tool_search_catalog_materials",
]

_MAX_CATALOG_LIMIT = 500
# Bounds the per-row lists (`row_indices`, `inserted_ids`) an agent reads back.
MAX_IMPORT_ROWS_PER_CALL: Final[int] = 500

CatalogName = Literal["frame_types", "glazing_types", "materials"]


@dataclass(frozen=True)
class _CatalogImport:
    """One catalog's import file header and its preview/commit services."""

    kind: str
    schema_version: int
    preview: Callable[[dict[str, object], UserPublic], BaseModel]
    commit: Callable[[str, UserPublic, Request | None], BaseModel]


_CATALOG_IMPORTS: Final[dict[CatalogName, _CatalogImport]] = {
    "frame_types": _CatalogImport(
        frame_format.FILE_KIND,
        frame_format.CURRENT_SCHEMA_VERSION,
        frame_import.preview_import,
        frame_import.commit_import,
    ),
    "glazing_types": _CatalogImport(
        glazing_format.FILE_KIND,
        glazing_format.CURRENT_SCHEMA_VERSION,
        glazing_import.preview_import,
        glazing_import.commit_import,
    ),
    "materials": _CatalogImport(
        material_format.FILE_KIND,
        material_format.CURRENT_SCHEMA_VERSION,
        material_import.preview_import,
        material_import.commit_import,
    ),
}

# The preview store lives in the server process, so a restart loses it too.
_IMPORT_RECOVERABILITY: Final[dict[str, McpRecoverability]] = {
    "catalog_import_token_missing": "refresh",
    "catalog_import_preview_stale": "refresh",
    "catalog_import_token_forbidden": "forbidden",
}


class _PreviewArguments(BaseModel):
    """Row shape is not checked here: the pipeline reports a bad row per index."""

    model_config = ConfigDict(extra="forbid")

    catalog: CatalogName
    rows: list[object] = Field(min_length=1, max_length=MAX_IMPORT_ROWS_PER_CALL)


class _CommitArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    catalog: CatalogName
    preview_token: str = Field(min_length=1)


def _validate_limit(limit: int, ctx: Context) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > _MAX_CATALOG_LIMIT:
        raise_mcp_error(
            "validation_error",
            f"limit must be an integer between 1 and {_MAX_CATALOG_LIMIT}.",
            "fatal",
            ctx,
            {"field": "limit", "min": 1, "max": _MAX_CATALOG_LIMIT},
        )
    return limit


def _validate_offset(offset: int, ctx: Context) -> int:
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise_mcp_error(
            "validation_error",
            "offset must be an integer of 0 or more.",
            "fatal",
            ctx,
            {"field": "offset", "min": 0},
        )
    return offset


def _page(matched: Sequence[BaseModel], *, limit: int, offset: int) -> dict[str, object]:
    """One page of the matched rows, in the ``name, id`` order every catalog list query uses.

    Paged here rather than in SQL because ``query`` is matched here, so only this side
    knows ``total_matched``.
    """
    end = offset + limit
    truncated = end < len(matched)
    return {
        "items": [item.model_dump(mode="json") for item in matched[offset:end]],
        "total_matched": len(matched),
        "truncated": truncated,
        "offset": offset,
        "next_offset": end if truncated else None,
    }


def _normalize_optional_text(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _normalize_manufacturers(manufacturers: list[str] | None) -> list[str] | None:
    if manufacturers is None:
        return None
    return [item.strip() for item in manufacturers if isinstance(item, str) and item.strip()]


def _matches_query(query: str | None, *fields: str | None) -> bool:
    if query is None:
        return True
    needle = query.casefold()
    return any(field is not None and needle in field.casefold() for field in fields)


async def tool_search_catalog_materials(
    ctx: Context,
    *,
    allow_env_token: bool,
    query: str | None = None,
    category: str | None = None,
    limit: int = 50,
    offset: int = 0,
    include_inactive: bool = False,
) -> dict[str, object]:
    """Search Materials catalog rows by optional query and category."""
    validated_limit = _validate_limit(limit, ctx)
    validated_offset = _validate_offset(offset, ctx)
    normalized_category: str | None = None
    if category is not None:
        normalized_category = category.strip()
        if normalized_category not in MATERIAL_CATEGORY_IDS:
            raise_mcp_error(
                "validation_error",
                f"Unknown material category: {normalized_category}",
                "fatal",
                ctx,
                {"field": "category", "allowed": list(MATERIAL_CATEGORY_IDS)},
            )
    normalized_query = _normalize_optional_text(query)

    def _run() -> dict[str, object]:
        current_token(ctx, allow_env_token)
        items = list_materials(include_inactive=include_inactive).items
        matched = [
            item
            for item in items
            if (normalized_category is None or item.category == normalized_category)
            and _matches_query(normalized_query, item.name, item.source)
        ]
        return _page(matched, limit=validated_limit, offset=validated_offset)

    return await asyncio.to_thread(_run)


async def tool_list_catalog_frame_types(
    ctx: Context,
    *,
    allow_env_token: bool,
    manufacturers: list[str] | None = None,
    location: str | None = None,
    operation: str | None = None,
    use: str | None = None,
    query: str | None = None,
    limit: int = 100,
    offset: int = 0,
    include_inactive: bool = False,
) -> dict[str, object]:
    """List Window-Frame catalog rows; active ones carry valid catalog_record_ids for pickFrame."""
    validated_limit = _validate_limit(limit, ctx)
    validated_offset = _validate_offset(offset, ctx)
    normalized_manufacturers = _normalize_manufacturers(manufacturers)
    normalized_location = _normalize_optional_text(location)
    normalized_operation = _normalize_optional_text(operation)
    normalized_use = _normalize_optional_text(use)
    normalized_query = _normalize_optional_text(query)

    def _run() -> dict[str, object]:
        current_token(ctx, allow_env_token)
        items = list_frame_types(
            include_inactive=include_inactive,
            location=normalized_location,
            operation=normalized_operation,
            use=normalized_use,
            manufacturers=normalized_manufacturers,
        ).items
        matched = [
            item
            for item in items
            if _matches_query(normalized_query, item.name, item.manufacturer, item.brand, item.source)
        ]
        return {
            "catalog_schema_version": CATALOG_SCHEMA_VERSION,
            **_page(matched, limit=validated_limit, offset=validated_offset),
        }

    return await asyncio.to_thread(_run)


async def tool_list_catalog_glazing_types(
    ctx: Context,
    *,
    allow_env_token: bool,
    manufacturers: list[str] | None = None,
    query: str | None = None,
    limit: int = 100,
    offset: int = 0,
    include_inactive: bool = False,
) -> dict[str, object]:
    """List Window-Glazing catalog rows; active ones carry valid catalog_record_ids for pickGlazing."""
    validated_limit = _validate_limit(limit, ctx)
    validated_offset = _validate_offset(offset, ctx)
    normalized_manufacturers = _normalize_manufacturers(manufacturers)
    normalized_query = _normalize_optional_text(query)

    def _run() -> dict[str, object]:
        current_token(ctx, allow_env_token)
        items = list_glazing_types(
            include_inactive=include_inactive,
            manufacturers=normalized_manufacturers,
        ).items
        matched = [
            item
            for item in items
            if _matches_query(normalized_query, item.name, item.manufacturer, item.brand, item.source)
        ]
        return {
            "catalog_schema_version": CATALOG_SCHEMA_VERSION,
            **_page(matched, limit=validated_limit, offset=validated_offset),
        }

    return await asyncio.to_thread(_run)


def _catalog_editor_or_error(ctx: Context, allow_env_token: bool) -> UserPublic:
    """The token's issuer, if this call may write the shared catalogs right now."""
    token = current_token(ctx, allow_env_token)
    require_token_scope_or_error(token, None, "catalog:write", ctx)
    user = token_user_or_error(token.issued_by_user_id, ctx)
    try:
        require_user_capability(user, CATALOG_EDIT)
    except HTTPException as exc:
        raise_http_exception_as_mcp_error(
            exc,
            ctx,
            default_code="forbidden",
            default_message="The token's issuer cannot edit the shared catalogs.",
            default_recoverability="forbidden",
        )
    return user


def _unfinished_rename_recoverability(exc: HTTPException) -> McpRecoverability:
    """A running rename finishes by itself; a failed one waits for a person to retry it."""
    detail = exc.detail if isinstance(exc.detail, dict) else {}
    details = detail.get("details")
    return "fatal" if isinstance(details, dict) and details.get("status") == "failed" else "retry"


async def tool_preview_catalog_import(
    catalog: object,
    rows: object,
    ctx: Context,
    *,
    allow_env_token: bool,
) -> dict[str, object]:
    """Dry-run a catalog import and mint the one-shot token that commits it."""

    def _run() -> dict[str, object]:
        user = _catalog_editor_or_error(ctx, allow_env_token)
        arguments = validate_model_or_error(
            _PreviewArguments, {"catalog": catalog, "rows": rows}, "Catalog import preview failed validation.", ctx
        )
        target = _CATALOG_IMPORTS[arguments.catalog]
        body: dict[str, object] = {
            "kind": target.kind,
            "schema_version": target.schema_version,
            "rows": arguments.rows,
        }
        try:
            report = target.preview(body, user).model_dump(mode="json")
        except HTTPException as exc:
            raise_http_exception_as_mcp_error(
                exc,
                ctx,
                default_code="catalog_import_preview_failed",
                default_message="Catalog import preview failed.",
                default_recoverability="fatal",
            )
        return {"catalog": arguments.catalog, "preview_token": report.pop("token"), **report}

    return await asyncio.to_thread(_run)


async def tool_commit_catalog_import(
    catalog: object,
    preview_token: object,
    ctx: Context,
    *,
    allow_env_token: bool,
) -> dict[str, object]:
    """Insert the rows held under a preview token, in one transaction."""

    def _run() -> dict[str, object]:
        user = _catalog_editor_or_error(ctx, allow_env_token)
        arguments = validate_model_or_error(
            _CommitArguments,
            {"catalog": catalog, "preview_token": preview_token},
            "Catalog import commit failed validation.",
            ctx,
        )
        try:
            result = _CATALOG_IMPORTS[arguments.catalog].commit(arguments.preview_token, user, None)
        except HTTPException as exc:
            raise_http_exception_as_mcp_error(
                exc,
                ctx,
                default_code="catalog_import_commit_failed",
                default_message="Catalog import commit failed.",
                default_recoverability="fatal",
                recoverability_by_code={
                    **_IMPORT_RECOVERABILITY,
                    "catalog_option_cascade_running": _unfinished_rename_recoverability(exc),
                },
            )
        return {"catalog": arguments.catalog, **result.model_dump(mode="json")}

    return await asyncio.to_thread(_run)
