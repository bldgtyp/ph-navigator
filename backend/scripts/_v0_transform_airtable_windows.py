"""Window types from Airtable unit, frame-type and glazing-type tables (projects with no V0 window types).

Each unit row is one window element: its four frame links, its glazing link,
its operation and its width and height. Units whose names share a stem (the
map's ``group_pattern``) form one window type, placed on a grid by the column
and row numbers in their names. Frames and glazings resolve against the target
catalog by exact name, as V0's own do, and get symbolic ids the loader remaps.

Every column name, the name pattern and the operation labels come from the
map (``MapFile.window_units``); the engine holds none.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import ValidationError

from features.project_document.document import (
    ApertureElement,
    ApertureElementFrames,
    ApertureOperation,
    ApertureTypeEntry,
    ProjectFrame,
    ProjectGlazing,
)
from scripts._v0_transform_apertures import _FRAME_KEYS, _GLAZING_KEYS
from scripts._v0_transform_catalog import CatalogResolver
from scripts._v0_transform_columns import number_of, text_of
from scripts._v0_transform_envelope import EnvelopeResult, _unique_name
from scripts._v0_transform_ids import row_id, symbolic_frame_id, symbolic_glazing_id
from scripts._v0_transform_models import (
    Exclusion,
    InheritedRow,
    InheritedTable,
    Report,
    TableTotal,
    ValueColumn,
    WindowUnitsMap,
)
from scripts._v0_transform_snapshot import AirtableRecord, AirtableTable, Snapshot
from scripts._v0_transform_tables_report import inherited_for

Side = Literal["top", "right", "bottom", "left"]
SIDES: tuple[Side, ...] = ("top", "right", "bottom", "left")
SPAN_TOLERANCE_MM = 1.0
TOPIC = "Airtable windows"


@dataclass
class _Unit:
    record: AirtableRecord
    name: str
    stem: str
    column: int
    row: int
    width_mm: float | None
    height_mm: float | None


@dataclass
class AirtableWindows:
    """What the builder consumed, for table disposal and the report."""

    table_ids: dict[str, str]  # Airtable table id → why it is not migrated as a table
    full: int = 0
    geometry_only: int = 0
    excluded_types: int = 0
    # Copied units, for the report's inherited rows; added after the mapped tables raise their own question.
    inherited: InheritedTable | None = None


def _table(snap: Snapshot, source: Any) -> AirtableTable | None:
    keys = snap.table_key_by_id
    return next((t for t in snap.schema if source.matches(t.name, keys.get(t.id))), None)


def value_of(fields: dict[str, Any], columns: list[ValueColumn]) -> float | None:
    """The first column holding a number, times its factor."""
    for spec in columns:
        number = number_of(fields.get(spec.column))
        if number is not None and math.isfinite(value := number * spec.factor):
            return value
    return None


def _text(fields: dict[str, Any], columns: list[str]) -> str | None:
    for column in columns:
        value = fields.get(column)
        if value is not None and (text := text_of(value).strip()):
            return text
    return None


def _link(fields: dict[str, Any], columns: list[str]) -> list[str]:
    for column in columns:
        value = fields.get(column)
        if isinstance(value, list) and value:
            return [str(v) for v in value]
    return []


def _position(text: str | None) -> int:
    return int(text) if text else 1


def _units(records: list[AirtableRecord], wmap: WindowUnitsMap) -> list[_Unit]:
    pattern = re.compile(wmap.group_pattern)
    out: list[_Unit] = []
    for record in records:
        name = _text(record.fields, [wmap.unit_name]) or record.id
        match = pattern.match(name)
        groups = match.groupdict() if match else {}
        out.append(
            _Unit(
                record=record,
                name=name,
                stem=(groups.get("type") or name).strip() or name,
                column=_position(groups.get("column")),
                row=_position(groups.get("row")),
                width_mm=value_of(record.fields, wmap.width_mm),
                height_mm=value_of(record.fields, wmap.height_mm),
            )
        )
    return out


def _single(values: list[float], what: str) -> float:
    """One grid dimension; units that disagree cannot tile a rectangle, so their type is excluded."""
    first = values[0]
    if max(values) - min(values) > SPAN_TOLERANCE_MM:
        raise ValueError(f"{what} differs between units ({', '.join(f'{v:g}' for v in values)} mm)")
    return first


def _grid(
    units: list[_Unit], first_row: str
) -> tuple[list[float], list[float], dict[str, tuple[tuple[int, int], tuple[int, int]]]]:
    """Row heights, column widths and each unit's (row span, column span), target rows numbered from the top.

    Columns and rows are numbered from the names. In Airtable's row order a unit
    spans its column up to the row before the next unit in that column; the
    spans are then flipped when row 1 is the bottom row. A unit spanning rows
    must be as tall as they are, and units sharing a row or column must agree
    on its size. Raises ``ValueError`` with the reason when no grid fits.
    """
    seen: set[tuple[int, int]] = set()
    for unit in units:
        if (unit.column, unit.row) in seen:
            raise ValueError(f"two units at column {unit.column}, row {unit.row}")
        seen.add((unit.column, unit.row))
        if unit.width_mm is None or unit.height_mm is None or unit.width_mm <= 0 or unit.height_mm <= 0:
            raise ValueError(f"unit «{unit.name}» has no width or height")
    columns = sorted({u.column for u in units})
    numbers = sorted({u.row for u in units})
    last = len(numbers) - 1
    col_index = {c: i for i, c in enumerate(columns)}
    position = {r: i for i, r in enumerate(numbers)}

    def target(lo: int, hi: int) -> tuple[int, int]:
        return (last - hi, last - lo) if first_row == "bottom" else (lo, hi)

    spans: dict[str, tuple[tuple[int, int], tuple[int, int]]] = {}
    by_column: dict[int, list[_Unit]] = defaultdict(list)
    for unit in units:
        by_column[col_index[unit.column]].append(unit)
    for c, members in by_column.items():
        members.sort(key=lambda u: u.row)
        for i, unit in enumerate(members):
            hi = position[members[i + 1].row] - 1 if i + 1 < len(members) else last
            spans[unit.record.id] = (target(position[unit.row], hi), (c, c))
    label = {target(i, i)[0]: number for number, i in position.items()}
    heights: list[float] = []
    for r in range(len(numbers)):
        exact = [u.height_mm or 0.0 for u in units if spans[u.record.id][0] == (r, r)]
        if not exact:
            raise ValueError(f"no unit gives the height of row {label[r]}")
        heights.append(_single(exact, f"row {label[r]} height"))
    widths = [
        _single([u.width_mm or 0.0 for u in by_column[c]], f"column {columns[c]} width") for c in range(len(columns))
    ]
    for unit in units:
        (start, end), _ = spans[unit.record.id]
        spanned = sum(heights[start : end + 1])
        if end > start and abs(spanned - (unit.height_mm or 0.0)) > SPAN_TOLERANCE_MM:
            raise ValueError(
                f"unit «{unit.name}» is {unit.height_mm:g} mm tall but spans rows summing to {spanned:g} mm"
            )
    return heights, widths, spans


def _frame_values(fields: dict[str, Any], wmap: WindowUnitsMap) -> dict[str, object]:
    return {
        "width_mm": value_of(fields, wmap.frame_width_mm),
        "u_value_w_m2k": value_of(fields, wmap.frame_u_value),
        "psi_g_w_mk": value_of(fields, wmap.frame_psi_g),
    }


def _glazing_values(fields: dict[str, Any], wmap: WindowUnitsMap) -> dict[str, object]:
    return {"u_value_w_m2k": value_of(fields, wmap.glazing_u_value), "g_value": value_of(fields, wmap.glazing_g_value)}


def _products(
    snap: Snapshot,
    table: AirtableTable,
    used: dict[str, int],
    family: Literal["frame_types", "glazing_types"],
    wmap: WindowUnitsMap,
    resolver: CatalogResolver,
    env: EnvelopeResult,
    report: Report,
) -> dict[str, str]:
    """Project frames or glazings for the records the units use.

    Returns each built symbolic id → the row the units point at. Records that resolve to one
    catalog row become one project row (the server would merge their picks), so later ones
    point at the first.
    """
    frames = family == "frame_types"
    records = {r.id: r for r in snap.records(table.id) or []}
    built: dict[str, str] = {}
    by_catalog: dict[str, str] = {}
    for record_id in sorted(used):
        record = records.get(record_id)
        if record is None:
            report.warn(f"«{table.name}» record {record_id} is linked from a window unit but not in the snapshot.")
            continue
        fields = record.fields
        name = _text(fields, [wmap.frame_name if frames else wmap.glazing_name]) or record_id
        values = _frame_values(fields, wmap) if frames else _glazing_values(fields, wmap)
        target, entry = resolver.resolve(family, record_id, name, values)
        entry.used_by = used[record_id]
        sym = symbolic_frame_id(record_id) if frames else symbolic_glazing_id(record_id)
        keys = _FRAME_KEYS if frames else _GLAZING_KEYS
        if target is not None and (first := by_catalog.get(target["id"])) is not None:
            built[sym] = first
            continue
        if target is not None:
            row: dict[str, Any] = {key: target.get(key) for key in keys}
            row["catalog_origin"] = resolver.origin(family, target)
        else:
            manufacturer = _text(fields, wmap.frame_manufacturer if frames else wmap.glazing_manufacturer)
            row = {"name": name, "manufacturer": manufacturer, **values}
        try:
            if frames:
                env.frames.append(ProjectFrame.model_validate({**row, "id": sym}))
            else:
                env.glazings.append(ProjectGlazing.model_validate({**row, "id": sym}))
        except ValueError as exc:
            report.warn(f"«{table.name}» «{name}» cannot be a project {family[:-6]}: {exc}; units leave it empty.")
            continue
        (env.symbolic_frames if frames else env.symbolic_glazings).append(
            {
                "symbolic_id": sym,
                "airtable_record_id": record_id,
                "name": row["name"],
                "catalog_record_id": target["id"] if target is not None else None,
                "loader_action": f"pick{'Frame' if frames else 'Glazing'} with this catalog record"
                if target is not None
                else "BLOCKED: no catalog row",
            }
        )
        built[sym] = sym
        if target is not None:
            by_catalog[target["id"]] = sym
    return built


def _operation(fields: dict[str, Any], wmap: WindowUnitsMap, unknown: set[str]) -> ApertureOperation | None:
    label = _text(fields, wmap.operation)
    if label is None:
        return None
    by_label = {k.strip().casefold(): v for k, v in wmap.operations.items()}
    if label.casefold() not in by_label:
        unknown.add(label)
        return None
    spec = by_label[label.casefold()]
    return ApertureOperation.model_validate(spec.model_dump()) if spec is not None else None


def _element(unit: _Unit, span: Any, wmap: WindowUnitsMap, refs: _Refs | None) -> ApertureElement:
    """One unit as an element; ``refs`` None builds the geometry only (the coverage check needs no products)."""
    fields = unit.record.fields
    sides: dict[str, str | None] = dict.fromkeys(SIDES)
    glazing: str | None = None
    operation: ApertureOperation | None = None
    if refs is not None:
        for side in SIDES:
            links = _link(fields, wmap.sides.get(side, []))
            sym = symbolic_frame_id(links[0]) if links else None
            sides[side] = refs.frames.get(sym) if sym else None
            if len(links) > 1:
                refs.several_links.append(f"«{unit.name}» {side}")
        links = _link(fields, wmap.glazing)
        glazing = symbolic_glazing_id(links[0]) if links else None
        if len(links) > 1:
            refs.several_links.append(f"«{unit.name}» glazing")
        glazing = refs.glazings.get(glazing) if glazing else None
        operation = _operation(fields, wmap, refs.unknown_ops)
    row_span, column_span = span
    return ApertureElement(
        id=row_id("aptel", f"at{unit.record.id}"),
        name=unit.name,
        row_span=row_span,
        column_span=column_span,
        frames=ApertureElementFrames.model_validate(sides),
        glazing_id=glazing,
        operation=operation,
    )


@dataclass
class _Refs:
    frames: dict[str, str]
    glazings: dict[str, str]
    unknown_ops: set[str]
    several_links: list[str]


@dataclass
class _Planned:
    stem: str
    members: list[_Unit]
    heights: list[float]
    widths: list[float]
    spans: dict[str, tuple[tuple[int, int], tuple[int, int]]]

    def entry(self, name: str, wmap: WindowUnitsMap, refs: _Refs | None) -> ApertureTypeEntry:
        ordered = sorted(self.members, key=lambda u: (self.spans[u.record.id], u.record.id))
        return ApertureTypeEntry(
            id=row_id("apt", f"at{min(u.record.id for u in self.members)}"),
            name=name,
            row_heights_mm=self.heights,
            column_widths_mm=self.widths,
            elements=[_element(u, self.spans[u.record.id], wmap, refs) for u in ordered],
        )


def build_airtable_windows(
    snap: Snapshot,
    wmap: WindowUnitsMap,
    first_row: Literal["top", "bottom"],
    resolver: CatalogResolver,
    env: EnvelopeResult,
    inherited_doc: dict[str, Any],
    exclude_records: dict[str, str],
    report: Report,
) -> AirtableWindows | None:
    """Window types from the unit table; ``None`` when the snapshot has no such table.

    Geometry first: a type whose grid does not tile is excluded before its
    frames and glazings are resolved, so the report asks only about products a
    built type uses.
    """
    units_table = _table(snap, wmap.units)
    if units_table is None:
        return None
    frame_table = _table(snap, wmap.frames)
    glazing_table = _table(snap, wmap.glazings)
    listed = snap.records(units_table.id)
    if listed is None:
        report.warn(f"«{units_table.name}» is in the schema but has no records file in the snapshot.")
    every = sorted(listed or [], key=lambda r: r.id)
    records = [r for r in every if r.id not in exclude_records]
    consumed = {units_table.id: "window types built from these rows (apertures)"}
    for table in (frame_table, glazing_table):
        if table is not None:
            consumed[table.id] = "project frames and glazings built from the rows the window units use"
    result = AirtableWindows(table_ids=consumed)
    total = TableTotal(source=f"«{units_table.name}»", target="apertures", records_in=len(every), rows_out=0)
    total.excluded.extend(
        Exclusion(source_id=r.id, reason=f"excluded by override: {exclude_records[r.id]}")
        for r in every
        if r.id in exclude_records
    )
    excluded_items: list[str] = []

    groups: dict[str, list[_Unit]] = defaultdict(list)
    for unit in _units(records, wmap):
        groups[unit.stem].append(unit)
    planned: list[_Planned] = []
    for stem in sorted(groups, key=lambda s: (s.casefold(), s)):
        members = groups[stem]
        try:
            heights, widths, spans = _grid(members, first_row)
            plan = _Planned(stem, members, heights, widths, spans)
            plan.entry(stem, wmap, None)  # the coverage check, before any product is resolved
        except ValidationError as exc:
            reason = "; ".join(str(err["msg"]) for err in exc.errors())[:300]
        except ValueError as exc:
            reason = str(exc)
        else:
            reason = ""
        if reason:
            total.excluded.extend(Exclusion(source_id=u.record.id, reason=f"«{stem}»: {reason}") for u in members)
            excluded_items.append(f"«{stem}» ({len(members)} units): {reason}")
            result.excluded_types += 1
            continue
        planned.append(plan)

    used_frames: dict[str, int] = defaultdict(int)
    used_glazings: dict[str, int] = defaultdict(int)
    for unit in (u for plan in planned for u in plan.members):
        for side in SIDES:
            for link in _link(unit.record.fields, wmap.sides.get(side, []))[:1]:
                used_frames[link] += 1
        for link in _link(unit.record.fields, wmap.glazing)[:1]:
            used_glazings[link] += 1
    for used, table, kind in ((used_frames, frame_table, "frame"), (used_glazings, glazing_table, "glazing")):
        if used and table is None:
            report.warn(
                f"Window units link {len(used)} {kind} records, but the map's {kind} table is not in the snapshot."
            )
    refs = _Refs(
        frames=_products(snap, frame_table, used_frames, "frame_types", wmap, resolver, env, report)
        if frame_table
        else {},
        glazings=_products(snap, glazing_table, used_glazings, "glazing_types", wmap, resolver, env, report)
        if glazing_table
        else {},
        unknown_ops=set(),
        several_links=[],
    )

    seen: set[str] = {a.name.strip().casefold() for a in env.apertures}
    multi_row: list[str] = []
    for plan in planned:
        entry = plan.entry(_unique_name(plan.stem, seen, report, "Window type"), wmap, refs)
        env.apertures.append(entry)
        for unit in plan.members:
            env.id_map[f"airtable.{units_table.id}:{unit.record.id}"] = row_id("aptel", f"at{unit.record.id}")
        if len(plan.heights) > 1:
            top = next(e for e in entry.elements if e.row_span[0] == 0)
            top_frame = next((f.name for f in env.frames if f.id == top.frames.top), "no frame")
            multi_row.append(
                f"«{entry.name}»: {len(plan.heights)} rows; top row «{top.name}», its top frame «{top_frame}»"
            )
        sides = lambda e: (e.frames.top, e.frames.right, e.frames.bottom, e.frames.left)  # noqa: E731
        if all(e.glazing_id and all(sides(e)) for e in entry.elements):
            result.full += 1
        else:
            result.geometry_only += 1
    total.rows_out = len(planned)
    report.totals.append(total)
    installs = sum(1 for p in planned for u in p.members if _link(u.record.fields, wmap.install_columns))
    _report(result, first_row, multi_row, refs, installs, excluded_items, report)
    result.inherited = _inherited(
        snap,
        units_table,
        every,
        {u.record.id for p in planned for u in p.members},
        exclude_records,
        inherited_doc,
        wmap,
        report,
    )
    return result


def _inherited(
    snap: Snapshot,
    units_table: AirtableTable,
    every: list[AirtableRecord],
    built: set[str],
    exclude_records: dict[str, str],
    inherited_doc: dict[str, Any],
    wmap: WindowUnitsMap,
    report: Report,
) -> InheritedTable | None:
    """Units identical to another project's: returned for the inherited rows, asked when any is built."""
    flags = inherited_for(inherited_doc, snap.project.bt_number, units_table.id)
    rows = [
        InheritedRow(
            record_id=r.id,
            label=_text(r.fields, [wmap.unit_name]) or r.id,
            identical_in=sorted(flags[r.id]["identical_in"]),
            excluded=r.id in exclude_records,
        )
        for r in every
        if (flags.get(r.id) or {}).get("identical_in")
    ]
    if not rows:
        return None
    loaded = [row for row in rows if row.record_id in built]
    if loaded:
        others = sorted({p for row in loaded for p in row.identical_in})
        report.decide(
            TOPIC,
            f"{len(loaded)} of the window units built are identical to units in project(s) {', '.join(others)}: "
            "the base may hold another project's windows. Load them as this project's? (record ids under "
            "exclude_records in map-override.json to leave them out)",
            key="airtable_windows:inherited",
        )
    return InheritedTable(table=f"«{units_table.name}»", rows=rows)


def _report(
    result: AirtableWindows,
    first_row: str,
    multi_row: list[str],
    refs: _Refs,
    installs: int,
    excluded_items: list[str],
    report: Report,
) -> None:
    report.apply(
        TOPIC,
        "V0 holds no window types for this project; build them from the Airtable window units?",
        f"{result.full + result.geometry_only} window types built: {result.full} with "
        f"a frame on every side and a glazing on every element, {result.geometry_only} geometry only (some frame or "
        f"glazing missing); {result.excluded_types} types excluded (listed under the units table's totals)",
    )
    if result.excluded_types:
        report.decide(
            TOPIC,
            f"{result.excluded_types} window types cannot be built from the Airtable rows. Load the project without "
            "them, or correct the rows in Airtable and re-read before the load?",
            items=excluded_items,
            key="airtable_windows:excluded",
        )
    if multi_row:
        report.decide(
            TOPIC,
            f"Window rows: these types have more than one row, numbered from the {first_row} in Airtable (map "
            "window_units.first_row; per project map-override.json window_units_first_row). Is that this base's "
            "order? The top row's top frame should be a head.",
            items=multi_row,
            key="airtable_windows:first_row",
        )
    if refs.unknown_ops:
        labels = ", ".join(f"«{o}»" for o in sorted(refs.unknown_ops))
        report.warn(f"Window operations with no map entry, left fixed: {labels}.")
    if refs.several_links:
        report.warn(f"Window units with several frames on one side (first kept): {', '.join(refs.several_links)}.")
    if installs:
        report.warn(
            f"{installs} window units link install psi rows; install types are not assigned to elements "
            "(every element keeps the project default)."
        )
