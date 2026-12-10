"""Mapped Airtable tables → target DataTable rows, custom fields, options and links.

Two passes: every kept record gets its deterministic target id first, so links
in any direction resolve in the second pass. Each Airtable link pair exists on
both sides (``inverseLinkFieldId``); it is stored once, on the side the map
names (or, for unmapped pairs, the single-link side), and the other side is
cross-checked and reported.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast

from features.project_document.custom_fields import CustomFieldType, TableFieldDef
from features.project_document.document import ProjectDocumentV1, SingleSelectOption
from scripts._v0_transform_assets import AssetCollector, AssetLink
from scripts._v0_transform_columns import (
    ColumnPlan,
    TargetKind,
    TargetSlot,
    builtin_slot,
    convert_number,
    custom_type,
    is_empty,
    make_custom_def,
    number_of,
    options_from_choices,
    short,
    targets_of,
    text_of,
    unit_token,
)
from scripts._v0_transform_ids import row_id, ulid_row_id
from scripts._v0_transform_models import (
    ColumnSpec,
    FileIssue,
    InheritedRow,
    InheritedTable,
    LinkReport,
    MapFile,
    MapOverride,
    Report,
    TableMap,
    UnresolvedLink,
)
from scripts._v0_transform_snapshot import AirtableField, AirtableRecord, AirtableTable, Snapshot
from scripts._v0_transform_targets import TARGET_BY_PATH, TARGET_TABLES, TargetTable


@dataclass
class TablePlan:
    source: AirtableTable
    target: TargetTable
    tmap: TableMap
    records: list[AirtableRecord]
    excluded: dict[str, str]
    columns: list[ColumnPlan] = field(default_factory=list)
    rows: list[dict[str, Any]] = field(default_factory=list)

    @property
    def label(self) -> str:
        return f"«{self.source.name}»"


@dataclass
class TablesResult:
    plans: list[TablePlan]
    id_map: dict[str, str]
    record_targets: dict[tuple[str, str], str]


def merged_table_maps(mapfile: MapFile, override: MapOverride) -> list[TableMap]:
    # An override table whose source equals a default map's source replaces it,
    # so one project can route a source table to a different target.
    replaced = [t.source for t in override.tables]
    defaults = [t for t in mapfile.tables if t.source not in replaced]
    maps = [t.model_copy(deep=True) for t in [*defaults, *override.tables]]
    for tmap in maps:
        for selector in filter(None, (tmap.source.table_key, tmap.source.table_name)):
            for name, patch in override.columns.get(selector, {}).items():
                # Field-wise: an override line such as {"promote": true} keeps the
                # default map's target field and unit for that column.
                base = tmap.columns.get(name)
                update = patch.model_dump(exclude_unset=True)
                tmap.columns[name] = base.model_copy(update=update) if base is not None else patch
            if (options := override.table_options.get(selector)) is not None:
                # Rules fill empty fields only, so the first rule wins: the project's go first. An
                # override may repeat a default rule (the pilot's predate the defaults): run each once.
                mine = tmap.options
                mine.derive_links = [
                    *options.derive_links,
                    *(d for d in mine.derive_links if d not in options.derive_links),
                ]
                mine.set_fields = [*options.set_fields, *(f for f in mine.set_fields if f not in options.set_fields)]
    return maps


def _target_id(target: TargetTable, record_id: str) -> str:
    return ulid_row_id(target.prefix, record_id) if target.ulid_ids else row_id(target.prefix, record_id)


def build_plans(snap: Snapshot, mapfile: MapFile, override: MapOverride, report: Report) -> TablesResult:
    plans: list[TablePlan] = []
    id_map: dict[str, str] = {}
    record_targets: dict[tuple[str, str], str] = {}
    keys = snap.table_key_by_id
    for tmap in merged_table_maps(mapfile, override):
        table = next((t for t in snap.schema if tmap.source.matches(t.name, keys.get(t.id))), None)
        if table is None:
            continue
        target = TARGET_TABLES.get(tmap.target)
        if target is None:
            raise ValueError(f"map names unknown target table {tmap.target!r}")
        records = snap.records(table.id)
        if records is None:
            report.warn(f"«{table.name}» is mapped but has no records file in the snapshot.")
            records = []
        excluded = {r.id: override.exclude_records[r.id] for r in records if r.id in override.exclude_records}
        plans.append(TablePlan(source=table, target=target, tmap=tmap, records=records, excluded=excluded))
        for record in records:
            if record.id in excluded:
                continue
            target_id = _target_id(target, record.id)
            record_targets[(table.id, record.id)] = target_id
            id_map[f"airtable.{table.id}:{record.id}"] = target_id
    return TablesResult(plans=plans, id_map=id_map, record_targets=record_targets)


def _link_side(plan: TablePlan, column: AirtableField, by_table: dict[str, TablePlan]) -> str:
    """``canonical`` | ``reverse`` | ``unmapped`` for a link column without a built-in target."""
    other = by_table.get(column.linked_table_id or "")
    if other is None:
        return "unmapped"
    inverse = other.source.field_by_id(column.inverse_field_id or "")
    if inverse is not None:
        inverse_spec = other.tmap.columns.get(inverse.name)
        if inverse_spec is not None and inverse_spec.field:
            return "reverse"
        mine = bool(column.options.get("prefersSingleRecordLink"))
        theirs = bool(inverse.options.get("prefersSingleRecordLink"))
        if mine != theirs:
            return "canonical" if mine else "reverse"
        return "canonical" if column.id < inverse.id else "reverse"
    return "canonical"


def plan_columns(
    plan: TablePlan,
    by_table: dict[str, TablePlan],
    doc: ProjectDocumentV1,
    mapfile: MapFile,
    created_at: datetime,
    report: Report,
) -> None:
    envelope = plan.target.envelope(doc.tables)
    defs: dict[str, TableFieldDef] = {fd.field_key: fd for fd in envelope.field_defs}
    taken = {fd.display_name.casefold() for fd in envelope.field_defs}
    kept = [r for r in plan.records if r.id not in plan.excluded]
    names = {f.name for f in plan.source.fields}
    for missing in sorted(set(plan.tmap.columns) - names):
        report.warn(f"Map names column «{missing}» on {plan.label}, but the table has no such column.")
    for column in plan.source.fields:
        spec = plan.tmap.columns.get(column.name)
        values = [r.fields.get(column.name) for r in kept]
        cp = ColumnPlan(source=column, kind="value", spec=spec, non_empty=sum(not is_empty(v) for v in values))
        plan.columns.append(cp)
        if spec is not None and spec.ask:
            report.decide(
                "Table fit", f"{plan.label} «{column.name}»: {spec.ask}", key=f"fit:{plan.source.name}.{column.name}"
            )
        targets = targets_of(spec)
        if spec is not None and spec.drop:
            cp.kind, cp.disposition = "dropped", f"dropped by map: {spec.drop}"
        elif column.is_computed and not (spec and spec.promote and targets):
            cp.kind = "computed"
        elif cp.non_empty == 0:
            cp.kind, cp.disposition = "empty", "not created: empty in every record"
        elif column.type == "multipleRecordLinks" and not targets:
            side = _link_side(plan, column, by_table)
            cp.kind = "reverse_link" if side == "reverse" else "link"
            if side == "canonical":
                linked = by_table[column.linked_table_id or ""]
                if linked.target.path not in TARGET_BY_PATH:
                    cp.kind, cp.disposition = "unsupported", "link target has no table path"
                else:
                    max_links = 1 if column.options.get("prefersSingleRecordLink") else None
                    cp.custom = make_custom_def(
                        column,
                        plan.source.name,
                        CustomFieldType.linked_record,
                        taken,
                        created_at,
                        {"target_table_path": list(linked.target.path), "max_links": max_links},
                    )
                    cp.slots = [
                        TargetSlot(
                            key=cp.custom.field_key,
                            kind="link",
                            typed=False,
                            max_links=max_links,
                            link_path=linked.target.path,
                        )
                    ]
            elif side == "unmapped":
                cp.kind, cp.disposition = "unsupported", "linked table is not migrated; links not kept"
        elif column.type == "multipleAttachments" and not targets:
            cp.kind, cp.disposition = "attachment", "no slot: files go to assets.json only"
        elif targets:
            for key in targets:
                if key not in defs and not plan.target.is_typed(key):
                    raise ValueError(f"map sends {plan.label} «{column.name}» to unknown field {key!r}")
                assert spec is not None
                slot, problem = builtin_slot(plan.target, defs, key, column, spec, mapfile)
                cp.slots.append(slot)
                if problem:
                    report.warn(f"{plan.label} «{column.name}» → {key}: {problem}.")
            kinds = {s.kind for s in cp.slots}
            cp.kind = "link" if kinds == {"link"} else "attachment" if kinds == {"attachment"} else "value"
        else:
            _plan_custom_value(cp, plan, values, taken, created_at, mapfile)
        if cp.custom is not None:
            envelope.field_defs.append(cp.custom)
            if cp.custom.field_type is CustomFieldType.single_select:
                key = plan.target.option_key(cp.custom.field_key)
                doc.single_select_options[key] = (
                    options_from_choices(column, doc.single_select_options.get(key, []))
                    if column.type != "checkbox"
                    else [
                        SingleSelectOption(
                            id=f"opt_{column.id}_yes", label=mapfile.checkbox_labels["true"], color="#16a34a", order=0
                        )
                    ]
                )
        for slot in cp.slots:
            if slot.kind == "select" and spec is not None and spec.options == "from_source":
                key = slot.option_key or ""
                doc.single_select_options[key] = options_from_choices(column, doc.single_select_options.get(key, []))


def _plan_custom_value(
    cp: ColumnPlan,
    plan: TablePlan,
    values: list[object],
    taken: set[str],
    created_at: datetime,
    mapfile: MapFile,
) -> None:
    column = cp.source
    ftype = (
        CustomFieldType(cp.spec.custom_type)
        if cp.spec is not None and cp.spec.custom_type
        else custom_type(column, plan.target, values)
    )
    if ftype is None:
        cp.kind, cp.disposition = "unsupported", f"no custom-field form for Airtable type {column.type}"
        return
    config: dict[str, object] = {}
    conversion = None
    if ftype is CustomFieldType.number:
        token = (cp.spec.unit if cp.spec is not None else None) or unit_token(column.name)
        unit = mapfile.units.get(token or "")
        if unit is not None and unit.custom is not None:
            conversion = unit.to.get(unit.custom.si_unit)
            config = {"units": {"mode": "fixed", **unit.custom.model_dump()}}
        elif token:
            cp.note = f"unit [{token}] kept as entered (no custom unit in the map)"
    # The target renders units itself; a "[FT2]" suffix on a field holding m² would mislead.
    name = re.sub(r"\s*\[[^\]]+\]\s*$", "", column.name) if config else column.name
    cp.custom = make_custom_def(
        column, plan.source.name, ftype, taken, created_at, config, display_name=name or column.name
    )
    kinds: dict[CustomFieldType, TargetKind] = {
        CustomFieldType.number: "number",
        CustomFieldType.single_select: "select",
        CustomFieldType.url: "url",
    }
    kind = kinds.get(ftype, "text")
    cp.slots = [
        TargetSlot(
            key=cp.custom.field_key,
            kind=kind,
            typed=False,
            conversion=conversion,
            option_key=plan.target.option_key(cp.custom.field_key) if kind == "select" else None,
        )
    ]
    if plan.target.equipment and column.type in ("singleSelect", "checkbox"):
        cp.note = "custom single-select is unsafe on equipment tables in the target; stored as text"


def _select_value(
    raw: object, column: AirtableField, slot: TargetSlot, spec: ColumnSpec | None, doc: ProjectDocumentV1
) -> tuple[str | None, str]:
    if column.type == "checkbox":
        label = "true" if raw is True else "false"
    else:
        label = text_of(raw).strip()
    options = doc.single_select_options.get(slot.option_key or "", [])
    if spec is not None and isinstance(spec.options, dict):
        mapping = {k.strip().casefold(): v for k, v in spec.options.items()}
        if label.casefold() in mapping:
            return mapping[label.casefold()], ""
    if column.type == "checkbox" and slot.key.startswith("cf_"):
        return (f"opt_{column.id}_yes" if raw is True else None), ""
    match = next((o.id for o in options if o.label.casefold() == label.casefold()), None)
    return match, "" if match else f"value «{label}» has no option in {slot.option_key}"


def convert_value(
    raw: object, cp: ColumnPlan, slot: TargetSlot, doc: ProjectDocumentV1, mapfile: MapFile
) -> tuple[object, str]:
    """Return ``(target value, problem)``; ``None`` value means the cell stays empty."""
    column = cp.source
    if column.type == "checkbox" and slot.kind == "text":
        return (mapfile.checkbox_labels["true"] if raw is True else None), ""
    if slot.kind in ("number", "int"):
        number = number_of(raw)
        if number is None:
            return None, f"«{short(raw)}» is not a number"
        converted = convert_number(number, slot.conversion)
        if slot.kind == "int":
            return (int(converted) if float(converted).is_integer() else converted), ""
        return converted, ""
    if slot.kind == "select":
        return _select_value(raw, column, slot, cp.spec, doc)
    if slot.kind == "url":
        text = text_of(raw).strip()
        return (
            (text, "")
            if text.lower().startswith(("http://", "https://"))
            else (None, f"«{text}» is not an http(s) URL")
        )
    text = text_of(raw)
    return (text if text.strip() else None), ""


def _set(row: dict[str, Any], slot: TargetSlot, value: object) -> None:
    if slot.typed:
        row[slot.key] = value
    else:
        row.setdefault("custom_values", {})[slot.key] = value


def build_rows(
    plan: TablePlan,
    result: TablesResult,
    doc: ProjectDocumentV1,
    mapfile: MapFile,
    snap: Snapshot,
    assets: AssetCollector,
    inherited: dict[str, dict[str, Any]],
    report: Report,
) -> None:
    links: dict[str, LinkReport] = {}
    inherited_rows: list[InheritedRow] = []
    primary = plan.source.fields[0].name if plan.source.fields else ""
    for record in plan.records:
        flag = inherited.get(record.id, {}).get("identical_in") or []
        if flag:
            inherited_rows.append(
                InheritedRow(
                    record_id=record.id,
                    label=short(record.fields.get(primary, "")),
                    identical_in=sorted(flag),
                    excluded=record.id in plan.excluded,
                )
            )
        if record.id in plan.excluded:
            continue
        row: dict[str, Any] = {
            "id": result.record_targets[(plan.source.id, record.id)],
            "custom_values": {},
            "custom_links": {},
        }
        for cp in plan.columns:
            raw = record.fields.get(cp.source.name)
            if raw is None and cp.source.type == "checkbox" and _maps_false(cp):
                raw = False  # Airtable omits unchecked boxes; the map says unchecked means something.
            if is_empty(raw) or cp.kind in ("computed", "empty", "dropped", "unsupported", "reverse_link"):
                continue
            if cp.kind == "attachment":
                _attachments(raw, cp, plan, row, record, snap, assets, report)
            elif cp.kind == "link":
                _links(raw, cp, plan, row, record, result, links)
            else:
                after: list[str] = []
                for slot in cp.slots:
                    value, problem = convert_value(raw, cp, slot, doc, mapfile)
                    if problem:
                        report.warn(f"{plan.label} {record.id} «{cp.source.name}»: {problem}; cell left empty.")
                    if value is not None:
                        _set(row, slot, value)
                        after.append(short(value))
                if after and len(cp.samples) < 3:
                    cp.samples.append(f"{short(raw)} → {' / '.join(dict.fromkeys(after))}")
        for status_field, slot_field in (
            ("datasheet_status", "datasheet_asset_ids"),
            ("photo_status", "photo_asset_ids"),
        ):
            if row.get(slot_field) and plan.target.is_typed(status_field):
                row[status_field] = "complete"
        plan.rows.append(row)
    report.links.extend(links[key] for key in sorted(links))
    if inherited_rows:
        report.inherited.append(InheritedTable(table=plan.label, rows=inherited_rows))


def _maps_false(cp: ColumnPlan) -> bool:
    return cp.spec is not None and isinstance(cp.spec.options, dict) and "false" in cp.spec.options


def _attachments(
    raw: object,
    cp: ColumnPlan,
    plan: TablePlan,
    row: dict[str, Any],
    record: AirtableRecord,
    snap: Snapshot,
    assets: AssetCollector,
    report: Report,
) -> None:
    slot_key = cp.slots[0].key if cp.slots else None
    for item in cast(list[dict[str, Any]], raw if isinstance(raw, list) else []):
        file = snap.attachments.get(str(item.get("id")))
        if file is None:
            report.files.issues.append(
                FileIssue(
                    file=str(item.get("filename")),
                    sha256="",
                    reason="attachment not in the snapshot",
                    links=[f"{plan.label} {record.id}"],
                )
            )
            continue
        link = AssetLink(
            source="airtable",
            source_table=plan.source.name,
            source_row=record.id,
            source_field=cp.source.name,
            target_table=plan.target.name,
            target_row=row["id"],
            target_field=slot_key,
            outcome="",
        )
        if slot_key is None:
            assets.register(
                file,
                link.model_copy(update={"target_field": None, "outcome": "no slot: column not mapped to a slot"}),
                "other",
            )
            continue
        slot: list[str] = row.setdefault(slot_key, [])
        refused = assets.attach(file, link, asset_table_key=plan.target.asset_key, field_key=slot_key, slot=slot)
        if refused is None and len(cp.samples) < 3:
            cp.samples.append(f"{short(file.original_filename)} → {slot_key}")


def _links(
    raw: object,
    cp: ColumnPlan,
    plan: TablePlan,
    row: dict[str, Any],
    record: AirtableRecord,
    result: TablesResult,
    links: dict[str, LinkReport],
) -> None:
    slot = cp.slots[0]
    key = f"{plan.source.name}|{cp.source.name}"
    lr = links.setdefault(key, LinkReport(table=plan.label, column=cp.source.name, target_field=slot.key))
    linked_table = cp.source.linked_table_id or ""
    linked_ids = [str(v) for v in cast(list[Any], raw)]
    resolved: list[str] = []
    for linked_id in linked_ids:
        target = result.record_targets.get((linked_table, linked_id))
        if target is None:
            lr.unresolved.append(
                UnresolvedLink(
                    record_id=record.id, linked_id=linked_id, reason="linked record not migrated or excluded"
                )
            )
        else:
            resolved.append(target)
    if slot.max_links == 1 and len(resolved) > 1:
        listed = {u.linked_id for u in lr.unresolved if u.record_id == record.id}
        lr.unresolved.extend(
            UnresolvedLink(
                record_id=record.id, linked_id=lid, reason="several links into a single-link field; none kept"
            )
            for lid in linked_ids
            if lid not in listed
        )
        return
    if not resolved:
        return
    lr.resolved += len(resolved)
    if slot.typed:
        row[slot.key] = resolved if slot.key.endswith("_ids") else resolved[0]
    else:
        row["custom_links"][slot.key] = resolved
    if len(cp.samples) < 3:
        cp.samples.append(f"{short(linked_ids)} → {short(resolved)}")
