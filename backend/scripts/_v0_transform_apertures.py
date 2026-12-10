"""V0 aperture types → target apertures, project frames/glazings and manufacturer filters.

Project frame/glazing ids are server-minted in the real app (only aperture
picks create them, one per catalog record), so they get symbolic ids here and
are listed in ``id_map.json`` for the loader. A V0 frame or glazing whose name
misses the target catalog lands as a project-only row with V0's values; the
document model accepts that, but the live write surface cannot create it, so
every such miss is a loading blocker reported as a decision.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from features.project_document.document import (
    ApertureElement,
    ApertureElementFrames,
    ApertureOperation,
    ApertureTypeEntry,
    ManufacturerFilters,
    ProjectFrame,
    ProjectGlazing,
)
from scripts._v0_transform_catalog import CatalogResolver, Family
from scripts._v0_transform_envelope import EnvelopeResult, _unique_name
from scripts._v0_transform_ids import row_id, symbolic_frame_id, symbolic_glazing_id
from scripts._v0_transform_models import Exclusion, Report, TableTotal
from scripts._v0_transform_snapshot import Snapshot, V0Element, V0FrameType, V0GlazingType

_SIDES = ("top", "right", "bottom", "left")
_FRAME_KEYS = (
    "name",
    "manufacturer",
    "brand",
    "use",
    "operation",
    "location",
    "mull_type",
    "prefix",
    "suffix",
    "material",
    "width_mm",
    "u_value_w_m2k",
    "psi_g_w_mk",
    "psi_install_w_mk",
    "color",
    "source",
    "comments",
)
_GLAZING_KEYS = ("name", "manufacturer", "brand", "suffix", "u_value_w_m2k", "g_value", "color", "source", "comments")


def _frame_values(frame: V0FrameType) -> dict[str, object]:
    return {"width_mm": frame.width_mm, "u_value_w_m2k": frame.u_value_w_m2k, "psi_g_w_mk": frame.psi_g_w_mk}


def _glazing_values(glazing: V0GlazingType) -> dict[str, object]:
    return {"u_value_w_m2k": glazing.u_value_w_m2k, "g_value": glazing.g_value}


def _build_frames(snap: Snapshot, used: dict[str, int], resolver: CatalogResolver, result: EnvelopeResult) -> None:
    for frame in sorted(snap.frame_types, key=lambda f: f.id):
        if frame.id not in used:
            continue
        target, entry = resolver.resolve("frame_types", frame.id, frame.name, _frame_values(frame))
        entry.used_by = used[frame.id]
        sym = symbolic_frame_id(frame.id)
        if target is not None:
            values: dict[str, Any] = {key: target.get(key) for key in _FRAME_KEYS}
            values["catalog_origin"] = resolver.origin("frame_types", target)
        else:
            values = {key: getattr(frame, key, None) for key in _FRAME_KEYS}
        result.frames.append(ProjectFrame.model_validate({**values, "id": sym}))
        result.symbolic_frames.append(
            {
                "symbolic_id": sym,
                "v0_frame_type_id": frame.id,
                "name": values["name"],
                "catalog_record_id": target["id"] if target is not None else None,
                "loader_action": "pickFrame with this catalog record"
                if target is not None
                else "BLOCKED: no catalog row",
            }
        )


def _build_glazings(snap: Snapshot, used: dict[str, int], resolver: CatalogResolver, result: EnvelopeResult) -> None:
    for glazing in sorted(snap.glazing_types, key=lambda g: g.id):
        if glazing.id not in used:
            continue
        target, entry = resolver.resolve("glazing_types", glazing.id, glazing.name, _glazing_values(glazing))
        entry.used_by = used[glazing.id]
        sym = symbolic_glazing_id(glazing.id)
        if target is not None:
            values: dict[str, Any] = {key: target.get(key) for key in _GLAZING_KEYS}
            values["catalog_origin"] = resolver.origin("glazing_types", target)
        else:
            values = {key: getattr(glazing, key, None) for key in _GLAZING_KEYS}
        result.glazings.append(ProjectGlazing.model_validate({**values, "id": sym}))
        result.symbolic_glazings.append(
            {
                "symbolic_id": sym,
                "v0_glazing_type_id": glazing.id,
                "name": values["name"],
                "catalog_record_id": target["id"] if target is not None else None,
                "loader_action": "pickGlazing with this catalog record"
                if target is not None
                else "BLOCKED: no catalog row",
            }
        )


def _element(
    el: V0Element, frame_type_of: dict[int, str | None], glazing_type_of: dict[int, str | None]
) -> ApertureElement:
    frames = {
        side: symbolic_frame_id(ft) if (ft := frame_type_of.get(getattr(el, f"frame_{side}_id") or -1)) else None
        for side in _SIDES
    }
    glazing_type = glazing_type_of.get(el.glazing_id or -1)
    return ApertureElement(
        id=row_id("aptel", f"v0{el.id}"),
        name=el.name.strip() or "Unnamed",
        row_span=(el.row_number, el.row_number + el.row_span - 1),
        column_span=(el.column_number, el.column_number + el.col_span - 1),
        frames=ApertureElementFrames.model_validate(frames),
        glazing_id=symbolic_glazing_id(glazing_type) if glazing_type else None,
        operation=ApertureOperation.model_validate(el.operation.model_dump()) if el.operation else None,
    )


def build_apertures(snap: Snapshot, resolver: CatalogResolver, result: EnvelopeResult, report: Report) -> None:
    frame_type_of = {f.id: f.frame_type_id for f in snap.element_frames}
    glazing_type_of = {g.id: g.glazing_type_id for g in snap.element_glazings}
    elements: dict[int, list[V0Element]] = defaultdict(list)
    for el in snap.elements:
        elements[el.aperture_id].append(el)
    used_frames: dict[str, int] = defaultdict(int)
    used_glazings: dict[str, int] = defaultdict(int)
    for el in snap.elements:
        for side in _SIDES:
            if ft := frame_type_of.get(getattr(el, f"frame_{side}_id") or -1):
                used_frames[ft] += 1
        if gt := glazing_type_of.get(el.glazing_id or -1):
            used_glazings[gt] += 1
    _build_frames(snap, used_frames, resolver, result)
    _build_glazings(snap, used_glazings, resolver, result)

    seen: set[str] = set()
    total = TableTotal(source="V0 apertures", target="apertures", records_in=len(snap.apertures), rows_out=0)
    for v0 in sorted(snap.apertures, key=lambda a: a.id):
        v0_elements = sorted(elements[v0.id], key=lambda e: (e.row_number, e.column_number, e.id))
        try:
            entry = ApertureTypeEntry(
                id=row_id("apt", f"v0{v0.id}"),
                name=_unique_name(v0.name, seen, report, "Window type"),
                row_heights_mm=v0.row_heights_mm,
                column_widths_mm=v0.column_widths_mm,
                elements=[_element(el, frame_type_of, glazing_type_of) for el in v0_elements],
            )
        except ValueError as exc:
            total.excluded.append(Exclusion(source_id=f"aperture {v0.id} «{v0.name}»", reason=str(exc)))
            continue
        result.apertures.append(entry)
        result.id_map[f"v0.apertures:{v0.id}"] = entry.id
        for el in v0_elements:
            result.id_map[f"v0.aperture_elements:{el.id}"] = row_id("aptel", f"v0{el.id}")
        result.v0_aperture_id[entry.id] = v0.id
    total.rows_out = len(result.apertures)
    report.totals.append(total)
    report.totals.append(
        TableTotal(
            source="V0 aperture_elements",
            target="apertures[].elements",
            records_in=len(snap.elements),
            rows_out=sum(len(a.elements) for a in result.apertures),
        )
    )
    report.totals.append(
        TableTotal(
            source="V0 aperture_frame_types (referenced)",
            target="project_frames (symbolic ids)",
            records_in=len(snap.frame_types),
            rows_out=len(result.frames),
        )
    )
    report.totals.append(
        TableTotal(
            source="V0 aperture_glazing_types (referenced)",
            target="project_glazings (symbolic ids)",
            records_in=len(snap.glazing_types),
            rows_out=len(result.glazings),
        )
    )
    _build_filters(snap, resolver, result, report)


def _server_order(names: Iterable[str]) -> list[str]:
    """One name per spelling ignoring case, sorted by casefold: the order the server stores."""
    seen: dict[str, str] = {}
    for name in sorted(names):
        seen.setdefault(name.casefold(), name)
    return sorted(seen.values(), key=str.casefold)


def _build_filters(snap: Snapshot, resolver: CatalogResolver, result: EnvelopeResult, report: Report) -> None:
    """V0 stores one enabled/disabled row per manufacturer; the target stores allow-lists.

    A family with no V0 rows stays ``None`` (all manufacturers enabled), which is
    what V0 shows when no filter row exists.
    """
    rows = snap.manufacturer_filters
    families: dict[str, Family] = {"frame": "frame_types", "glazing": "glazing_types"}
    respelled: list[str] = []
    unmatched: list[str] = []

    def spelling(kind: str, name: str) -> str:
        """The target filters by exact name, so a V0 name that matches a catalog manufacturer
        case-insensitively takes the catalog's spelling; one that matches nothing is kept as is."""
        catalog_names = resolver.manufacturers(families[kind])
        if name in catalog_names:
            return name
        same = sorted(c for c in catalog_names if c.casefold() == name.casefold())
        if len(same) == 1:
            respelled.append(f"{kind}: «{name}» → «{same[0]}»")
            return same[0]
        unmatched.append(f"{kind}: «{name}»")
        return name

    by_type: dict[str, list[str]] = {
        kind: _server_order(spelling(kind, r.manufacturer) for r in rows if r.filter_type == kind and r.is_enabled)
        for kind in ("frame", "glazing")
    }
    if respelled:
        report.apply(
            "Manufacturer filters",
            "A V0 filter name differs from the catalog's spelling only in case. Use the catalog spelling?",
            "catalog spelling used (engine rule: a case-insensitive match takes the catalog's spelling)",
            items=respelled,
        )
    if unmatched:
        report.warn(
            f"Manufacturer filter names with no catalog manufacturer, kept as entered: {', '.join(unmatched)}. "
            "The target filters by exact name, so they match no catalog row."
        )
    has = {kind: any(r.filter_type == kind for r in rows) for kind in ("frame", "glazing")}
    for kind, picks in (("frame", result.frames), ("glazing", result.glazings)):
        enabled = by_type[kind]
        if not has[kind]:
            continue
        stranded = sorted({str(p.manufacturer) for p in picks if p.manufacturer and p.manufacturer not in enabled})
        if stranded:
            by_type[kind] = _server_order([*enabled, *stranded])
            report.warn(
                f"Manufacturer filter ({kind}): enabled {', '.join(enabled)}, but used {kind}s come from "
                f"{', '.join(stranded)}. The target refuses a filter that leaves out a picked "
                "manufacturer, so these are enabled too."
            )
    if rows:
        result.manufacturer_filters = ManufacturerFilters(
            frame_manufacturers_enabled=by_type["frame"] if has["frame"] else None,
            glazing_manufacturers_enabled=by_type["glazing"] if has["glazing"] else None,
        )
    report.totals.append(
        TableTotal(
            source="V0 project_manufacturer_filters",
            target="manufacturer_filters (one block)",
            records_in=len(rows),
            rows_out=1 if rows else 0,
        )
    )
