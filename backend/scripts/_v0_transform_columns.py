"""Per-column planning and value conversion for Airtable → target DataTables.

A column becomes exactly one of: a built-in field (from the map), a custom
field of the closest type, a link, an attachment slot, or a reported drop.
Formula, lookup and rollup columns are never stored unless the map promotes
them explicitly. Every unit factor comes from the map file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, cast

from features.project_document.custom_fields import CustomFieldType, TableFieldDef
from features.project_document.document import SingleSelectOption
from scripts._v0_transform_ids import custom_field_key, option_id
from scripts._v0_transform_models import ColumnSpec, Conversion, MapFile
from scripts._v0_transform_snapshot import AirtableField
from scripts._v0_transform_targets import TargetTable

ColumnKind = Literal["value", "link", "reverse_link", "attachment", "computed", "empty", "dropped", "unsupported"]
TargetKind = Literal["text", "number", "int", "select", "url", "link", "attachment"]

PALETTE = ("#0ea5e9", "#14b8a6", "#f97316", "#8b5cf6", "#ef4444", "#84cc16", "#6366f1", "#f59e0b", "#64748b", "#ec4899")
_TEXT_TYPES = {"singleLineText", "email", "phoneNumber", "barcode", "date", "dateTime", "multipleSelects"}
_LONG_TYPES = {"multilineText", "richText"}
_NUMBER_TYPES = {"number", "percent", "currency", "duration", "rating"}
_UNIT_TOKEN = re.compile(r"\[([^\]]+)\]\s*$")


def targets_of(spec: ColumnSpec | None) -> list[str]:
    if spec is None or spec.field is None:
        return []
    return [spec.field] if isinstance(spec.field, str) else list(spec.field)


def is_empty(value: object) -> bool:
    return value is None or value == "" or value == []


def unit_token(column_name: str) -> str | None:
    match = _UNIT_TOKEN.search(column_name)
    return match.group(1).strip().upper() if match else None


def convert_number(value: float, conversion: Conversion | None) -> float:
    if conversion is None:
        return value
    # 12 significant digits: far below any measurement precision, and it strips
    # binary noise such as 89.60000000000001 so values read as entered.
    return float(f"{(value + conversion.offset_before) * conversion.factor:.12g}")


def describe(conversion: Conversion | None) -> str:
    if conversion is None:
        return ""
    if conversion.note:
        return conversion.note
    parts = [f"+{conversion.offset_before:g} then " if conversion.offset_before else "", f"×{conversion.factor:g}"]
    return "".join(parts)


@dataclass
class TargetSlot:
    """One target field a column writes to."""

    key: str
    kind: TargetKind
    typed: bool
    conversion: Conversion | None = None
    option_key: str | None = None
    max_links: int | None = None
    link_path: tuple[str, ...] | None = None


@dataclass
class ColumnPlan:
    source: AirtableField
    kind: ColumnKind
    spec: ColumnSpec | None
    slots: list[TargetSlot] = field(default_factory=list)
    custom: TableFieldDef | None = None
    disposition: str = ""
    note: str = ""
    samples: list[str] = field(default_factory=list)
    non_empty: int = 0


def target_kind(table: TargetTable, defs: dict[str, TableFieldDef], key: str) -> TargetKind:
    if key.endswith("_asset_ids"):
        return "attachment"
    fd = defs.get(key)
    annotation = str(table.row_model.model_fields[key].annotation) if table.is_typed(key) else ""
    if fd is None:
        return "number" if "float" in annotation else "text"
    match fd.field_type:
        case CustomFieldType.number:
            return "int" if "int" in annotation and "float" not in annotation else "number"
        case CustomFieldType.single_select:
            return "select"
        case CustomFieldType.url:
            return "url"
        case CustomFieldType.linked_record:
            return "link"
        case _:
            return "text"


def builtin_slot(
    table: TargetTable,
    defs: dict[str, TableFieldDef],
    key: str,
    column: AirtableField,
    spec: ColumnSpec,
    mapfile: MapFile,
) -> tuple[TargetSlot, str]:
    """Resolve one built-in target, its option key and its unit conversion. Returns (slot, problem)."""
    kind = target_kind(table, defs, key)
    slot = TargetSlot(key=key, kind=kind, typed=table.is_typed(key))
    problem = ""
    if kind == "select":
        slot.option_key = table.option_key(key)
    if kind == "link":
        config = defs[key].config
        max_links = config.get("max_links")
        slot.max_links = max_links if isinstance(max_links, int) else None
        path = config.get("target_table_path")
        slot.link_path = tuple(str(p) for p in path) if isinstance(path, list) else None
    if kind in ("number", "int"):
        if spec.conversion is not None:
            slot.conversion = spec.conversion
        else:
            fd = defs.get(key)
            units = fd.config.get("units") if fd is not None else None
            si_unit = str(cast(dict[str, object], units).get("si_unit")) if isinstance(units, dict) else None
            token = spec.unit or unit_token(column.name)
            if si_unit is not None:
                entry = mapfile.units.get(token or "")
                slot.conversion = entry.to.get(si_unit) if entry is not None else None
                if slot.conversion is None:
                    problem = f"no conversion in the map from [{token}] to {si_unit}; value copied unconverted"
    return slot, problem


def custom_type(column: AirtableField, table: TargetTable, values: list[object]) -> CustomFieldType | None:
    """Closest target type for an unmapped column; ``None`` when it has no custom-field form."""
    source_type = column.result_type if column.is_computed else column.type
    if source_type in _NUMBER_TYPES:
        return CustomFieldType.number
    if source_type == "url":
        return CustomFieldType.url
    if source_type in ("singleSelect", "checkbox"):
        # Custom single-select option lists on equipment tables are keyed
        # inconsistently by the target (TARGET-WRITE-SURFACE §1, TESTED); text is safe.
        return CustomFieldType.short_text if table.equipment else CustomFieldType.single_select
    if source_type in _LONG_TYPES:
        return CustomFieldType.long_text
    if source_type in _TEXT_TYPES or source_type in ("singleCollaborator", "multipleCollaborators"):
        too_long = any(isinstance(v, str) and len(v) > 4000 for v in values)
        return CustomFieldType.long_text if too_long else CustomFieldType.short_text
    return None


def unique_display_name(name: str, taken: set[str]) -> str:
    base = name.strip()[:100] or "Untitled"
    candidate, n = base, 2
    while candidate.casefold() in taken:
        candidate = f"{base} (Airtable)" if n == 2 else f"{base} (Airtable {n})"
        n += 1
    taken.add(candidate.casefold())
    return candidate


def make_custom_def(
    column: AirtableField,
    table_name: str,
    ftype: CustomFieldType,
    taken: set[str],
    created_at: datetime,
    config: dict[str, object] | None = None,
    display_name: str | None = None,
) -> TableFieldDef:
    return TableFieldDef(
        field_key=custom_field_key(column.id),
        display_name=unique_display_name(display_name or column.name, taken),
        field_type=ftype,
        config=config or {},
        description=f"Migrated from Airtable «{table_name}» column «{column.name}» ({column.type})."[:280],
        origin="custom",
        created_at=created_at,
    )


def options_from_choices(column: AirtableField, existing: list[SingleSelectOption]) -> list[SingleSelectOption]:
    """Merge a select column's choices into an option list, reusing an option with the same label."""
    out = list(existing)
    labels = {o.label.casefold() for o in out}
    for choice_id, label in column.choices:
        clean = label.strip()
        if not clean or clean.casefold() in labels:
            continue
        labels.add(clean.casefold())
        out.append(
            SingleSelectOption(id=option_id(choice_id), label=clean, color=PALETTE[len(out) % 10], order=len(out))
        )
    return out


def text_of(value: object) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, list):
        return ", ".join(text_of(v) for v in value)
    if isinstance(value, dict):
        item = cast(dict[str, object], value)
        return str(item.get("name") or item.get("email") or item)
    return str(value)


def number_of(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, list) and len(value) == 1:
        return number_of(value[0])
    if isinstance(value, str):
        try:
            return float(value.replace(",", ""))
        except ValueError:
            return None
    return None


def short(value: object, limit: int = 48) -> str:
    text = text_of(value) if not isinstance(value, str) else value
    text = text.replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"
