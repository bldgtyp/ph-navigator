"""Asset MCP tools."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

import structlog
from fastapi import BackgroundTasks, HTTPException
from mcp.server.fastmcp import Context
from pydantic import BaseModel, ConfigDict, Field

from features.assets.models import (
    AttachAssetRequest,
    BulkDownloadFilter,
    BulkDownloadRequest,
    BulkUploadIntentRequest,
    DetachAssetRequest,
)
from features.assets.routes import get_asset_service as _route_get_asset_service
from features.mcp.helpers import (
    current_token,
    parse_uuid,
    project_access_or_error,
    require_token_scope_or_error,
    validate_model_or_error,
)
from features.mcp.models import (
    McpAssetUploadCompletionResult,
    McpAssetUploadCompletionsEnvelope,
    McpAssetUploadIntentResult,
    McpAssetUploadIntentsEnvelope,
    McpItemError,
)

__all__ = [
    "MAX_ASSET_COMPLETIONS_PER_CALL",
    "get_asset_service",
    "tool_bulk_attach",
    "tool_bulk_detach",
    "tool_complete_asset_uploads",
    "tool_create_asset_upload_intents",
    "tool_get_asset_url",
    "tool_get_job",
    "tool_list_assets",
    "tool_resolve_asset_urls",
    "tool_start_bulk_download",
]

log = structlog.get_logger(__name__)

# Same cap as the REST bulk upload-intent body (`BulkUploadIntentRequest`).
MAX_ASSET_COMPLETIONS_PER_CALL = 50


class _AssetCompletionBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_ids: list[str] = Field(min_length=1, max_length=MAX_ASSET_COMPLETIONS_PER_CALL)


def _item_error(exc: HTTPException, default_code: str, default_message: str) -> McpItemError:
    detail = exc.detail if isinstance(exc.detail, dict) else {}
    details = detail.get("details", {})
    return McpItemError(
        code=str(detail.get("error_code", default_code)),
        message=str(detail.get("message", default_message)),
        details=details if isinstance(details, dict) else {},
    )


def get_asset_service() -> Any:
    """Return the asset service, preserving the legacy MCP shim patch point."""

    from features.mcp import tools as compat_tools

    compat_factory = getattr(compat_tools, "get_asset_service", None)
    if compat_factory is not None and compat_factory is not get_asset_service:
        return compat_factory()
    return _route_get_asset_service()


def tool_list_assets(
    project_id: str,
    ctx: Context,
    *,
    allow_env_token: bool,
    version_id: str | None = None,
    filter: dict[str, object] | None = None,
) -> dict[str, object]:
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    access = project_access_or_error(token, parsed_project_id, "asset:read", ctx)
    kind = str((filter or {}).get("kind")) if (filter or {}).get("kind") else None
    assets = get_asset_service().list_assets(access, kind=kind)
    return {"assets": [asset.model_dump(mode="json") for asset in assets], "version_id": version_id}


def tool_get_asset_url(project_id: str, asset_id: str, ctx: Context, *, allow_env_token: bool) -> dict[str, object]:
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    access = project_access_or_error(token, parsed_project_id, "asset:read", ctx)
    return get_asset_service().get_asset_urls(access, asset_id).model_dump(mode="json")


def tool_resolve_asset_urls(
    project_id: str,
    asset_ids: list[str],
    ctx: Context,
    *,
    allow_env_token: bool,
) -> dict[str, object]:
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    access = project_access_or_error(token, parsed_project_id, "asset:read", ctx)
    return {"items": [item.model_dump(mode="json") for item in get_asset_service().bulk_urls(access, asset_ids)]}


def tool_start_bulk_download(
    project_id: str,
    ctx: Context,
    *,
    allow_env_token: bool,
    filter: dict[str, object] | None = None,
    filename_pattern: str | None = None,
    include_manifest_csv: bool = True,
) -> dict[str, object]:
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    access = project_access_or_error(token, parsed_project_id, "asset:read", ctx)
    payload = BulkDownloadRequest(
        filter=BulkDownloadFilter.model_validate(filter or {}),
        filename_pattern=filename_pattern or "{table}/{row.name}__{filename}",
        include_manifest_csv=include_manifest_csv,
    )
    return get_asset_service().start_bulk_download(access, payload).model_dump(mode="json")


def tool_get_job(project_id: str, job_id: str, ctx: Context, *, allow_env_token: bool) -> dict[str, object]:
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    access = project_access_or_error(token, parsed_project_id, "asset:read", ctx)
    return get_asset_service().get_job(access, job_id).model_dump(mode="json")


def tool_bulk_attach(
    project_id: str,
    version_id: str,
    attachments: list[dict[str, object]],
    ctx: Context,
    *,
    allow_env_token: bool,
) -> dict[str, object]:
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    access = project_access_or_error(token, parsed_project_id, "project:write", ctx)
    require_token_scope_or_error(token, parsed_project_id, "asset:write", ctx)
    service = get_asset_service()
    results: list[dict[str, object]] = []
    for index, item in enumerate(attachments):
        try:
            asset_id = str(item["asset_id"])
            # ``asset_id`` is addressed positionally by the service, not a
            # field of the request model (which forbids extras), so drop it
            # before validating the per-item attach payload.
            fields = {key: value for key, value in item.items() if key != "asset_id"}
            payload = AttachAssetRequest.model_validate({**fields, "version_id": version_id})
            results.append({"index": index, "ok": True, "result": service.attach_asset(access, asset_id, payload)})
        except Exception as exc:
            results.append({"index": index, "ok": False, "error": str(exc)})
    return {"items": results, "partial_failure": any(not item["ok"] for item in results)}


def tool_bulk_detach(
    project_id: str,
    version_id: str,
    asset_refs: list[dict[str, object]],
    ctx: Context,
    *,
    allow_env_token: bool,
) -> dict[str, object]:
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    access = project_access_or_error(token, parsed_project_id, "project:write", ctx)
    require_token_scope_or_error(token, parsed_project_id, "asset:write", ctx)
    service = get_asset_service()
    results: list[dict[str, object]] = []
    for index, item in enumerate(asset_refs):
        try:
            asset_id = str(item["asset_id"])
            # See ``tool_bulk_attach``: strip the positional ``asset_id``
            # before validating against the extra-forbidding request model.
            fields = {key: value for key, value in item.items() if key != "asset_id"}
            payload = DetachAssetRequest.model_validate({**fields, "version_id": version_id})
            results.append({"index": index, "ok": True, "result": service.detach_asset(access, asset_id, payload)})
        except Exception as exc:
            results.append({"index": index, "ok": False, "error": str(exc)})
    return {"items": results, "partial_failure": any(not item["ok"] for item in results)}


def tool_create_asset_upload_intents(
    project_id: str,
    items: object,
    ctx: Context,
    *,
    allow_env_token: bool,
) -> McpAssetUploadIntentsEnvelope:
    """Reserve asset rows and signed PUT URLs through the REST upload-intent service.

    Items use the REST bulk upload-intent shape and cap. Unlike the REST bulk
    response, each result carries the asset row, so a content-hash duplicate
    reports the existing asset and its ``upload_status``.
    """
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    access = project_access_or_error(token, parsed_project_id, "asset:write", ctx)
    batch = validate_model_or_error(
        BulkUploadIntentRequest, {"items": items}, "Asset upload intents failed validation.", ctx
    )
    service = get_asset_service()
    results: list[McpAssetUploadIntentResult] = []
    for index, item in enumerate(batch.items):
        try:
            intent = service.create_upload_intent(access, item)
        except HTTPException as exc:
            error = _item_error(exc, "asset_upload_intent_failed", "Upload intent failed.")
            results.append(McpAssetUploadIntentResult(index=index, ok=False, error=error))
            continue
        except Exception as exc:
            # Like REST bulk intent: one item's failure must not abort the batch
            # (earlier items already hold pending rows). The text stays in the log.
            log.warning("mcp.asset_upload_intent_failed", project_id=str(parsed_project_id), error=str(exc))
            error = McpItemError(code="asset_upload_intent_failed", message="Upload intent failed.")
            results.append(McpAssetUploadIntentResult(index=index, ok=False, error=error))
            continue
        results.append(
            McpAssetUploadIntentResult(
                index=index,
                ok=True,
                asset=intent.asset,
                upload_url=intent.upload_url,
                expires_at=intent.expires_at,
                duplicate_of=intent.duplicate_of,
            )
        )
    return McpAssetUploadIntentsEnvelope(items=results, partial_failure=any(not item.ok for item in results))


def tool_complete_asset_uploads(
    project_id: str,
    asset_ids: object,
    ctx: Context,
    *,
    allow_env_token: bool,
) -> McpAssetUploadCompletionsEnvelope:
    """Verify uploaded bytes and mark assets uploaded through the REST completion service.

    Each asset is completed independently; one failure does not fail the
    others. Thumbnails, which REST renders after the response, are rendered
    inline once every item has been completed, and a thumbnail failure never
    changes an item's result.
    """
    parsed_project_id = parse_uuid(project_id, "project_id", ctx)
    token = current_token(ctx, allow_env_token)
    access = project_access_or_error(token, parsed_project_id, "asset:write", ctx)
    batch = validate_model_or_error(
        _AssetCompletionBatch, {"asset_ids": asset_ids}, "Asset upload completion failed validation.", ctx
    )
    service = get_asset_service()
    background_tasks = BackgroundTasks()
    results: list[McpAssetUploadCompletionResult] = []
    for index, asset_id in enumerate(batch.asset_ids):
        try:
            asset = service.complete_upload(access, asset_id, background_tasks)
        except HTTPException as exc:
            error = _item_error(exc, "asset_upload_complete_failed", "Asset upload completion failed.")
            results.append(McpAssetUploadCompletionResult(index=index, asset_id=asset_id, ok=False, error=error))
            continue
        except Exception as exc:
            # Earlier completions are committed and their thumbnails queued, so an
            # unexpected failure (e.g. a DB error on a malformed id) stays per item.
            log.warning("mcp.asset_upload_complete_failed", project_id=str(parsed_project_id), error=str(exc))
            error = McpItemError(code="asset_upload_complete_failed", message="Asset upload completion failed.")
            results.append(McpAssetUploadCompletionResult(index=index, asset_id=asset_id, ok=False, error=error))
            continue
        results.append(McpAssetUploadCompletionResult(index=index, asset_id=asset_id, ok=True, asset=asset))
    for task in background_tasks.tasks:
        run_task = cast(Callable[..., object], task.func)
        try:
            run_task(*task.args, **cast(dict[str, Any], task.kwargs))
        except Exception as exc:  # thumbnails are best-effort, as in the REST background task
            log.warning("mcp.asset_thumbnail_failed", project_id=str(parsed_project_id), error=str(exc))
    return McpAssetUploadCompletionsEnvelope(items=results, partial_failure=any(not item.ok for item in results))
