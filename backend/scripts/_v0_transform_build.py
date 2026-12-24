"""Orchestrates one pure snapshot → bundle transform (migration Phase 2).

Reads only local files; writes only the bundle folder. No network, no
database, no service. All outputs are written with sorted keys and stable
ordering, and the only timestamps inside them are copied from the snapshot
manifest, so a rerun is byte-identical.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from pydantic import ValidationError

from features.project_document.document import ProjectDocumentV1
from features.project_document.templates import empty_project_document
from features.projects.models import CreateProjectRequest
from scripts._v0_transform_airtable_windows import AirtableWindows, build_airtable_windows
from scripts._v0_transform_apertures import build_apertures
from scripts._v0_transform_assets import AssetCollector, AssetEntry, AssetLink
from scripts._v0_transform_catalog import FAMILIES, CatalogResolver, load_catalog
from scripts._v0_transform_check import check_apertures, check_assemblies
from scripts._v0_transform_document import validate_document
from scripts._v0_transform_envelope import EnvelopeResult, build_assemblies
from scripts._v0_transform_extras import build_model_files, build_status_and_project
from scripts._v0_transform_models import (
    Exclusion,
    FileIssue,
    LinkReport,
    MapFile,
    MapOverride,
    NotMigrated,
    Report,
    TransformConfig,
    UnresolvedLink,
)
from scripts._v0_transform_report import render
from scripts._v0_transform_snapshot import AirtableTable, Snapshot, load_snapshot
from scripts._v0_transform_tables import TablePlan, TablesResult, build_plans, build_rows, plan_columns
from scripts._v0_transform_tables_report import (
    check_reverse_links,
    custom_key_map,
    inherited_for,
    option_id_map,
    report_columns,
    report_totals,
)


@dataclass
class Bundle:
    files: dict[str, object]
    report: Report


def dumps(data: object) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _load_override(path: Path) -> MapOverride:
    return MapOverride.model_validate_json(path.read_text()) if path.is_file() else MapOverride()


def _register_unmigrated_files(
    snap: Snapshot, table: AirtableTable, reason: str, assets: AssetCollector, report: Report
) -> None:
    """Files in a table with no target still go in assets.json, so the manifest lists every snapshot file."""
    for column in (f for f in table.fields if f.type == "multipleAttachments"):
        for record in snap.records(table.id) or []:
            for item in record.fields.get(column.name) or []:
                file = snap.attachments.get(str(item.get("id")))
                link = AssetLink(
                    source="airtable",
                    source_table=table.name,
                    source_row=record.id,
                    source_field=column.name,
                    outcome=f"not migrated: «{table.name}» {reason}",
                )
                if file is None:
                    report.files.issues.append(
                        FileIssue(
                            file=str(item.get("filename")),
                            sha256="",
                            reason="attachment not in the snapshot",
                            links=[f"{table.name} {record.id} «{column.name}»"],
                        )
                    )
                else:
                    assets.register(file, link, "other")


def _dispose_other_tables(
    snap: Snapshot,
    mapfile: MapFile,
    plans: list[TablePlan],
    consumed: dict[str, str],
    assets: AssetCollector,
    report: Report,
) -> None:
    """``consumed``: tables read row by row into other targets (Airtable windows), with the reason."""
    mapped = {p.source.id for p in plans}
    special = [m.source for m in (mapfile.config_table, mapfile.hbjson_table) if m is not None]
    homeless: list[str] = []
    has = {"apertures": bool(snap.apertures), "assemblies": bool(snap.assemblies)}
    for table in snap.schema:
        key = snap.table_key_by_id.get(table.id)
        if table.id in mapped or any(s.matches(table.name, key) for s in special):
            continue
        count = len(snap.records(table.id) or [])
        superseded = next((r for r in mapfile.superseded if r.source.matches(table.name, key)), None)
        rule = next((r for r in mapfile.not_migrated if r.source.matches(table.name, key)), None)
        if table.id in consumed:
            reason = consumed[table.id]
        elif superseded is not None and has[superseded.when_v0_has]:
            reason = f"superseded by V0 (V0 holds this project's {superseded.when_v0_has})"
        elif rule is not None:
            reason = rule.reason
        else:
            reason = "no target table; stays in Airtable and the snapshot"
            if count:
                homeless.append(f"«{table.name}» ({count} records)")
        report.not_migrated.append(NotMigrated(source=f"«{table.name}»", records=count, reason=reason))
        _register_unmigrated_files(snap, table, reason, assets, report)
    if homeless:
        report.decide("No home", f"These tables have data and no target: {', '.join(homeless)}. Keep in Airtable only?")


def _tables(
    snap: Snapshot,
    mapfile: MapFile,
    override: MapOverride,
    doc: ProjectDocumentV1,
    assets: AssetCollector,
    inherited_doc: dict[str, Any],
    created_at: datetime,
    report: Report,
) -> TablesResult:
    result = build_plans(snap, mapfile, override, report)
    by_table = {p.source.id: p for p in result.plans}
    for plan in result.plans:
        plan_columns(plan, by_table, doc, mapfile, created_at, report)
    check_reverse_links(result.plans, report)
    for plan in result.plans:
        inherited = inherited_for(inherited_doc, snap.project.bt_number, plan.source.id)
        build_rows(plan, result, doc, mapfile, snap, assets, inherited, report)
    _apply_table_options(result.plans, report)
    failed = _exclude_invalid_rows(result, report)
    for plan in result.plans:
        envelope = plan.target.envelope(doc.tables)
        kept = [row for row in plan.rows if row["id"] not in failed]
        envelope.rows.extend(plan.target.row_model.model_validate(row) for row in kept)
        report_totals(plan, {row["id"] for row in kept}, report)
        report.totals[-1].excluded.extend(
            Exclusion(source_id=row_id, reason=reason) for row_id, (table, reason) in failed.items() if table is plan
        )
    report_columns(result.plans, report)
    if report.inherited:
        report.decide(
            "Inherited rows",
            "These rows are identical to rows in another project's base (listed in section 8). They are kept; "
            "exclude any? (record ids under exclude_records in map-override.json)",
            items=[
                f"{t.table}: {len(t.rows)} rows, also in "
                f"{', '.join(sorted({p for r in t.rows for p in r.identical_in}))}"
                for t in report.inherited
            ],
        )
    return result


def _value(row: dict[str, Any], key: str) -> object:
    return row[key] if key in row else row.get("custom_values", {}).get(key)


def _ids(row: dict[str, Any], key: str) -> set[str]:
    """Ids a row points at through ``key``: a typed FK, a typed id list, or a custom link."""
    value = row.get(key, row.get("custom_links", {}).get(key))
    return {str(v) for v in value} if isinstance(value, list) else {str(value)} if value else set()


def _put(plan: TablePlan, row: dict[str, Any], key: str, value: object) -> None:
    if plan.target.is_typed(key):
        row[key] = value
    else:
        row.setdefault("custom_values", {})[key] = value


def _apply_table_options(plans: list[TablePlan], report: Report) -> None:
    """Map-file table options: derived links and conditional fixed values, each reported row by row."""
    rows_by_target = {p.target.name: p.rows for p in plans}
    for plan in plans:
        for derive in plan.tmap.options.derive_links:
            done: list[str] = []
            empty: list[str] = []
            for row in plan.rows:
                if _value(row, derive.field) not in (None, "", []):
                    continue
                reached = {row["id"]}
                for table, fk in derive.hops:
                    reached = {r["id"] for r in rows_by_target.get(table, []) if _ids(r, fk) & reached}
                last = derive.hops[-1][0] if derive.hops else plan.target.name
                values = sorted(
                    {
                        str(v)
                        for r in rows_by_target.get(last, [])
                        if r["id"] in reached
                        if (v := _value(r, derive.take))
                    }
                )
                label = str(_value(row, "tag") or _value(row, "record_id") or row["id"])
                if len(values) == 1:
                    _put(plan, row, derive.field, values[0])
                    done.append(label)
                else:
                    empty.append(f"«{label}»: {len(values) or 'no'} candidates; left empty")
            report.apply(
                "Table fit",
                f"{plan.label}: derive {derive.field} through {' → '.join(t for t, _ in derive.hops)}?",
                f"set on {len(done)} rows where exactly one {derive.take} is reached; {len(empty)} left empty "
                "(map: table_options.derive_links)",
                items=empty,
            )
        for rule in plan.tmap.options.set_fields:
            hits = 0
            for row in plan.rows:
                if _value(row, rule.field) in (None, "") and any(_value(row, k) not in (None, "") for k in rule.if_any):
                    _put(plan, row, rule.field, rule.value)
                    hits += 1
            report.apply(
                "Table fit",
                f"{plan.label}: set {rule.field}?",
                f"«{rule.value}» on {hits} of {len(plan.rows)} rows that have any of {', '.join(rule.if_any)} "
                "(map: table_options.set_fields)",
            )


def _exclude_invalid_rows(result: TablesResult, report: Report) -> dict[str, tuple[TablePlan, str]]:
    """Drop rows their row model rejects, clear every link to them, and repeat until stable.

    Clearing a link can invalidate a row in turn (a required heat-pump foreign
    key), hence the loop. Each cleared link is reported as unresolved.
    """
    failed: dict[str, tuple[TablePlan, str]] = {}
    source_of = {target: record for (_table, record), target in result.record_targets.items()}
    link_reports = {(lr.table, lr.target_field): lr for lr in report.links}
    while True:
        new: dict[str, tuple[TablePlan, str]] = {}
        for plan in result.plans:
            for row in plan.rows:
                if row["id"] in failed:
                    continue
                try:
                    plan.target.row_model.model_validate(row)
                except ValidationError as exc:
                    new[row["id"]] = (plan, " ".join(str(exc).split("\n")[1:3])[:300])
        if not new:
            return failed
        failed |= new
        for plan in result.plans:
            for row in plan.rows:
                if row["id"] not in failed:
                    for key, target in _clear_links(row, set(new)):
                        _record_unresolved(link_reports.get((plan.label, key)), source_of, row["id"], target)


def _clear_links(row: dict[str, Any], removed: set[str]) -> list[tuple[str, str]]:
    """Remove ids in ``removed`` from a row's links; return ``(field, id)`` for each one cleared."""
    cleared: list[tuple[str, str]] = []
    links: dict[str, list[str]] = row.get("custom_links", {})
    for key, values in links.items():
        cleared += [(key, v) for v in values if v in removed]
        links[key] = [v for v in values if v not in removed]
    for key, value in list(row.items()):
        if key != "id" and isinstance(value, str) and value in removed:
            cleared.append((key, value))
            row[key] = None
        elif key.endswith("_ids") and isinstance(value, list):
            cleared += [(key, v) for v in value if v in removed]
            row[key] = [v for v in value if v not in removed]
    return cleared


def _record_unresolved(lr: LinkReport | None, source_of: dict[str, str], row_id: str, target: str) -> None:
    if lr is None:
        return
    lr.resolved -= 1
    lr.unresolved.append(
        UnresolvedLink(
            record_id=source_of.get(row_id, row_id),
            linked_id=source_of.get(target, target),
            reason="linked row excluded: it failed validation",
        )
    )


def _catalog_decisions(resolver: CatalogResolver, report: Report) -> None:
    report.catalog = sorted(resolver.entries, key=lambda e: (e.family, e.status != "miss", e.v0_name))
    groups = {
        "Catalog: frames and glazings": (
            [e for e in report.catalog if e.status == "miss" and e.family != "materials"],
            "Loading is blocked until each is answered: the live app cannot create a project-only frame or glazing.",
        ),
        "Catalog: materials": (
            [e for e in report.catalog if e.status == "miss" and e.family == "materials"],
            "Unanswered, each lands as a project-only material with V0's values.",
        ),
    }
    for family_topic, family_test in (
        ("Catalog: frames and glazings", lambda f: f != "materials"),
        ("Catalog: materials", lambda f: f == "materials"),
    ):
        aliased = [e for e in report.catalog if e.status == "alias" and family_test(e.family)]
        if aliased:
            report.apply(
                family_topic,
                "No exact catalog name match: alias, or add to the catalog?",
                "aliased; each row now takes the target catalog's values and catalog_origin "
                "(map-override.json: catalog_aliases)",
                items=[f"«{e.v0_name}» → «{e.target_name}»" for e in aliased],
            )
    for topic, (misses, consequence) in groups.items():
        if misses:
            report.decide(
                topic,
                "No exact catalog name match for these. For each: alias to the first suggestion (answer 'alias'), "
                f"alias to another catalog row, or add to the catalog? {consequence}",
                items=[
                    f"«{e.v0_name}» (used {e.used_by}×); closest: {'; '.join(f'«{c}»' for c in e.closest)}"
                    for e in misses
                ],
            )


def _file_summary(assets: AssetCollector, report: Report) -> list[dict[str, Any]]:
    manifest = assets.manifest()
    summary = report.files
    summary.distinct_files = len(manifest)
    summary.total_bytes = sum(e.size for e in manifest)
    summary.references = sum(len(e.links) for e in manifest)
    summary.duplicates_collapsed = summary.references - summary.distinct_files
    summary.attached = sum(1 for e in manifest if any(link.outcome.startswith("attached") for link in e.links))
    grouped: dict[str, list[AssetEntry]] = defaultdict(list)
    for entry in manifest:
        if any(link.outcome.startswith("attached") or link.target_table == "hbjson_files" for link in entry.links):
            continue
        reasons = sorted({link.outcome for link in entry.links})
        if len(reasons) == 1 and reasons[0].startswith("not migrated: «"):
            grouped[reasons[0]].append(entry)
            continue
        summary.issues.append(
            FileIssue(
                file=entry.original_filename,
                sha256=entry.sha256,
                reason="; ".join(reasons),
                links=[f"{link.source_table} {link.source_row} «{link.source_field}»" for link in entry.links],
            )
        )
    for reason, entries in sorted(grouped.items()):
        summary.issues.append(
            FileIssue(
                file=f"{len(entries)} files, {sum(e.size for e in entries):,} bytes",
                sha256="",
                reason=reason,
                links=[f"{sum(len(e.links) for e in entries)} references; listed per file in assets.json"],
            )
        )
    return [e.model_dump(mode="json") for e in manifest]


def build_bundle(config: TransformConfig, bt_number: str) -> Bundle:
    snap = load_snapshot(config.snapshot_root / bt_number)
    mapfile = MapFile.model_validate_json((config.maps_dir / "default-map.json").read_text())
    override = _load_override(config.snapshot_root / bt_number / "map-override.json")
    stamp = str(snap.manifest["first_extracted_at"])
    created_at = datetime.fromisoformat(stamp)
    report = Report(
        bt_number=bt_number, snapshot_extracted_at=stamp, confirmed=override.confirmed, standing=mapfile.confirmed
    )
    assets = AssetCollector()
    inherited_doc = cast(dict[str, Any], json.loads(config.inherited_rows.read_text()))

    status_items, project = build_status_and_project(snap, mapfile.config_table, override, inherited_doc, report)
    doc = empty_project_document(
        CreateProjectRequest(
            name=project.name,
            bt_number=project.bt_number,
            cert_programs=project.cert_programs,
            phius_number=project.phius_number,
            phius_dropbox_url=project.phius_dropbox_url,
        )
    )
    resolver = CatalogResolver(
        {family: load_catalog(config.catalog_dir, family) for family in FAMILIES}, override.catalog_aliases, created_at
    )
    env = (
        build_assemblies(snap, mapfile.assemblies, override.assemblies, resolver, assets, report)
        if snap.assemblies
        else EnvelopeResult()
    )
    windows: AirtableWindows | None = None
    if snap.apertures:
        build_apertures(snap, resolver, env, report)
    elif mapfile.window_units is not None:
        first_row = override.window_units_first_row or mapfile.window_units.first_row
        windows = build_airtable_windows(
            snap, mapfile.window_units, first_row, resolver, env, inherited_doc, override.exclude_records, report
        )
    doc.tables.assemblies = env.assemblies
    doc.tables.project_materials = env.materials
    doc.tables.project_frames = env.frames
    doc.tables.project_glazings = env.glazings
    doc.tables.apertures = env.apertures
    doc.tables.manufacturer_filters = env.manufacturer_filters
    _catalog_decisions(resolver, report)

    tables = _tables(snap, mapfile, override, doc, assets, inherited_doc, created_at, report)
    if windows is not None and windows.inherited is not None:
        report.inherited.append(windows.inherited)  # after the mapped tables' "Inherited rows" question
    _dispose_other_tables(snap, mapfile, tables.plans, windows.table_ids if windows else {}, assets, report)
    model_files = build_model_files(snap, mapfile.hbjson_table, assets, report, override.exclude_records)

    labels = {target: source.split(":", 1)[-1] for source, target in {**env.id_map, **tables.id_map}.items()}
    validated = validate_document(doc.model_dump(mode="json"), labels, report)
    report.document_valid = True
    check_assemblies(validated, env, snap, report)
    check_apertures(validated, env, snap, report)
    asset_manifest = _file_summary(assets, report)
    document = validated.model_dump(mode="json")
    report.document_bytes = len(dumps(document).encode())
    id_map = {
        "note": (
            "Every id is deterministic from its source id. A loader must remap only the symbolic ids below: "
            "project frames/glazings (server-minted at pick time, keyed by catalog_record_id) and assets "
            "(server-minted at upload-intent, keyed by sha256)."
        ),
        "rows": dict(sorted({**env.id_map, **tables.id_map}.items())),
        "custom_fields": custom_key_map(tables.plans),
        "options": option_id_map(tables.plans, validated),
        "symbolic": {
            "project_frames": env.symbolic_frames,
            "project_glazings": env.symbolic_glazings,
            "assets": [{"symbolic_id": a["symbolic_id"], "sha256": a["sha256"]} for a in asset_manifest],
        },
    }
    files: dict[str, object] = {
        "document.json": document,
        "project.json": project.model_dump(mode="json"),
        "assets.json": {"snapshot_root": f"snapshots/{bt_number}", "assets": asset_manifest},
        "status_items.json": [item.model_dump(mode="json") for item in status_items],
        "hbjson_files.json": [m.model_dump(mode="json") for m in model_files],
        "id_map.json": id_map,
        "report.json": report.model_dump(mode="json"),
    }
    return Bundle(files=files, report=report)


def write_bundle(bundle: Bundle, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name, data in sorted(bundle.files.items()):
        path = out_dir / name
        path.write_text(dumps(data))
        written.append(path)
    report_path = out_dir / "report.md"
    report_path.write_text(render(bundle.report))
    written.append(report_path)
    # The written file, not the in-memory model, is what a loader reads: re-validate it.
    ProjectDocumentV1.model_validate_json((out_dir / "document.json").read_text())
    return written


__all__ = ["Bundle", "build_bundle", "write_bundle"]
