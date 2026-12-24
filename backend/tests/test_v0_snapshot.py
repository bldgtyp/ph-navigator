"""Pure-logic tests for the legacy V0 snapshot extractor (synthetic data only)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest

from scripts._v0_dump import (
    V0_TABLES,
    DumpIdentity,
    DumpSchemaError,
    DumpTables,
    Row,
    decode_copy_field,
    dump_identity,
    parse_copy_stream,
)
from scripts._v0_http import (
    ALLOWED_ROUTES,
    FileDownloader,
    PoliteV0Client,
    RouteNotAllowed,
    V0Unhealthy,
    assert_template_is_read_only,
    build_v0_path,
    download_host_allowed,
)
from scripts._v0_project_rows import V0Project, owned_total_checks, select_project_rows
from scripts._v0_snapshot_files import (
    AirtableTableState,
    ProjectManifest,
    SnapshotPaths,
    SnapshotStatus,
    SourceDump,
    find_attachments,
    save_manifest,
)
from scripts._v0_snapshot_stages import StageContext, capture_airtable
from scripts._v0_snapshot_verify import check_attachments
from scripts.v0_snapshot import ExtractConfig, GuardError, check_attachment_budget, snapshot_project


def _no_sleep(_: float) -> None:
    return None


# --------------------------------------------------------------------------- dump parsing


def test_decode_copy_field_handles_null_and_escapes() -> None:
    assert decode_copy_field("\\N") is None
    assert decode_copy_field("a\\tb\\nc\\\\d") == "a\tb\nc\\d"
    assert decode_copy_field("\\101\\x42") == "AB"


def test_parse_copy_stream_decodes_types_and_drops_secrets() -> None:
    blocks: list[str] = []
    for table, columns in V0_TABLES.items():
        header = ", ".join(f'"{name}"' if name == "order" else name for name, _ in columns)
        blocks.append(f"COPY public.{table} ({header}) FROM stdin;")
        if table == "users":
            blocks.append("1\tsomeone\t\\N\tHASH-MUST-NOT-SURVIVE")
        if table == "apertures":
            blocks.append("7\tW\\t1\t{610,NULL}\t{}\t3\t2026-01-01 00:00:00+00")
        if table == "aperture_elements":
            blocks.append('1\t1.1\t0\t0\t1\t1\t7\t\\N\t\\N\t\\N\t\\N\t\\N\t{"type": "swing"}\tts')
        blocks.append("\\.")
    tables = parse_copy_stream(line + "\n" for line in blocks)
    assert tables["users"] == [{"id": 1, "username": "someone", "email": None}]
    assert tables["apertures"][0]["name"] == "W\t1"
    assert tables["apertures"][0]["row_heights_mm"] == [610.0, None]
    assert tables["apertures"][0]["column_widths_mm"] == []
    assert tables["aperture_elements"][0]["operation"] == {"type": "swing"}


def test_parse_copy_stream_rejects_a_changed_header() -> None:
    lines = ["COPY public.assemblies (id, name, project_id) FROM stdin;\n", "\\.\n"]
    with pytest.raises(DumpSchemaError, match="does not match"):
        parse_copy_stream(lines)


def test_dump_identity_hashes_the_file_bytes_and_reads_the_alembic_version(tmp_path: Path) -> None:
    dump = tmp_path / "v0.dump"
    dump.write_bytes(b"synthetic dump bytes")
    ident = dump_identity(dump, {"alembic_version": [{"version_num": "abc123"}]})
    assert ident == DumpIdentity("v0.dump", hashlib.sha256(b"synthetic dump bytes").hexdigest(), "abc123")
    assert dump_identity(dump, {}).alembic_version is None


# --------------------------------------------------------------------------- route allowlist


def test_allowlist_renders_only_declared_read_routes() -> None:
    assert build_v0_path("aperture_u_value", aperture_id=12) == "/aperture/get-u-value/12"
    assert build_v0_path("airtable_table_records", bt_number="1234", table_key="ADD ONS") == "/air_table/1234/ADD%20ONS"
    with pytest.raises(RouteNotAllowed):
        build_v0_path("not_listed")
    with pytest.raises(RouteNotAllowed):
        build_v0_path("airtable_table_records", bt_number="1234", table_key="../config")
    with pytest.raises(RouteNotAllowed):
        build_v0_path("assembly_thermal_resistance", assembly_id="1;drop")


def test_forbidden_words_are_checked_against_static_segments() -> None:
    for route in ALLOWED_ROUTES.values():
        assert_template_is_read_only(route.template)
    with pytest.raises(RouteNotAllowed):
        assert_template_is_read_only("/thing/update-thing/{thing_id}")


def test_client_gets_without_redirects_retries_5xx_and_aborts_when_v0_keeps_failing() -> None:
    seen: list[tuple[str, str]] = []
    statuses = iter([503, 200] + [503] * 30)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        return httpx.Response(next(statuses), json={"ok": True})

    client = PoliteV0Client("https://v0.test", transport=httpx.MockTransport(handler), sleep=_no_sleep)
    assert client.get("aperture_u_value", aperture_id=1).ok
    assert {method for method, _ in seen} == {"GET"}
    with pytest.raises(V0Unhealthy):
        for aperture_id in range(2, 10):
            client.get("aperture_u_value", aperture_id=aperture_id)


# --------------------------------------------------------------------------- selection


def _empty_dump() -> DumpTables:
    return {table: [] for table in V0_TABLES}


def test_select_project_rows_follows_fks_and_owned_totals_detect_orphans() -> None:
    dump = _empty_dump()
    dump["projects"] = [{"id": 1, "bt_number": "1", "owner_id": 9, "airtable_base_id": None}]
    dump["users"] = [{"id": 9, "username": "u", "email": None}]
    dump["assemblies"] = [{"id": 10, "project_id": 1}, {"id": 11, "project_id": 2}]
    dump["assembly_layers"] = [{"id": 20, "assembly_id": 10}]
    dump["assembly_layer_segments"] = [{"id": 30, "layer_id": 20, "material_id": "m1"}]
    dump["assembly_materials"] = [{"id": "m1"}, {"id": "m2"}]
    rows = select_project_rows(dump, V0Project(id=1, bt_number="1", owner_id=9, airtable_base_id=None))
    assert [r["id"] for r in rows["assembly_materials"]] == ["m1"]
    assert len(rows["assembly_layer_segments"]) == 1 and rows["airtable_tables"] == []
    mismatched = [c.table for c in owned_total_checks(dump, [rows]) if not c.matches]
    assert mismatched == ["assemblies"]  # the project-2 assembly is an orphan here


# --------------------------------------------------------------------------- attachments + resumability


RECORDS = [
    {
        "id": "recA",
        "fields": {
            "DATASHEET": [
                {
                    "id": "att1",
                    "url": "https://dl.airtable.com/f/a.pdf",
                    "filename": "a b.pdf",
                    "size": 3,
                    "type": "application/pdf",
                    "thumbnails": {"large": {"url": "https://dl.airtable.com/t.png"}},
                }
            ],
            "TAGS": [{"id": "x", "name": "not an attachment"}],
        },
    },
    {
        "id": "recB",
        "fields": {
            "LOOKUP": [{"id": "att1", "url": "https://dl.airtable.com/f/a.pdf", "filename": "a b.pdf", "size": 3}]
        },
    },
]


def test_find_attachments_is_structural_and_ignores_thumbnails() -> None:
    refs = find_attachments(RECORDS)
    assert [(r.record_id, r.field_name, r.attachment_id) for r in refs] == [
        ("recA", "DATASHEET", "att1"),
        ("recB", "LOOKUP", "att1"),
    ]


def _context(tmp_path: Path, calls: list[str]) -> StageContext:
    def v0(request: httpx.Request) -> httpx.Response:
        calls.append(f"v0 {request.url.path}")
        return httpx.Response(200, content=json.dumps(RECORDS).encode())

    def files(request: httpx.Request) -> httpx.Response:
        calls.append(f"file {request.url.path}")
        return httpx.Response(200, content=b"pdf")

    manifest = ProjectManifest(
        bt_number="1",
        v0_project_id=1,
        first_extracted_at="t",
        last_run_at="t",
        source_dump=SourceDump(filename="d", sha256="s", alembic_version=None),
        airtable="linked",
    )
    rows: dict[str, list[Row]] = {
        "airtable_tables": [{"id": 5, "name": "MATERIALS", "at_ref": "tbl", "parent_base_id": "b"}]
    }
    return StageContext(
        paths=SnapshotPaths(tmp_path),
        manifest=manifest,
        rows=rows,
        client=PoliteV0Client("https://v0.test", transport=httpx.MockTransport(v0), sleep=_no_sleep),
        downloader=FileDownloader(1000, transport=httpx.MockTransport(files), sleep=_no_sleep),
        max_file_bytes=1000,
        force=False,
    )


def test_rerun_skips_verified_files_and_refetches_when_bytes_change(tmp_path: Path) -> None:
    calls: list[str] = []
    ctx = _context(tmp_path, calls)
    capture_airtable(ctx, download=True)
    assert calls == ["v0 /air_table/1/MATERIALS", "file /f/a.pdf"]
    assert check_attachments(ctx.paths, ctx.manifest).passed

    calls.clear()
    capture_airtable(ctx, download=True)
    assert calls == []  # records and bytes already verified on disk

    stored = next(ctx.paths.attachments.glob("att1__*"))
    stored.write_bytes(b"PDF")  # same size, different hash
    assert not check_attachments(ctx.paths, ctx.manifest).passed
    capture_airtable(ctx, download=True)
    assert calls == ["v0 /air_table/1/MATERIALS", "file /f/a.pdf"]
    assert check_attachments(ctx.paths, ctx.manifest).passed


# --------------------------------------------------------------------------- project run + size guard


def _config(tmp_path: Path, budget: int = 20_000_000_000, max_file: int = 1_000_000_000) -> ExtractConfig:
    return ExtractConfig(
        v0_base_url="https://v0.test",
        dump_path=tmp_path / "dump",
        pg_restore=tmp_path / "pg_restore",
        snapshot_root=tmp_path / "snapshots",
        attachment_budget_bytes=budget,
        max_file_bytes=max_file,
    )


def _project_dump() -> DumpTables:
    dump = _empty_dump()
    dump["projects"] = [{"id": 1, "bt_number": "1", "owner_id": 9, "airtable_base_id": "b1"}]
    dump["airtable_bases"] = [{"id": "b1"}]
    dump["airtable_tables"] = [{"id": 5, "name": "MATERIALS", "at_ref": "tbl", "parent_base_id": "b1"}]
    dump["assemblies"] = [{"id": 10, "project_id": 1}]
    dump["assembly_layers"] = [{"id": 11, "assembly_id": 10}]
    dump["assembly_layer_segments"] = [{"id": 12, "layer_id": 11, "material_id": "m"}]
    dump["material_datasheets"] = [
        {
            "id": 13,
            "segment_id": 12,
            "full_size_url": "https://storage.googleapis.com/b/x.pdf",
            "thumbnail_url": "https://storage.googleapis.com/b/t/x.pdf",
            "content_hash": None,
        }
    ]
    dump["apertures"] = [{"id": 20, "project_id": 1}]
    return dump


def test_full_pass_builds_a_verified_manifest_and_a_rerun_never_rewrites_it(tmp_path: Path) -> None:
    calls: list[str] = []

    def v0(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        body = RECORDS if request.url.path.startswith("/air_table/") else {"is_valid": True}
        return httpx.Response(200, content=json.dumps(body).encode())

    def files(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, content=b"pdf")

    config = _config(tmp_path)
    dump = _project_dump()
    project = V0Project(id=1, bt_number="1", owner_id=9, airtable_base_id="b1")

    def run() -> ProjectManifest:
        return snapshot_project(
            config,
            dump,
            SourceDump(filename="d", sha256="s", alembic_version=None),
            project,
            full=True,
            force=False,
            client=PoliteV0Client("https://v0.test", transport=httpx.MockTransport(v0), sleep=_no_sleep),
            downloader=FileDownloader(1000, transport=httpx.MockTransport(files), sleep=_no_sleep),
        )

    manifest = run()
    assert manifest.status is SnapshotStatus.COMPLETE and manifest.failures == []
    assert all(check.passed for check in manifest.verification)
    assert manifest.v0_row_counts["assemblies"] == 1 and manifest.v0_row_counts["material_datasheets"] == 1
    assert manifest.airtable_tables[0].record_count == 2
    assert (manifest.declared_attachment_count, manifest.attachments_on_disk, manifest.bucket_files_on_disk) == (
        1,
        1,
        2,
    )
    assert manifest.computed_responses == {"assembly_thermal_resistance": 1, "aperture_u_value": 1}

    manifest_path = config.snapshot_root / "1" / "manifest.json"
    before = manifest_path.read_bytes()
    calls.clear()
    run()
    assert calls == [] and manifest_path.read_bytes() == before


def test_size_guard_requires_a_records_pass_and_enforces_both_limits(tmp_path: Path) -> None:
    project = V0Project(id=1, bt_number="1", owner_id=9, airtable_base_id="b1")
    config = _config(tmp_path, budget=100, max_file=50)
    with pytest.raises(GuardError, match="records first"):
        check_attachment_budget(config, [project])

    manifest = ProjectManifest(
        bt_number="1",
        v0_project_id=1,
        stage_completed="records",
        first_extracted_at="t",
        last_run_at="t",
        source_dump=SourceDump(filename="d", sha256="s", alembic_version=None),
        airtable="linked",
        declared_attachment_bytes=90,
        largest_declared_attachment_bytes=40,
    )
    paths = SnapshotPaths(config.snapshot_root / "1")
    save_manifest(paths, manifest)
    assert check_attachment_budget(config, [project]) == 90

    save_manifest(paths, manifest.model_copy(update={"largest_declared_attachment_bytes": 60}))
    with pytest.raises(GuardError, match="per-file"):
        check_attachment_budget(config, [project])
    save_manifest(paths, manifest.model_copy(update={"declared_attachment_bytes": 101}))
    with pytest.raises(GuardError, match="budget"):
        check_attachment_budget(config, [project])


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://storage.googleapis.com/bucket/x.pdf", True),
        ("https://dl.airtable.com/x.pdf", True),
        ("https://v5.airtableusercontent.com/x.pdf", True),
        ("https://evilstorage.googleapis.com/x.pdf", False),
        ("https://notdl.airtable.com/x.pdf", False),
        ("https://airtableusercontent.com.evil.test/x.pdf", False),
        ("http://storage.googleapis.com/x.pdf", False),
    ],
)
def test_download_hosts_match_exactly_or_as_a_dotted_subdomain(url: str, allowed: bool) -> None:
    assert download_host_allowed(url) is allowed


def test_extractor_status_fields_accept_only_their_listed_values() -> None:
    state = {"table_key": "K", "v0_table_row_id": 1}
    assert AirtableTableState.model_validate({**state, "status": "fetched"}).status == "fetched"
    with pytest.raises(ValueError, match="status"):
        AirtableTableState.model_validate({**state, "status": "done"})
    manifest = ProjectManifest(
        bt_number="1",
        v0_project_id=1,
        first_extracted_at="t",
        last_run_at="t",
        source_dump=SourceDump(filename="d", sha256="s", alembic_version=None),
        airtable="linked",
    ).model_dump()
    with pytest.raises(ValueError, match="airtable"):
        ProjectManifest.model_validate({**manifest, "airtable": "maybe"})
