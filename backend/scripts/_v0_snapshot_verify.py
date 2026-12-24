"""Verify a V0 project snapshot against the dump rows and the bytes on disk.

Verification reads only the snapshot folder and the dump-derived rows; it
never calls V0. Every check re-reads what was written (JSON files, file
bytes and their SHA-256) instead of trusting counters kept during the run,
so a snapshot that was interrupted, hand-edited or partially synced fails
here. An item that could not be captured passes only if a failure with a
reason is recorded for it in the manifest.
"""

from __future__ import annotations

import json

from scripts._v0_dump import SECRET_COLUMNS, Row
from scripts._v0_project_rows import SNAPSHOT_TABLES
from scripts._v0_snapshot_files import (
    BucketFileKind,
    BucketIndexEntry,
    ProjectManifest,
    SnapshotPaths,
    VerificationCheck,
    file_matches,
    find_attachments,
    load_attachment_index,
    load_bucket_index,
)

BUCKET_SOURCES: tuple[tuple[str, BucketFileKind, BucketFileKind], ...] = (
    ("material_datasheets", BucketFileKind.DATASHEET, BucketFileKind.DATASHEET_THUMBNAIL),
    ("material_photos", BucketFileKind.PHOTO, BucketFileKind.PHOTO_THUMBNAIL),
)
COMPUTED_SOURCES: tuple[tuple[str, str], ...] = (
    ("assembly_thermal_resistance", "assemblies"),
    ("aperture_u_value", "apertures"),
)


def bucket_key(kind: BucketFileKind, row_id: object) -> str:
    return f"{kind.value}_{row_id}"


def _failed_items(manifest: ProjectManifest) -> set[str]:
    return {failure.item for failure in manifest.failures}


def _summarize(name: str, problems: list[str], total: int) -> VerificationCheck:
    if problems:
        shown = "; ".join(problems[:5]) + (f"; … {len(problems) - 5} more" if len(problems) > 5 else "")
        return VerificationCheck(name=name, passed=False, detail=f"{len(problems)} of {total} unaccounted: {shown}")
    return VerificationCheck(name=name, passed=True, detail=f"{total} accounted for")


def check_v0_rows(paths: SnapshotPaths, rows: dict[str, list[Row]]) -> VerificationCheck:
    problems: list[str] = []
    for table in SNAPSHOT_TABLES:
        path = paths.v0 / f"{table}.json"
        if not path.is_file():
            problems.append(f"{table}: file missing")
            continue
        written = json.loads(path.read_text())
        if not isinstance(written, list) or len(written) != len(rows[table]):
            problems.append(f"{table}: {len(written) if isinstance(written, list) else '?'} != {len(rows[table])}")
        elif any(isinstance(row, dict) and SECRET_COLUMNS & set(row) for row in written):
            problems.append(f"{table}: holds a secret column")
    return _summarize("v0_row_counts", problems, len(SNAPSHOT_TABLES))


def check_airtable_tables(paths: SnapshotPaths, manifest: ProjectManifest, mapped: int) -> VerificationCheck:
    problems: list[str] = []
    if len(manifest.airtable_tables) != mapped:
        problems.append(f"manifest lists {len(manifest.airtable_tables)} tables, map has {mapped}")
    for state in manifest.airtable_tables:
        if state.status == "fetched":
            path = paths.table_records(state.table_key)
            records = json.loads(path.read_bytes()) if path.is_file() else None
            if not isinstance(records, list) or len(records) != state.record_count:
                problems.append(f"{state.table_key}: records file missing or count changed")
        elif state.status == "failed":
            if state.http_status is None and not state.error:
                problems.append(f"{state.table_key}: failed without status or reason")
        elif state.status != "skipped" or not state.error:
            problems.append(f"{state.table_key}: status {state.status}")
    return _summarize("airtable_tables", problems, mapped)


def fetched_attachment_ids(paths: SnapshotPaths, manifest: ProjectManifest) -> dict[str, int | None]:
    """Unique attachment id → declared size, across every fetched records file."""
    found: dict[str, int | None] = {}
    for state in manifest.airtable_tables:
        path = paths.table_records(state.table_key)
        if state.status == "fetched" and path.is_file():
            for ref in find_attachments(json.loads(path.read_bytes())):
                found.setdefault(ref.attachment_id, ref.size)
    return found


def check_attachments(paths: SnapshotPaths, manifest: ProjectManifest) -> VerificationCheck:
    index = load_attachment_index(paths)
    failed = _failed_items(manifest)
    problems: list[str] = []
    expected = fetched_attachment_ids(paths, manifest)
    for attachment_id, declared in expected.items():
        if f"attachment:{attachment_id}" in failed:
            continue
        entry = index.get(attachment_id)
        if entry is None:
            problems.append(f"{attachment_id}: not on disk")
        elif not file_matches(paths.attachments, entry.file, entry.size, entry.sha256):
            problems.append(f"{attachment_id}: bytes do not match the index")
        elif declared is not None and declared != entry.size:
            problems.append(f"{attachment_id}: {entry.size} bytes, records declare {declared}")
    return _summarize("airtable_attachments", problems, len(expected))


def check_bucket(paths: SnapshotPaths, manifest: ProjectManifest, rows: dict[str, list[Row]]) -> VerificationCheck:
    index: dict[str, BucketIndexEntry] = load_bucket_index(paths)
    failed = _failed_items(manifest)
    problems: list[str] = []
    total = 0
    for table, full_kind, thumb_kind in BUCKET_SOURCES:
        for row in rows[table]:
            for kind in (full_kind, thumb_kind):
                total += 1
                key = bucket_key(kind, row["id"])
                entry = index.get(key)
                if f"bucket:{key}" in failed:
                    continue
                if entry is None or not file_matches(paths.bucket, entry.file, entry.size, entry.sha256):
                    problems.append(f"{key}: not on disk or bytes changed")
    return _summarize("bucket_files", problems, total)


def check_computed(paths: SnapshotPaths, manifest: ProjectManifest, rows: dict[str, list[Row]]) -> VerificationCheck:
    failed = _failed_items(manifest)
    problems: list[str] = []
    total = 0
    for kind, table in COMPUTED_SOURCES:
        for row in rows[table]:
            total += 1
            row_id = row["id"]
            assert isinstance(row_id, int)
            path = paths.computed_file(kind, row_id)
            if f"computed:{kind}:{row_id}" in failed:
                continue
            if not path.is_file():
                problems.append(f"{kind}:{row_id}: no response")
                continue
            try:
                json.loads(path.read_bytes())
            except ValueError:
                problems.append(f"{kind}:{row_id}: response is not JSON")
    return _summarize("computed_values", problems, total)


def verify_snapshot(
    paths: SnapshotPaths, manifest: ProjectManifest, rows: dict[str, list[Row]], *, full: bool
) -> list[VerificationCheck]:
    """Run every check that applies to the stage reached; ``full`` adds the byte-level checks."""
    checks = [check_v0_rows(paths, rows)]
    if manifest.airtable == "linked":
        checks.append(check_airtable_tables(paths, manifest, len(rows["airtable_tables"])))
        if full:
            checks.append(check_attachments(paths, manifest))
    if full:
        checks.append(check_bucket(paths, manifest, rows))
        checks.append(check_computed(paths, manifest, rows))
    return checks
