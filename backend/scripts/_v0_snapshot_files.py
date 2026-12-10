"""On-disk layout, manifest and index models for a V0 project snapshot.

A snapshot is immutable once its manifest says ``complete``. Until then every
file is written atomically (temp file + rename) and is trusted on a rerun
only if its recorded size and SHA-256 still match the bytes on disk, which is
what makes an interrupted run safe to resume.

Airtable attachments are found structurally because V0 exposes no base
schema: a field whose value is a list of objects carrying ``id``, ``url`` and
``filename`` is an attachment field (lookup fields repeat the same objects,
so bytes are stored once per attachment id and every reference is indexed).
The ``thumbnails`` renditions inside those objects are never followed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal, cast

from pydantic import BaseModel, Field

MANIFEST_SCHEMA_VERSION = 1


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_json_atomic(path: Path, data: object) -> None:
    write_bytes_atomic(path, (json.dumps(data, indent=2, ensure_ascii=False, sort_keys=False) + "\n").encode())


def safe_filename(name: str, max_length: int = 120) -> str:
    """Reduce an arbitrary filename to a portable one, keeping the extension."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._") or "file"
    if len(cleaned) <= max_length:
        return cleaned
    stem, dot, ext = cleaned.rpartition(".")
    if dot and 0 < len(ext) <= 10:
        return stem[: max_length - len(ext) - 1] + "." + ext
    return cleaned[:max_length]


# --------------------------------------------------------------------------- attachments


@dataclass(frozen=True)
class AttachmentRef:
    attachment_id: str
    record_id: str
    field_name: str
    url: str
    filename: str
    size: int | None
    mime_type: str | None


def as_json_object(value: object) -> dict[str, object] | None:
    """Narrow a decoded JSON value to an object; JSON object keys are always strings."""
    return cast("dict[str, object]", value) if isinstance(value, dict) else None


def _is_attachment(value: object) -> bool:
    item = as_json_object(value)
    return item is not None and all(isinstance(item.get(key), str) for key in ("id", "url", "filename"))


def find_attachments(records: object) -> list[AttachmentRef]:
    """Return every attachment object in a raw Airtable records list, in record order."""
    refs: list[AttachmentRef] = []
    if not isinstance(records, list):
        return refs
    for raw_record in records:
        if (record := as_json_object(raw_record)) is None:
            continue
        record_id, fields = record.get("id"), as_json_object(record.get("fields"))
        if not isinstance(record_id, str) or fields is None:
            continue
        for field_name, value in fields.items():
            if not (isinstance(value, list) and value and all(_is_attachment(item) for item in value)):
                continue
            for raw_item in value:
                item = as_json_object(raw_item)
                assert item is not None
                size, mime = item.get("size"), item.get("type")
                refs.append(
                    AttachmentRef(
                        attachment_id=str(item["id"]),
                        record_id=record_id,
                        field_name=str(field_name),
                        url=str(item["url"]),
                        filename=str(item["filename"]),
                        size=size if isinstance(size, int) else None,
                        mime_type=mime if isinstance(mime, str) else None,
                    )
                )
    return refs


def records_shape_error(records: object) -> str | None:
    if not isinstance(records, list):
        return "response is not a JSON list"
    for raw_record in records:
        record = as_json_object(raw_record)
        if record is None or not isinstance(record.get("id"), str) or as_json_object(record.get("fields")) is None:
            return "response list holds an item that is not an Airtable record"
    return None


class AttachmentReference(BaseModel):
    table_key: str
    record_id: str
    field_name: str


class AttachmentIndexEntry(BaseModel):
    attachment_id: str
    file: str
    original_filename: str
    mime_type: str | None
    declared_size: int | None
    size: int
    sha256: str
    downloaded_at: str
    references: list[AttachmentReference] = Field(default_factory=list)


class BucketFileKind(StrEnum):
    DATASHEET = "datasheet"
    DATASHEET_THUMBNAIL = "datasheet_thumbnail"
    PHOTO = "photo"
    PHOTO_THUMBNAIL = "photo_thumbnail"


class BucketIndexEntry(BaseModel):
    file: str
    kind: BucketFileKind
    v0_row_id: int
    segment_id: int
    source_url: str
    size: int
    sha256: str
    md5: str
    v0_content_hash: str | None
    downloaded_at: str


def file_matches(root: Path, relative: str, size: int, sha256: str) -> bool:
    path = root / relative
    return path.is_file() and path.stat().st_size == size and sha256_file(path) == sha256


# --------------------------------------------------------------------------- manifest


class SnapshotStatus(StrEnum):
    INCOMPLETE = "incomplete"
    RECORDS_ONLY = "records_only"
    VERIFIED_WITH_FAILURES = "verified_with_failures"
    COMPLETE = "complete"


class Failure(BaseModel):
    stage: str
    item: str
    reason: str
    http_status: int | None = None


class AirtableTableState(BaseModel):
    table_key: str
    v0_table_row_id: int
    status: Literal["pending", "fetched", "failed", "skipped"] = "pending"
    http_status: int | None = None
    record_count: int | None = None
    attachment_refs: int | None = None
    unique_attachments: int | None = None
    declared_attachment_bytes: int | None = None
    fetched_at: str | None = None
    error: str | None = None


class VerificationCheck(BaseModel):
    name: str
    passed: bool
    detail: str


class SourceDump(BaseModel):
    filename: str
    sha256: str
    alembic_version: str | None


class ProjectManifest(BaseModel):
    schema_version: int = MANIFEST_SCHEMA_VERSION
    bt_number: str
    v0_project_id: int
    status: SnapshotStatus = SnapshotStatus.INCOMPLETE
    stage_completed: str | None = None
    first_extracted_at: str
    last_run_at: str
    source_dump: SourceDump
    airtable: Literal["linked", "not_linked"]
    v0_row_counts: dict[str, int] = Field(default_factory=dict)
    airtable_tables: list[AirtableTableState] = Field(default_factory=list)
    declared_attachment_count: int = 0
    declared_attachment_bytes: int = 0
    largest_declared_attachment_bytes: int = 0
    attachments_on_disk: int = 0
    attachment_bytes_on_disk: int = 0
    bucket_files_on_disk: int = 0
    bucket_bytes_on_disk: int = 0
    computed_responses: dict[str, int] = Field(default_factory=dict)
    failures: list[Failure] = Field(default_factory=list)
    verification: list[VerificationCheck] = Field(default_factory=list)


@dataclass(frozen=True)
class SnapshotPaths:
    root: Path

    @property
    def manifest(self) -> Path:
        return self.root / "manifest.json"

    @property
    def v0(self) -> Path:
        return self.root / "v0"

    @property
    def computed(self) -> Path:
        return self.root / "v0_computed"

    @property
    def bucket(self) -> Path:
        return self.root / "bucket"

    @property
    def bucket_index(self) -> Path:
        return self.bucket / "index.json"

    @property
    def airtable(self) -> Path:
        return self.root / "airtable"

    @property
    def attachments(self) -> Path:
        return self.airtable / "attachments"

    @property
    def attachment_index(self) -> Path:
        return self.attachments / "index.json"

    def table_records(self, table_key: str) -> Path:
        return self.airtable / f"{safe_filename(table_key)}.json"

    def computed_file(self, kind: str, row_id: int) -> Path:
        return self.computed / f"{kind}_{row_id}.json"


def load_attachment_index(paths: SnapshotPaths) -> dict[str, AttachmentIndexEntry]:
    if not paths.attachment_index.is_file():
        return {}
    raw = json.loads(paths.attachment_index.read_text())
    return {key: AttachmentIndexEntry.model_validate(value) for key, value in raw.items()}


def save_attachment_index(paths: SnapshotPaths, index: dict[str, AttachmentIndexEntry]) -> None:
    write_json_atomic(paths.attachment_index, {key: index[key].model_dump(mode="json") for key in sorted(index)})


def load_bucket_index(paths: SnapshotPaths) -> dict[str, BucketIndexEntry]:
    if not paths.bucket_index.is_file():
        return {}
    raw = json.loads(paths.bucket_index.read_text())
    return {key: BucketIndexEntry.model_validate(value) for key, value in raw.items()}


def save_bucket_index(paths: SnapshotPaths, index: dict[str, BucketIndexEntry]) -> None:
    write_json_atomic(paths.bucket_index, {key: index[key].model_dump(mode="json") for key in sorted(index)})


def load_manifest(paths: SnapshotPaths) -> ProjectManifest | None:
    if not paths.manifest.is_file():
        return None
    return ProjectManifest.model_validate_json(paths.manifest.read_text())


def save_manifest(paths: SnapshotPaths, manifest: ProjectManifest) -> None:
    write_json_atomic(paths.manifest, manifest.model_dump(mode="json"))
