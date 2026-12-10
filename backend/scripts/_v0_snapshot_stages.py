"""The capture steps of a V0 project snapshot.

Two stages exist because Airtable attachment URLs expire within hours while
the size guard needs every project's declared attachment bytes before any
bulk download:

- ``records``: V0 rows from the dump plus every mapped Airtable table's raw
  records. No file downloads.
- ``full``: adds bucket datasheets, V0's computed values, and attachment
  bytes. A table whose attachments are not all on disk is re-fetched for
  fresh URLs and its files are downloaded immediately, in the same pass;
  saved URLs are never reused.

Every step skips work whose output is already on disk and verified, so a
rerun resumes rather than repeats.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from scripts._v0_dump import Row
from scripts._v0_http import FileDownloader, PoliteV0Client, RouteNotAllowed
from scripts._v0_project_rows import SNAPSHOT_TABLES
from scripts._v0_snapshot_files import (
    AirtableTableState,
    AttachmentIndexEntry,
    AttachmentRef,
    AttachmentReference,
    BucketIndexEntry,
    Failure,
    ProjectManifest,
    SnapshotPaths,
    file_matches,
    find_attachments,
    load_attachment_index,
    load_bucket_index,
    records_shape_error,
    safe_filename,
    save_attachment_index,
    save_bucket_index,
    save_manifest,
    utc_now,
    write_bytes_atomic,
    write_json_atomic,
)
from scripts._v0_snapshot_verify import BUCKET_SOURCES, COMPUTED_SOURCES, bucket_key


@dataclass
class StageContext:
    paths: SnapshotPaths
    manifest: ProjectManifest
    rows: dict[str, list[Row]]
    client: PoliteV0Client
    downloader: FileDownloader
    max_file_bytes: int
    force: bool

    def fail(self, stage: str, item: str, reason: str, http_status: int | None = None) -> None:
        self.manifest.failures.append(Failure(stage=stage, item=item, reason=reason, http_status=http_status))

    def checkpoint(self) -> None:
        save_manifest(self.paths, self.manifest)


def write_v0_rows(ctx: StageContext) -> None:
    for table in SNAPSHOT_TABLES:
        write_json_atomic(ctx.paths.v0 / f"{table}.json", ctx.rows[table])
    ctx.manifest.v0_row_counts = {table: len(ctx.rows[table]) for table in SNAPSHOT_TABLES}
    ctx.checkpoint()


def _url_basename(url: str) -> str:
    return unquote(PurePosixPath(urlsplit(url).path).name) or "file"


def capture_bucket(ctx: StageContext) -> None:
    index = load_bucket_index(ctx.paths)
    for table, full_kind, thumb_kind in BUCKET_SOURCES:
        for row in ctx.rows[table]:
            for kind, column in ((full_kind, "full_size_url"), (thumb_kind, "thumbnail_url")):
                key = bucket_key(kind, row["id"])
                entry = index.get(key)
                if entry and file_matches(ctx.paths.bucket, entry.file, entry.size, entry.sha256):
                    continue
                url = row[column]
                if not isinstance(url, str) or not url:
                    ctx.fail("bucket", f"bucket:{key}", f"V0 row has no {column}")
                    continue
                name = f"{key}__{safe_filename(_url_basename(url))}"
                ctx.paths.bucket.mkdir(parents=True, exist_ok=True)
                result = ctx.downloader.download(url, ctx.paths.bucket / name)
                if not result.ok:
                    ctx.fail("bucket", f"bucket:{key}", result.error or "download failed", result.status)
                    continue
                v0_hash, segment_id, row_id = row.get("content_hash"), row["segment_id"], row["id"]
                assert isinstance(segment_id, int) and isinstance(row_id, int)
                index[key] = BucketIndexEntry(
                    file=name,
                    kind=kind,
                    v0_row_id=row_id,
                    segment_id=segment_id,
                    source_url=url,
                    size=result.size,
                    sha256=result.sha256,
                    md5=result.md5,
                    v0_content_hash=v0_hash if isinstance(v0_hash, str) else None,
                    downloaded_at=utc_now(),
                )
                save_bucket_index(ctx.paths, index)
    ctx.manifest.bucket_files_on_disk = len(index)
    ctx.manifest.bucket_bytes_on_disk = sum(entry.size for entry in index.values())
    ctx.checkpoint()


def capture_computed(ctx: StageContext) -> None:
    for kind, table in COMPUTED_SOURCES:
        param = "assembly_id" if table == "assemblies" else "aperture_id"
        for row in ctx.rows[table]:
            row_id = row["id"]
            assert isinstance(row_id, int)
            path = ctx.paths.computed_file(kind, row_id)
            if path.is_file():
                continue
            result = ctx.client.get(kind, **{param: row_id})
            if not result.ok or result.body is None:
                ctx.fail("computed", f"computed:{kind}:{row_id}", result.error or "request failed", result.status)
                continue
            try:
                json.loads(result.body)
            except ValueError:
                ctx.fail("computed", f"computed:{kind}:{row_id}", "response is not JSON", result.status)
                continue
            write_bytes_atomic(path, result.body)
        files = list(ctx.paths.computed.glob(f"{kind}_*.json")) if ctx.paths.computed.is_dir() else []
        ctx.manifest.computed_responses[kind] = len(files)
        ctx.checkpoint()


# --------------------------------------------------------------------------- airtable


def _table_states(ctx: StageContext) -> list[tuple[AirtableTableState, bool]]:
    """Pair each mapped table with its saved state; the bool marks a duplicate key V0 cannot serve twice."""
    saved = {state.v0_table_row_id: state for state in ctx.manifest.airtable_tables}
    seen: set[str] = set()
    pairs: list[tuple[AirtableTableState, bool]] = []
    for row in sorted(ctx.rows["airtable_tables"], key=lambda r: (str(r["name"]), int(str(r["id"])))):
        row_id, key = row["id"], row["name"]
        assert isinstance(row_id, int) and isinstance(key, str)
        state = saved.get(row_id) or AirtableTableState(table_key=key, v0_table_row_id=row_id)
        duplicate = key.upper() in seen
        seen.add(key.upper())
        pairs.append((state, duplicate))
    ctx.manifest.airtable_tables = [state for state, _ in pairs]
    return pairs


def _attachments_complete(ctx: StageContext, refs: list[AttachmentRef], index: dict[str, AttachmentIndexEntry]) -> bool:
    for ref in refs:
        entry = index.get(ref.attachment_id)
        if entry is None or not file_matches(ctx.paths.attachments, entry.file, entry.size, entry.sha256):
            return False
    return True


def _fetch_table(ctx: StageContext, state: AirtableTableState) -> list[AttachmentRef] | None:
    bt_number = ctx.manifest.bt_number
    state.fetched_at = utc_now()
    try:
        result = ctx.client.get("airtable_table_records", bt_number=bt_number, table_key=state.table_key)
    except RouteNotAllowed as exc:
        state.status, state.http_status, state.error = "skipped", None, f"refused by allowlist: {exc}"
        ctx.fail("airtable_records", f"table:{state.table_key}", state.error)
        return None
    state.http_status = result.status
    records: object = None
    error = result.error
    if result.ok and result.body is not None:
        try:
            records = json.loads(result.body)
            error = records_shape_error(records)
        except ValueError:
            error = "response is not JSON"
    if error or result.body is None or not isinstance(records, list):
        state.status, state.error = "failed", error or "request failed"
        ctx.fail("airtable_records", f"table:{state.table_key}", state.error, result.status)
        return None
    write_bytes_atomic(ctx.paths.table_records(state.table_key), result.body)
    refs = find_attachments(records)
    unique = {ref.attachment_id: ref for ref in refs}
    state.status, state.error = "fetched", None
    state.record_count = len(records)
    state.attachment_refs = len(refs)
    state.unique_attachments = len(unique)
    state.declared_attachment_bytes = sum(ref.size or 0 for ref in unique.values())
    return refs


def _download_attachments(
    ctx: StageContext, table_key: str, refs: list[AttachmentRef], index: dict[str, AttachmentIndexEntry]
) -> None:
    for ref in refs:
        entry = index.get(ref.attachment_id)
        if entry and file_matches(ctx.paths.attachments, entry.file, entry.size, entry.sha256):
            continue
        item = f"attachment:{ref.attachment_id}"
        where = f"table {table_key}, record {ref.record_id}, field {ref.field_name}"
        if ref.size is not None and ref.size > ctx.max_file_bytes:
            ctx.fail("airtable_attachment", item, f"declared {ref.size} bytes exceeds the per-file limit ({where})")
            continue
        name = f"{ref.attachment_id}__{safe_filename(ref.filename)}"
        ctx.paths.attachments.mkdir(parents=True, exist_ok=True)
        dest = ctx.paths.attachments / name
        result = ctx.downloader.download(ref.url, dest)
        if not result.ok:
            ctx.fail("airtable_attachment", item, f"{result.error} ({where})", result.status)
            continue
        if ref.size is not None and result.size != ref.size:
            dest.unlink(missing_ok=True)
            ctx.fail("airtable_attachment", item, f"got {result.size} bytes, record declares {ref.size} ({where})")
            continue
        index[ref.attachment_id] = AttachmentIndexEntry(
            attachment_id=ref.attachment_id,
            file=name,
            original_filename=ref.filename,
            mime_type=ref.mime_type,
            declared_size=ref.size,
            size=result.size,
            sha256=result.sha256,
            downloaded_at=utc_now(),
        )
    save_attachment_index(ctx.paths, index)


def capture_airtable(ctx: StageContext, *, download: bool) -> None:
    index = load_attachment_index(ctx.paths)
    for state, duplicate in _table_states(ctx):
        if duplicate:
            state.status, state.error = "skipped", "duplicate table key in the V0 map; V0 serves only one of them"
            ctx.fail("airtable_records", f"table:{state.table_key}#{state.v0_table_row_id}", state.error)
            continue
        path = ctx.paths.table_records(state.table_key)
        if state.status == "fetched" and path.is_file() and not ctx.force:
            if not download:
                continue
            if _attachments_complete(ctx, find_attachments(json.loads(path.read_bytes())), index):
                continue
        refs = _fetch_table(ctx, state)
        if refs is not None and download:
            _download_attachments(ctx, state.table_key, refs, index)
        ctx.checkpoint()
    _rebuild_references(ctx, index)
    ctx.checkpoint()


def _rebuild_references(ctx: StageContext, index: dict[str, AttachmentIndexEntry]) -> None:
    """Recompute every attachment's (table, record, field) references and the declared totals from disk."""
    declared: dict[str, int] = {}
    for entry in index.values():
        entry.references = []
    for state in ctx.manifest.airtable_tables:
        path = ctx.paths.table_records(state.table_key)
        if state.status != "fetched" or not path.is_file():
            continue
        for ref in find_attachments(json.loads(path.read_bytes())):
            declared.setdefault(ref.attachment_id, ref.size or 0)
            if entry := index.get(ref.attachment_id):
                link = AttachmentReference(
                    table_key=state.table_key, record_id=ref.record_id, field_name=ref.field_name
                )
                if link not in entry.references:
                    entry.references.append(link)
    if index:
        save_attachment_index(ctx.paths, index)
    ctx.manifest.declared_attachment_count = len(declared)
    ctx.manifest.declared_attachment_bytes = sum(declared.values())
    ctx.manifest.largest_declared_attachment_bytes = max(declared.values(), default=0)
    ctx.manifest.attachments_on_disk = len(index)
    ctx.manifest.attachment_bytes_on_disk = sum(entry.size for entry in index.values())
