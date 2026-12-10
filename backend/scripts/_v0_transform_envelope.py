"""V0 relational envelope + windows → target assemblies, materials, frames, glazings, apertures.

Conventions carried across, both verified against the two code bases:

- Layer order: V0 ``layers`` are ordered by ``order`` and ``first_layer_outside``
  means index 0 faces outdoors (V0 ``Assembly.layers_outside_to_inside``). The
  target's ``Assembly.layers_outside_to_inside`` reads ``order`` the same way,
  so orientation and order copy straight across; no reversal.
- Window grid: V0 ``row_number``/``column_number`` are 0-indexed starts and
  ``row_span``/``col_span`` are counts (V0 ``window_u_value._element_width``);
  the target stores inclusive ``(start, end)`` spans.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from features.project_document.document import (
    ApertureTypeEntry,
    Assembly,
    AssemblyLayer,
    AssemblySegment,
    ManufacturerFilters,
    ProjectFrame,
    ProjectGlazing,
    ProjectMaterial,
)
from scripts._v0_transform_assets import AssetCollector, AssetLink
from scripts._v0_transform_catalog import CatalogResolver
from scripts._v0_transform_ids import row_id
from scripts._v0_transform_models import AssemblyOverride, AssemblyRules, Exclusion, Report, TableTotal
from scripts._v0_transform_snapshot import Snapshot, V0Layer, V0Material, V0Segment


@dataclass
class EnvelopeResult:
    assemblies: list[Assembly] = field(default_factory=list)
    materials: list[ProjectMaterial] = field(default_factory=list)
    frames: list[ProjectFrame] = field(default_factory=list)
    glazings: list[ProjectGlazing] = field(default_factory=list)
    apertures: list[ApertureTypeEntry] = field(default_factory=list)
    manufacturer_filters: ManufacturerFilters | None = None
    id_map: dict[str, str] = field(default_factory=dict)
    v0_assembly_id: dict[str, int] = field(default_factory=dict)
    v0_aperture_id: dict[str, int] = field(default_factory=dict)
    v0_outside_inside: dict[str, tuple[str, str]] = field(default_factory=dict)
    symbolic_frames: list[dict[str, Any]] = field(default_factory=list)
    symbolic_glazings: list[dict[str, Any]] = field(default_factory=list)


def argb_to_hex(argb: str | None) -> str | None:
    """V0 stores colours as ``"a,r,g,b"``; the target stores ``#rrggbb``."""
    if not argb:
        return None
    parts = [int(p) for p in argb.split(",")]
    return "#{:02x}{:02x}{:02x}".format(*parts[1:4]) if len(parts) == 4 else None


def _unique_name(name: str, seen: set[str], report: Report, kind: str) -> str:
    candidate, n = name, 2
    while candidate.strip().casefold() in seen:
        candidate, n = f"{name} ({n})", n + 1
    if candidate != name:
        report.warn(f"{kind} name «{name}» duplicates another (case-insensitive); renamed to «{candidate}».")
    seen.add(candidate.strip().casefold())
    return candidate


def _material_status(statuses: set[str], rules: AssemblyRules, name: str, report: Report) -> str:
    mapped = {rules.specification_status.get(s, "needed") for s in statuses}
    chosen = next((s for s in rules.status_precedence if s in mapped), "needed")
    if len(mapped) > 1:
        report.warn(
            f"Material «{name}»: V0 segments disagree on specification status {', '.join(sorted(statuses))}; "
            f"the target holds one status per material, set to «{chosen}» by the map's precedence."
        )
    return chosen


def _material_values(material: V0Material) -> dict[str, object]:
    return {
        "category": material.category,
        "conductivity_w_mk": material.conductivity_w_mk,
        "density_kg_m3": material.density_kg_m3,
        "specific_heat_j_kgk": material.specific_heat_j_kgk,
        "emissivity": material.emissivity,
        "color": argb_to_hex(material.argb_color),
    }


def _build_materials(
    snap: Snapshot, rules: AssemblyRules, resolver: CatalogResolver, assets: AssetCollector, report: Report
) -> tuple[list[ProjectMaterial], dict[str, str]]:
    layer_ids = {layer.id for layer in snap.layers}
    statuses: dict[str, set[str]] = defaultdict(set)
    usage: dict[str, int] = defaultdict(int)
    for segment in snap.segments:
        if segment.material_id and segment.layer_id in layer_ids:
            statuses[segment.material_id].add(segment.specification_status or "")
            usage[segment.material_id] += 1
    material_of_segment = {s.id: s.material_id for s in snap.segments}
    datasheets: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for sheet in snap.datasheets:
        if (material_id := material_of_segment.get(sheet.segment_id)) is not None:
            datasheets[material_id].append((sheet.id, sheet.segment_id))
    bucket_by_row = {f.v0_row_id: f for f in snap.bucket if f.kind == "datasheet"}

    out: list[ProjectMaterial] = []
    ids: dict[str, str] = {}
    for material in sorted(snap.materials, key=lambda m: m.id):
        if material.id not in usage:
            continue
        target, entry = resolver.resolve("materials", material.id, material.name, _material_values(material))
        entry.used_by = usage[material.id]
        pmat_id = row_id("pmat", material.id)
        ids[material.id] = pmat_id
        if target is not None:
            values: dict[str, Any] = {
                key: target.get(key)
                for key in (
                    "name",
                    "category",
                    "density_kg_m3",
                    "specific_heat_j_kgk",
                    "conductivity_w_mk",
                    "emissivity",
                    "air_permeance_l_s_m2_at_75pa",
                    "vapor_diffusion_resistance_mu",
                    "vapor_sd_equivalent_m",
                    "color",
                    "source",
                    "url",
                    "comments",
                )
            }
            values["catalog_origin"] = resolver.origin("materials", target)
        else:
            values = {"name": material.name, **_material_values(material)}
            values["category"] = material.category or "Other"
        slot: list[str] = []
        for sheet_id, segment_id in sorted(datasheets.get(material.id, [])):
            file = bucket_by_row.get(sheet_id)
            link = AssetLink(
                source="v0_bucket",
                source_table="material_datasheets",
                source_row=str(sheet_id),
                source_field=f"segment {segment_id}",
                target_table="project_materials",
                target_row=pmat_id,
                target_field="datasheet_asset_ids",
                outcome="",
            )
            if file is None:
                report.warn(f"V0 datasheet row {sheet_id} has no file in the snapshot bucket.")
                continue
            if (
                reason := assets.attach(
                    file, link, asset_table_key="project_materials", field_key="datasheet_asset_ids", slot=slot
                )
            ) is not None:
                report.warn(f"Datasheet {file.original_filename} not attached to «{material.name}»: {reason}.")
        spec_status = _material_status(statuses[material.id], rules, material.name, report)
        not_required = not slot and spec_status in rules.datasheet_not_required_for
        out.append(
            ProjectMaterial.model_validate(
                {
                    **values,
                    "id": pmat_id,
                    "specification_status": spec_status,
                    "datasheet_asset_ids": slot,
                    "datasheet_status": "complete" if slot else "na" if not_required else "needed",
                    "datasheet_not_required": not_required,
                }
            )
        )
    for thumb in (f for f in snap.bucket if f.kind != "datasheet"):
        assets.register(
            thumb,
            AssetLink(
                source="v0_bucket",
                source_table="material_datasheets",
                source_row=str(thumb.v0_row_id),
                source_field=thumb.kind,
                outcome="not migrated: V0 thumbnail; the target renders its own previews",
            ),
            "other",
        )
    return out, ids


def build_assemblies(
    snap: Snapshot,
    rules: AssemblyRules,
    overrides: dict[str, AssemblyOverride],
    resolver: CatalogResolver,
    assets: AssetCollector,
    report: Report,
) -> EnvelopeResult:
    result = EnvelopeResult()
    materials, material_ids = _build_materials(snap, rules, resolver, assets, report)
    result.materials = materials
    result.id_map.update({f"v0.assembly_materials:{key}": value for key, value in material_ids.items()})
    material_names = {m.id: m.name for m in snap.materials}
    layers_by_assembly: dict[int, list[V0Layer]] = defaultdict(list)
    for layer in snap.layers:
        layers_by_assembly[layer.assembly_id].append(layer)
    segments_by_layer: dict[int, list[V0Segment]] = defaultdict(list)
    for segment in snap.segments:
        segments_by_layer[segment.layer_id].append(segment)

    seen: set[str] = set()
    choices: list[str] = []
    total = TableTotal(source="V0 assemblies", target="assemblies", records_in=len(snap.assemblies), rows_out=0)
    for v0 in sorted(snap.assemblies, key=lambda a: a.id):
        prefix = v0.name.split("-", 1)[0].strip().upper()
        layers: list[AssemblyLayer] = []
        ordered = sorted(layers_by_assembly[v0.id], key=lambda item: (item.order, item.id))
        for index, layer in enumerate(ordered):
            segments = [
                AssemblySegment(
                    id=row_id("seg", f"v0{segment.id}"),
                    order=position,
                    width_mm=segment.width_mm,
                    is_continuous_insulation=segment.is_continuous_insulation,
                    steel_stud_spacing_mm=segment.steel_stud_spacing_mm,
                    project_material_id=material_ids.get(segment.material_id or ""),
                    use_site_notes=segment.notes,
                )
                for position, segment in enumerate(sorted(segments_by_layer[layer.id], key=lambda s: (s.order, s.id)))
            ]
            for segment in sorted(segments_by_layer[layer.id], key=lambda s: s.id):
                result.id_map[f"v0.assembly_layer_segments:{segment.id}"] = row_id("seg", f"v0{segment.id}")
            layers.append(
                AssemblyLayer(
                    id=row_id("lyr", f"v0{layer.id}"), order=index, thickness_mm=layer.thickness_mm, segments=segments
                )
            )
            result.id_map[f"v0.assembly_layers:{layer.id}"] = row_id("lyr", f"v0{layer.id}")
        pick = overrides.get(str(v0.id)) or overrides.get(v0.name) or AssemblyOverride()
        guessed_type = rules.type_by_name_prefix.get(prefix, rules.default_type)
        asm_type = pick.type or guessed_type
        exterior = pick.exterior_condition or rules.exterior_condition
        choices.append(
            f"«{v0.name}»: type {asm_type} ({'override' if pick.type else 'from name prefix'}), exterior "
            f"{exterior} ({'override' if pick.exterior_condition else 'map default'})"
        )
        try:
            assembly = Assembly.model_validate(
                {
                    "id": row_id("asm", f"v0{v0.id}"),
                    "name": _unique_name(v0.name, seen, report, "Assembly"),
                    "type": asm_type,
                    "orientation": v0.orientation,
                    "exterior_condition": exterior,
                    "layers": layers,
                }
            )
        except ValueError as exc:
            total.excluded.append(Exclusion(source_id=f"assembly {v0.id} «{v0.name}»", reason=str(exc)))
            continue
        result.assemblies.append(assembly)
        result.id_map[f"v0.assemblies:{v0.id}"] = assembly.id
        result.v0_assembly_id[assembly.id] = v0.id
        if v0.orientation == "last_layer_outside":
            ordered = list(reversed(ordered))

        def _first_material(layer_id: int) -> str:
            segs = sorted(segments_by_layer[layer_id], key=lambda s: (s.order, s.id))
            return material_names.get(segs[0].material_id or "", "n/a") if segs else "n/a"

        result.v0_outside_inside[assembly.id] = (
            (_first_material(ordered[0].id), _first_material(ordered[-1].id)) if ordered else ("n/a", "n/a")
        )
    total.rows_out = len(result.assemblies)
    report.totals.append(total)
    report.totals.append(
        TableTotal(
            source="V0 assembly_layers",
            target="assemblies[].layers",
            records_in=len(snap.layers),
            rows_out=sum(len(a.layers) for a in result.assemblies),
        )
    )
    report.totals.append(
        TableTotal(
            source="V0 assembly_layer_segments",
            target="assemblies[].layers[].segments",
            records_in=len(snap.segments),
            rows_out=sum(len(layer.segments) for a in result.assemblies for layer in a.layers),
        )
    )
    report.totals.append(
        TableTotal(
            source="V0 assembly_materials (referenced)",
            target="project_materials",
            records_in=len(snap.materials),
            rows_out=len(result.materials),
        )
    )
    report.totals.append(
        TableTotal(
            source="V0 material_datasheets",
            target="project_materials datasheet slots (distinct files)",
            records_in=len(snap.datasheets),
            rows_out=len({asset for m in result.materials for asset in m.datasheet_asset_ids}),
        )
    )
    report.decide(
        "Assemblies",
        "V0 stores no assembly type or exterior condition; the bundle sets them as listed. Confirm or correct each "
        '(map-override.json: assemblies → {"<V0 name or id>": {"type": ..., "exterior_condition": ...}}). '
        "Floors on grade and below-grade walls are probably not outdoor_air. Both affect only the surface films "
        "(the with-films R), not the construction R checked against V0.",
        items=choices,
    )
    _material_status_decision(result.materials, rules, report)
    return result


def _material_status_decision(materials: list[ProjectMaterial], rules: AssemblyRules, report: Report) -> None:
    mapping = ", ".join(f"{k}→{v}" for k, v in sorted(rules.specification_status.items()))
    report.decide(
        "Evidence status",
        f"Confirm the V0 → target status mapping. V0 segment specification_status maps to the material's "
        f"specification_status ({mapping}; segments that disagree take the first of "
        f"{', '.join(rules.status_precedence)}). Datasheet status: complete where a V0 datasheet file is attached; "
        "na with datasheet_not_required where the specification status is "
        f"{', '.join(rules.datasheet_not_required_for)}; "
        "otherwise needed. Not migrated from anywhere, the target's defaults for a new row: photo_status on every "
        "segment; specification, datasheet and photo status on project frames and glazings; photo status and "
        "datasheet status (needed unless a file is attached) on equipment rows.",
        items=[
            f"«{m.name}»: specification {m.specification_status}, datasheet {m.datasheet_status}"
            + (" (not required)" if m.datasheet_not_required else "")
            for m in sorted(materials, key=lambda m: m.name)
        ],
    )
