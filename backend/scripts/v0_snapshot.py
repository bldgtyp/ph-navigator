"""Capture a read-only raw snapshot of legacy V0 projects (migration Phase 1).

Nothing here writes to V0, Airtable or any PH-Navigator database. V0 rows
come from a verified ``pg_dump`` file; computed values and Airtable records
come from an allowlist of read-only V0 GET routes (see ``_v0_http``); files
come from their public URLs. Project identity and the V0 address live only in
a private, gitignored config file, never in this repository.

Run from ``backend/``::

    uv run python -m scripts.v0_snapshot extract --project <bt> --stage records
    uv run python -m scripts.v0_snapshot extract --project <bt> --stage full
    uv run python -m scripts.v0_snapshot extract --all --stage records
    uv run python -m scripts.v0_snapshot extract --all --stage full
    uv run python -m scripts.v0_snapshot report

``--config`` defaults to ``working/legacy-v0-migration/extract-config.json``
at the repository root. A ``complete`` snapshot is never rewritten unless
``--force`` is given.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pydantic import BaseModel

from scripts._v0_dump import DumpTables, dump_identity, load_dump
from scripts._v0_http import FileDownloader, PoliteV0Client, V0Unhealthy
from scripts._v0_project_rows import V0Project, list_projects, owned_total_checks, select_project_rows
from scripts._v0_snapshot_files import (
    ProjectManifest,
    SnapshotPaths,
    SnapshotStatus,
    SourceDump,
    load_manifest,
    utc_now,
    write_json_atomic,
)
from scripts._v0_snapshot_stages import (
    StageContext,
    capture_airtable,
    capture_bucket,
    capture_computed,
    write_v0_rows,
)
from scripts._v0_snapshot_verify import verify_snapshot

DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "working" / "legacy-v0-migration" / "extract-config.json"


class ExtractConfig(BaseModel):
    v0_base_url: str
    dump_path: Path
    pg_restore: Path
    snapshot_root: Path
    attachment_budget_bytes: int = 20_000_000_000
    max_file_bytes: int = 1_000_000_000
    expected_dump_totals: dict[str, int] = {}


class GuardError(Exception):
    """The attachment size guard refused the download stage."""


def _paths(config: ExtractConfig, bt_number: str) -> SnapshotPaths:
    return SnapshotPaths(config.snapshot_root / bt_number)


def _new_manifest(project: V0Project, source: SourceDump, now: str) -> ProjectManifest:
    return ProjectManifest(
        bt_number=project.bt_number,
        v0_project_id=project.id,
        first_extracted_at=now,
        last_run_at=now,
        source_dump=source,
        airtable="linked" if project.airtable_base_id else "not_linked",
    )


def check_attachment_budget(config: ExtractConfig, selected: list[V0Project]) -> int:
    """Refuse downloads unless every selected linked project has a records pass and the totals fit."""
    missing = [
        p.bt_number
        for p in selected
        if p.airtable_base_id
        and ((m := load_manifest(_paths(config, p.bt_number))) is None or m.stage_completed is None)
    ]
    if missing:
        raise GuardError(f"run --stage records first for: {', '.join(missing)}")
    manifests = [m for d in sorted(config.snapshot_root.glob("*/")) if (m := load_manifest(SnapshotPaths(d)))]
    total = sum(m.declared_attachment_bytes for m in manifests)
    largest = max((m.largest_declared_attachment_bytes for m in manifests), default=0)
    if total > config.attachment_budget_bytes:
        raise GuardError(f"declared attachment bytes {total} exceed the budget {config.attachment_budget_bytes}")
    if largest > config.max_file_bytes:
        raise GuardError(f"an attachment declares {largest} bytes, over the per-file limit {config.max_file_bytes}")
    return total


def snapshot_project(
    config: ExtractConfig,
    tables: DumpTables,
    source: SourceDump,
    project: V0Project,
    *,
    full: bool,
    force: bool,
    client: PoliteV0Client,
    downloader: FileDownloader,
) -> ProjectManifest:
    paths = _paths(config, project.bt_number)
    manifest = load_manifest(paths)
    if manifest and not force:
        if manifest.status is SnapshotStatus.COMPLETE or (not full and manifest.stage_completed == "full"):
            print(f"[{project.bt_number}] already {manifest.status.value}; skipping (use --force to redo)")
            return manifest
    now = utc_now()
    manifest = manifest or _new_manifest(project, source, now)
    manifest.last_run_at, manifest.source_dump = now, source
    manifest.status, manifest.failures, manifest.verification = SnapshotStatus.INCOMPLETE, [], []
    rows = select_project_rows(tables, project)
    ctx = StageContext(paths, manifest, rows, client, downloader, config.max_file_bytes, force)
    print(f"[{project.bt_number}] v0 rows")
    write_v0_rows(ctx)
    if full:
        print(f"[{project.bt_number}] bucket files")
        capture_bucket(ctx)
        print(f"[{project.bt_number}] computed values")
        capture_computed(ctx)
    if project.airtable_base_id:
        print(f"[{project.bt_number}] airtable ({len(rows['airtable_tables'])} tables, download={full})")
        capture_airtable(ctx, download=full)
    manifest.stage_completed = "full" if full else "records"
    manifest.verification = verify_snapshot(paths, manifest, rows, full=full)
    passed = all(check.passed for check in manifest.verification)
    if not passed:
        manifest.status = SnapshotStatus.INCOMPLETE
    elif not full:
        manifest.status = SnapshotStatus.RECORDS_ONLY
    else:
        manifest.status = SnapshotStatus.VERIFIED_WITH_FAILURES if manifest.failures else SnapshotStatus.COMPLETE
    ctx.checkpoint()
    print(f"[{project.bt_number}] {manifest.status.value}; {len(manifest.failures)} failure(s)")
    return manifest


def run_extract(config: ExtractConfig, wanted: list[str], exclude: list[str], *, full: bool, force: bool) -> int:
    tables = load_dump(config.pg_restore, config.dump_path)
    ident = dump_identity(config.dump_path, tables)
    source = SourceDump(filename=ident.filename, sha256=ident.sha256, alembic_version=ident.alembic_version)
    projects = {p.bt_number: p for p in list_projects(tables)}
    unknown = [bt for bt in wanted + exclude if bt not in projects]
    if unknown:
        print(f"not in the dump: {', '.join(unknown)}", file=sys.stderr)
        return 2
    selected = [projects[bt] for bt in (wanted or sorted(projects)) if bt not in exclude]
    if full:
        try:
            total = check_attachment_budget(config, selected)
        except GuardError as exc:
            print(f"size guard: {exc}", file=sys.stderr)
            return 3
        print(f"size guard passed: {total} declared attachment bytes across all recorded projects")
    client = PoliteV0Client(config.v0_base_url)
    downloader = FileDownloader(config.max_file_bytes)
    try:
        for project in selected:
            snapshot_project(
                config, tables, source, project, full=full, force=force, client=client, downloader=downloader
            )
    except V0Unhealthy as exc:
        print(f"stopped: {exc}", file=sys.stderr)
        return 4
    finally:
        client.close()
        downloader.close()
        print(f"V0 requests issued: {client.request_count}")
    return 0


def run_report(config: ExtractConfig) -> int:
    """Summarize every manifest and cross-check owned-row totals against the dump; no network."""
    tables = load_dump(config.pg_restore, config.dump_path)
    projects = list_projects(tables)
    per_project = [select_project_rows(tables, p) for p in projects]
    owned = [
        {"table": c.table, "dump_total": c.dump_total, "sum_over_projects": c.sum_over_projects, "matches": c.matches}
        for c in owned_total_checks(tables, per_project)
    ]
    expected = [
        {"table": t, "expected": n, "dump_total": len(tables[t]), "matches": n == len(tables[t])}
        for t, n in sorted(config.expected_dump_totals.items())
    ]
    manifests = [load_manifest(_paths(config, project.bt_number)) for project in projects]
    summary = [
        {"bt_number": project.bt_number, "manifest": manifest.model_dump(mode="json") if manifest else None}
        for project, manifest in zip(projects, manifests, strict=True)
    ]
    out = config.snapshot_root / "summary.json"
    write_json_atomic(
        out, {"generated_at": utc_now(), "owned_totals": owned, "expected_totals": expected, "projects": summary}
    )
    for project, manifest in zip(projects, manifests, strict=True):
        print(f"{project.bt_number}: {manifest.status.value if manifest else 'no snapshot'}")
    print(
        f"owned totals match: {all(row['matches'] for row in owned)}; expected totals match: "
        f"{all(row['matches'] for row in expected) if expected else 'n/a'}"
    )
    print(f"wrote {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    sub = parser.add_subparsers(dest="command", required=True)
    extract = sub.add_parser("extract", help="capture snapshots")
    target = extract.add_mutually_exclusive_group(required=True)
    target.add_argument("--project", action="append", default=[], help="BT number; repeatable")
    target.add_argument("--all", action="store_true", help="every project in the dump")
    extract.add_argument("--exclude", action="append", default=[], help="BT number to skip with --all")
    extract.add_argument("--stage", choices=("records", "full"), required=True)
    extract.add_argument("--force", action="store_true", help="redo a complete snapshot")
    sub.add_parser("report", help="summarize manifests and cross-check dump totals")
    args = parser.parse_args(argv)
    config = ExtractConfig.model_validate(json.loads(args.config.read_text()))
    if args.command == "report":
        return run_report(config)
    return run_extract(config, args.project, args.exclude, full=args.stage == "full", force=args.force)


if __name__ == "__main__":
    raise SystemExit(main())
