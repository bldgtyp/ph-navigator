"""Upload-time extraction job + `/model_data` artifact serving (D-13/D-15/D-16).

One parse does both jobs: the link-step background task parses the HBJSON
once, writes the geometry-summary columns, and persists the full
`CombinedModelData` JSON to R2 gzip'd under a derived key. `/model_data`
streams that artifact, which browsers keep and recheck by ETag — there is
no per-request parse and no in-process model cache (US-VIEW-7 crit. 9 as
amended by D-15, and by issue #146: a stored artifact can be rebuilt).

Error taxonomy (D-16): `ModelParseError` is permanent for the parser that
raised it (`extraction_status` flips to 'failed', Retry is hidden, and the
parser versions are recorded). A failure recorded under other parser versions
is stale: it reads as 'pending' and the next `/model_data` read parses the
file again. `ModelReadError`, for a model that parsed but could not be read,
is permanent for the caller too, but its row stays 'pending' so that a fix to
our own code reaches the file. Storage/network failures are transient (status
stays 'pending' so the self-healing read path retries later).
"""

from __future__ import annotations

import gzip
import hashlib
import json
from collections.abc import Mapping
from typing import Any
from uuid import UUID

import structlog
from fastapi import HTTPException, Response
from starlette import status

from database import connection, transaction
from features.assets.service import AssetStorage
from features.model_viewer import repository
from features.model_viewer.extraction import (
    PARSER_VERSION,
    ModelParseError,
    ModelReadError,
    extract_geometry_summary,
    extract_model_data,
    parse_hb_model,
)
from features.projects.access import ProjectAccess
from features.shared.errors import api_error

log = structlog.get_logger(__name__)

# Not `immutable`: a rebuilt artifact keeps its URL, so browsers recheck it by ETag.
_CACHE_CONTROL = "private, no-cache"

# The stored artifact's name, and the names before it, newest first. When an
# extraction fix has to reach files that are already extracted, raise the
# version and add the old name to the tuple: each file is then rebuilt on its
# next read. Keep the older names, as a file may not have been read in between.
# v2 (#146): every ventilation and hot water system, not one per display name.
# v3 (#142): context shading stored as a ShadeMesh.
_ARTIFACT_NAME = "model_data.v3.json.gz"
PREVIOUS_ARTIFACT_NAMES = ("model_data.v2.json.gz", "model_data.json.gz")


def model_data_object_key(asset_id: str) -> str:
    """Derived-artifact key convention (D-15) — NOT a `project_assets` row."""
    return f"derived/{asset_id}/{_ARTIFACT_NAME}"


def is_current_failure(row: Mapping[str, Any]) -> bool:
    """A 'failed' row whose failure this backend's parser produced. Older failures get retried."""
    return row["extraction_status"] == "failed" and row.get("extraction_parser_version") == PARSER_VERSION


def run_extraction_job(storage: AssetStorage, project_id: UUID, file_id: UUID) -> None:
    """Background task scheduled by the link step (D-13).

    Only 'pending' rows and stale failures are processed: a restored
    soft-deleted file keeps its earlier success, and a failure this parser
    produced (same bytes, same outcome). Transient
    failures leave the row 'pending' — the self-healing `/model_data`
    path is the retry.
    """
    with connection() as conn:
        target = repository.get_extraction_target(conn, project_id, file_id)
    if target is None or target["extraction_status"] == "success" or is_current_failure(target):
        return
    try:
        _extract_and_persist(storage, project_id, file_id, target["asset_id"], target["object_key"])
    except (ModelParseError, ModelReadError):
        pass  # Already logged; /model_data reports it (D-16).
    except Exception as exc:
        log.warning("model_viewer.extraction.transient_failure", file_id=str(file_id), error=str(exc))


def serve_model_data(
    file_id: UUID,
    access: ProjectAccess,
    storage: AssetStorage,
    if_none_match: str | None = None,
) -> Response:
    """Stream the precomputed artifact, revalidated by ETag (D-15).

    Self-healing: a missing/unreadable artifact on a non-failed row is
    re-extracted synchronously, persisted, and served — this also covers
    rows the background job never reached (e.g. MCP-created links) and
    artifacts stored before `_ARTIFACT_NAME` last changed.
    """
    artifact = _load_artifact(file_id, access, storage)
    etag = f'"{hashlib.sha256(artifact).hexdigest()[:32]}"'
    headers = {"Cache-Control": _CACHE_CONTROL, "ETag": etag, "Content-Encoding": "gzip"}
    if if_none_match is not None and if_none_match.removeprefix("W/") == etag:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(content=artifact, media_type="application/json", headers=headers)


def read_model_data_payload(file_id: UUID, access: ProjectAccess, storage: AssetStorage) -> dict[str, Any]:
    """The artifact as a parsed dict, for callers that aren't HTTP streaming.

    The JSON is returned as-is (already schema-shaped when it was
    written) — re-validating thousands of faces per request would
    re-introduce the per-request parse cost D-15 removed.
    """
    return dict(json.loads(gzip.decompress(_load_artifact(file_id, access, storage))))


def read_model_data_subset(file_id: UUID, access: ProjectAccess, storage: AssetStorage, key: str) -> list[Any]:
    """One section of the artifact, for the per-feature MCP-facing routes."""
    return list(read_model_data_payload(file_id, access, storage)[key])


def _load_artifact(file_id: UUID, access: ProjectAccess, storage: AssetStorage) -> bytes:
    with connection() as conn:
        target = repository.get_extraction_target(conn, access.project_id, file_id)
    if target is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "hbjson_file_not_found", "HBJSON file not found.")
    if is_current_failure(target):
        raise _permanent_error(target["extraction_error"])

    previous: bytes | None = None
    opened_before = target["extraction_status"] == "success"
    if opened_before:
        try:
            return storage.get_object(model_data_object_key(target["asset_id"]))
        except Exception as exc:
            log.warning("model_viewer.model_data.artifact_missing", file_id=str(file_id), error=str(exc))
        previous = _previous_artifact(storage, target["asset_id"])

    try:
        return _extract_and_persist(
            storage,
            access.project_id,
            file_id,
            target["asset_id"],
            target["object_key"],
            record_failure=not opened_before,
        )
    except Exception as exc:
        if previous is not None:
            # The next read tries the rebuild again.
            log.warning("model_viewer.model_data.rebuild_failed", file_id=str(file_id), error=str(exc))
            return previous
        if isinstance(exc, (ModelParseError, ModelReadError)):
            raise _permanent_error(str(exc)) from exc
        if isinstance(exc, HTTPException):
            raise
        log.warning("model_viewer.model_data.transient_failure", file_id=str(file_id), error=str(exc))
        raise api_error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "model_data_unavailable",
            "Model data is temporarily unavailable. Try again.",
            {"kind": "transient"},
        ) from exc


def _previous_artifact(storage: AssetStorage, asset_id: str) -> bytes | None:
    for name in PREVIOUS_ARTIFACT_NAMES:
        try:
            return storage.get_object(f"derived/{asset_id}/{name}")
        except Exception as exc:
            log.info("model_viewer.model_data.previous_artifact_missing", asset_id=asset_id, name=name, error=str(exc))
    return None


def _extract_and_persist(
    storage: AssetStorage,
    project_id: UUID,
    file_id: UUID,
    asset_id: str,
    object_key: str,
    *,
    record_failure: bool = True,
) -> bytes:
    """The single extraction pass (D-15): summary columns + R2 artifact.

    Raises `ModelParseError` after marking the row 'failed' (permanent).
    `record_failure` is off for a file that opened before: its older artifact
    may still be readable later. Any other error between reading the file and
    storing the artifact comes from its content: `ModelReadError`, which leaves
    the row untouched. Whatever else is raised is a transient storage,
    database or server resource error, and leaves the row untouched too.
    """
    raw = storage.get_object(object_key)
    try:
        try:
            hbjson = json.loads(raw)
        except ValueError as exc:
            raise ModelParseError(f"Invalid JSON: {exc}") from exc
        model = parse_hb_model(hbjson)
        data = extract_model_data(model)
        summary = extract_geometry_summary(model)
        # by_alias keeps V1's wire names (`properties.ph._v_sup` etc.);
        # mtime=0 keeps the gzip bytes — and therefore the ETag — deterministic.
        payload = json.dumps(data.model_dump(mode="json", by_alias=True), separators=(",", ":"))
        artifact = gzip.compress(payload.encode(), mtime=0)
    except ModelParseError as exc:
        if record_failure:
            with transaction() as conn:
                repository.set_extraction_failed(
                    conn, project_id, file_id, error=str(exc), parser_version=PARSER_VERSION
                )
        log.warning("model_viewer.extraction.parse_failed", file_id=str(file_id), error=str(exc))
        raise
    except (MemoryError, OSError):
        raise  # The server's fault, not the file's.
    except Exception as exc:
        log.exception("model_viewer.extraction.read_failed", file_id=str(file_id))
        raise ModelReadError(f"The model data could not be read: {type(exc).__name__}: {exc}") from exc

    storage.put_object(model_data_object_key(asset_id), artifact, "application/json")
    with transaction() as conn:
        repository.set_extraction_success(
            conn,
            project_id,
            file_id,
            volume_m3=summary.volume_m3,
            envelope_area_m2=summary.envelope_area_m2,
            floor_area_m2=summary.floor_area_m2,
        )
    log.info(
        "model_viewer.extraction.succeeded",
        file_id=str(file_id),
        faces=data.load_summary.faces_extracted,
        spaces=data.load_summary.spaces_extracted,
        air_boundaries_skipped=data.load_summary.air_boundaries_skipped,
    )
    return artifact


def _permanent_error(message: str | None) -> HTTPException:
    return api_error(
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        "model_data_extraction_failed",
        message or "This HBJSON file could not be parsed.",
        {"kind": "permanent"},
    )
