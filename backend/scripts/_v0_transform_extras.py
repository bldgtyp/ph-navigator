"""Bundle parts outside the project document: project metadata, status items, model files.

Status items live in their own database table and the create-project call
takes metadata the document only partly mirrors, so these are separate bundle
files rather than document content.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from features.projects.models import CertificationProgram
from scripts._v0_transform_assets import AssetCollector, AssetLink
from scripts._v0_transform_models import (
    ConfigTableMap,
    HbjsonTableMap,
    InheritedRow,
    InheritedTable,
    MapOverride,
    NotMigrated,
    Report,
    TableTotal,
)
from scripts._v0_transform_snapshot import AirtableRecord, Snapshot
from scripts._v0_transform_tables_report import inherited_for

_DATE_FORMATS = ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d", "%m/%d/%Y")


class StatusItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_index: float
    title: str
    state: str
    completion_date: str | None
    description: str | None
    source_record_id: str
    source_key: str


class ProjectMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    bt_number: str
    client: str | None
    cert_programs: list[CertificationProgram]
    phius_number: str | None
    phius_dropbox_url: str | None
    owner_username: str | None
    sources: dict[str, dict[str, str | None]] = Field(default_factory=dict)


class ModelFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    record_id: str
    display_name: str
    date: str | None
    load: bool
    hbjson: list[dict[str, Any]]
    epw: list[dict[str, Any]]


def _parse_date(text: str) -> str | None:
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text.strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _step_number(value: object) -> float | None:
    """The current step as a finite number, whether the cell holds text (``"4"``) or a number (``4``, ``4.0``)."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value) if isinstance(value, int | float) else float(str(value).strip())
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _moment(text: str) -> datetime | None:
    """A model file's date as a naive UTC datetime: ISO dates and datetimes first, then the other formats."""
    try:
        moment = datetime.fromisoformat(text.strip())
    except ValueError:
        parsed = _parse_date(text)
        return datetime.fromisoformat(parsed) if parsed else None
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


def _date_key(text: object) -> tuple[bool, str]:
    """Sort key for a model file's date: parsed dates in calendar order, after any it cannot parse."""
    moment = _moment(str(text)) if text else None
    return (moment is not None, moment.isoformat() if moment else str(text or ""))


def _single(value: object) -> object:
    """A one-item list (a multiple-select or link cell) reads as its item."""
    return value[0] if isinstance(value, list) and len(value) == 1 else value


def _config_rows(snap: Snapshot, cmap: ConfigTableMap) -> tuple[str, str, list[AirtableRecord]] | None:
    keys = snap.table_key_by_id
    for table in snap.schema:
        if cmap.source.matches(table.name, keys.get(table.id)):
            return table.id, table.name, snap.records(table.id) or []
    return None


def build_status_and_project(
    snap: Snapshot,
    cmap: ConfigTableMap | None,
    override: MapOverride,
    inherited_doc: dict[str, Any],
    report: Report,
) -> tuple[list[StatusItem], ProjectMeta]:
    found = _config_rows(snap, cmap) if cmap else None
    config_values: dict[str, str] = {}
    items: list[StatusItem] = []
    if cmap is not None and found is not None:
        table_id, name, records = found
        _flag_inherited_config(snap, cmap, table_id, name, records, inherited_doc, report)
        current: float | None = None
        steps: list[tuple[int, AirtableRecord]] = []
        leftover: list[str] = []
        for record in records:
            key = str(record.fields.get(cmap.key_column, "")).strip()
            section = str(_single(record.fields.get(cmap.section_column, ""))).strip()
            value = record.fields.get(cmap.value_column)
            if section == cmap.status_section and key == cmap.current_step_key:
                current = _step_number(value)
                if current is None and value not in (None, ""):
                    report.warn(f"«{name}» {key} holds «{value}», not a step number: every step is left todo.")
            elif (
                section == cmap.status_section
                and key.startswith(cmap.step_prefix)
                and key[len(cmap.step_prefix) :].isdigit()
            ):
                steps.append((int(key[len(cmap.step_prefix) :]), record))
            elif section == cmap.project_section or key in cmap.link_fields:
                config_values[key] = str(value).strip() if value is not None else ""
            else:
                leftover.append(f"{section}/{key}")
        for number, record in sorted(steps, key=lambda pair: pair[0]):
            notes = str(record.fields.get(cmap.notes_column or "", "") or "").strip() or None
            date = None
            if notes and cmap.completion_date_prefix and notes.startswith(cmap.completion_date_prefix):
                date = _parse_date(notes[len(cmap.completion_date_prefix) :])
            items.append(
                StatusItem(
                    order_index=float(number),
                    title=str(record.fields.get(cmap.value_column, "")).strip() or f"Step {number}",
                    state="done" if current is not None and number <= current else "todo",
                    completion_date=date,
                    description=notes,
                    source_record_id=record.id,
                    source_key=f"{cmap.step_prefix}{number}",
                )
            )
        report.totals.append(
            TableTotal(
                source=f"«{name}» ({cmap.status_section} steps)",
                target="status_items.json",
                records_in=len(steps),
                rows_out=len(items),
            )
        )
        rule = (
            f"state is done for steps up to {cmap.current_step_key} = {current:g}, else todo"
            if current is not None
            else f"no {cmap.current_step_key} value, so every step is todo"
        )
        report.decide(
            "Status items",
            f"Status-item state is derived, not stored in Airtable: {rule}. A completion date is kept only where the "
            f"notes hold a full date ('{cmap.completion_date_prefix} <Month D, YYYY>'). Confirm each step:",
            items=[f"{i.source_key} «{i.title}»: {i.state}, date {i.completion_date or 'none'}" for i in items],
        )
        unused = sorted(
            {k for k in config_values if k not in cmap.project_fields and k not in cmap.link_fields} | set(leftover)
        )
        if unused:
            report.not_migrated.append(
                NotMigrated(source=f"«{name}» rows {', '.join(unused)}", records=len(unused), reason="no target field")
            )
    return items, _project_meta(snap, cmap, found[1] if found else "", config_values, override, report)


def _flag_inherited_config(
    snap: Snapshot,
    cmap: ConfigTableMap,
    table_id: str,
    name: str,
    records: list[AirtableRecord],
    inherited_doc: dict[str, Any],
    report: Report,
) -> None:
    """CONFIG rows copied from another base can carry that project's name, number or status; show them."""
    flags = inherited_for(inherited_doc, snap.project.bt_number, table_id)
    feeding = {*cmap.project_fields, *cmap.link_fields, cmap.current_step_key or ""}
    rows: list[InheritedRow] = []
    for record in records:
        others = sorted(flags.get(record.id, {}).get("identical_in") or [])
        if not others:
            continue
        key = str(record.fields.get(cmap.key_column, "")).strip()
        rows.append(InheritedRow(record_id=record.id, label=key, identical_in=others, excluded=False))
        if key in feeding or key.startswith(cmap.step_prefix):
            target = (
                "status_items.json"
                if key.startswith(cmap.step_prefix) or key == cmap.current_step_key
                else "project.json"
            )
            report.warn(
                f"«{name}» row {key} feeds {target} and is identical in project(s) {', '.join(others)}. "
                "Check the value is this project's own."
            )
    if rows:
        report.inherited.append(InheritedTable(table=f"«{name}»", rows=rows))


def _project_meta(
    snap: Snapshot,
    cmap: ConfigTableMap | None,
    table_name: str,
    config: dict[str, str],
    override: MapOverride,
    report: Report,
) -> ProjectMeta:
    v0 = snap.project
    owner = next((u.username for u in snap.users if u.id == v0.owner_id), None)
    from_config = {field: config.get(key) or None for key, field in (cmap.project_fields if cmap else {}).items()}
    from_config |= {field: config.get(key) or None for key, field in (cmap.link_fields if cmap else {}).items()}
    v0_values: dict[str, str | None] = {
        "name": v0.name,
        "bt_number": v0.bt_number,
        "phius_number": v0.phius_number,
        "phius_dropbox_url": v0.phius_dropbox_url,
    }
    picked: dict[str, str | None] = dict(v0_values)
    where = f"Airtable «{table_name}»" if table_name else "Airtable (no configuration table)"
    sources: dict[str, dict[str, str | None]] = {}
    for key, v0_value in v0_values.items():
        other = from_config.get(key)
        sources[key] = {"v0": v0_value, "airtable_config": other}
        chosen = getattr(override.project, key, None)
        if chosen is not None:
            picked[key] = chosen
            report.apply(
                "Project metadata",
                f"Project {key}: V0 has «{v0_value}», {where} has «{other}». Which one?",
                f"«{chosen}» (map-override.json: project.{key})",
            )
        elif other is not None and other != v0_value:
            report.decide(
                "Project metadata",
                f"Project {key}: V0 has «{v0_value}», {where} has «{other}». Which one? (V0 used for now)",
                key=f"project:{key}",
            )
    if override.project.client is None:
        report.decide(
            "Project metadata", "Client name? Neither V0 nor Airtable stores one (left empty).", key="project:client"
        )
    cert: list[CertificationProgram] = ["phius"] if picked.get("phius_number") else []
    report.check_notes.append(
        f"cert_programs = {', '.join(cert) or 'none'} (derived: a Phius number is present). "
        "The aperture install-type default psi (0.052 W/mK for Phius, 0.04 otherwise) follows this."
    )
    return ProjectMeta(
        name=picked["name"] or v0.name,
        bt_number=picked["bt_number"] or v0.bt_number,
        client=override.project.client,
        cert_programs=cert,
        phius_number=picked["phius_number"] or None,
        phius_dropbox_url=picked["phius_dropbox_url"] or None,
        owner_username=owner,
        sources=sources,
    )


def build_model_files(
    snap: Snapshot,
    hmap: HbjsonTableMap | None,
    assets: AssetCollector,
    report: Report,
    exclude_records: dict[str, str] | None = None,
) -> list[ModelFile]:
    if hmap is None:
        return []
    keys = snap.table_key_by_id
    table = next((t for t in snap.schema if hmap.source.matches(t.name, keys.get(t.id))), None)
    if table is None:
        return []
    exclude = exclude_records or {}
    records = []
    for record in snap.records(table.id) or []:
        if record.id in exclude:
            report.warn(f"«{table.name}» {record.id}: model row left out by override: {exclude[record.id]}.")
        else:
            records.append(record)
    dated = sorted(records, key=lambda r: (*_date_key(r.fields.get(hmap.date_column or "")), r.id))
    latest = dated[-1].id if dated else None
    out: list[ModelFile] = []
    for record in dated:
        is_latest = record.id == latest
        files: dict[str, list[dict[str, Any]]] = {"hbjson": [], "epw": []}
        for kind, column in (("hbjson", hmap.model_column), ("epw", hmap.epw_column)):
            for item in record.fields.get(column or "", []) or []:
                file = snap.attachments.get(str(item.get("id")))
                if file is None:
                    report.warn(
                        f"«{table.name}» {record.id}: {kind} attachment {item.get('filename')} missing from snapshot."
                    )
                    continue
                outcome = "model file: link with create_hbjson_file" if is_latest else "model history: not loaded"
                if kind == "epw":
                    outcome = "weather file for the latest model" if is_latest else "weather file (history)"
                sym = assets.register(
                    file,
                    AssetLink(
                        source="airtable",
                        source_table=table.name,
                        source_row=record.id,
                        source_field=column or "",
                        target_table="hbjson_files" if is_latest else None,
                        outcome=outcome,
                    ),
                    kind,
                )
                files[kind].append(
                    {"symbolic_asset_id": sym, "filename": file.original_filename, "sha256": file.sha256}
                )
        out.append(
            ModelFile(
                record_id=record.id,
                display_name=str(record.fields.get(hmap.display_name_column, "")),
                date=record.fields.get(hmap.date_column or ""),
                load=is_latest,
                hbjson=files["hbjson"],
                epw=files["epw"],
            )
        )
    report.totals.append(
        TableTotal(
            source=f"«{table.name}»",
            target="hbjson_files.json (latest loads)",
            records_in=len(records),
            rows_out=len(out),
        )
    )
    if len(out) > 1:
        report.decide(
            "Model files",
            f"«{table.name}» holds {len(out)} model files. Load only the latest ({out[-1].display_name}, "
            f"{out[-1].date}) as the PRD says, or all of them?",
        )
    return out
