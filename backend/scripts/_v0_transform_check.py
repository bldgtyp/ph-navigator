"""Computed-value check: target calculators on the bundle vs the values V0 computed.

V0's assembly R excludes surface films (its ``thermal_resistance`` module says
so), so it is compared with the target's film-free construction R; the
target's with-films R is shown beside it. To attribute differences rather than
guess, each assembly is also computed by the target with V0's own material
conductivities: where that column equals V0, the whole difference is catalog
rounding. Window U-values use the target's cache-free ISO 10077-1 terms.

R and U do not change when a layer stack or a window grid is flipped, so the
outermost/innermost material is reported per assembly. Grid direction was
checked by reading both apps (see ``GRID_NOTE``).
"""

from __future__ import annotations

from features.aperture_u_value.service import calculate_aperture_u_value_terms
from features.envelope.membranes import is_membrane_material
from features.envelope.thermal import calculate_assembly_thermal, calculate_construction_thermal
from features.project_document.document import Assembly, ProjectDocumentTables, ProjectDocumentV1, ProjectMaterial
from scripts._v0_transform_envelope import EnvelopeResult
from scripts._v0_transform_models import ApertureCheck, AssemblyCheck, Report
from scripts._v0_transform_snapshot import Snapshot

TOLERANCE_PCT = 0.5
GRID_NOTE = (
    "Window grid direction: V0 draws row_number 0 as the top CSS grid row and column_number 0 as the left column "
    "(V0 frontend ApertureElement.Container); the target treats row 0 as top and column 0 as left "
    "(apertures/edge_classification.py). Indices copy across unchanged; spans become inclusive (start, start+count-1)."
)


def _diff(v0: float | None, new: float | None) -> tuple[float | None, float | None, bool]:
    if v0 is None or new is None:
        return None, None, True
    abs_diff = new - v0
    pct = abs_diff / v0 * 100 if v0 else None
    return round(abs_diff, 6), None if pct is None else round(pct, 3), pct is None or abs(pct) > TOLERANCE_PCT


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 6)


def _v0_conductivity_materials(
    materials: dict[str, ProjectMaterial], env: EnvelopeResult, snap: Snapshot
) -> dict[str, ProjectMaterial]:
    v0_k = {m.id: m.conductivity_w_mk for m in snap.materials}
    out = dict(materials)
    for source, pmat_id in env.id_map.items():
        if source.startswith("v0.assembly_materials:") and pmat_id in out:
            k = v0_k.get(source.split(":", 1)[1])
            if k is not None and k > 0:
                out[pmat_id] = out[pmat_id].model_copy(update={"conductivity_w_mk": k})
    return out


def _end_names(assembly: Assembly, materials: dict[str, ProjectMaterial]) -> tuple[str, str]:
    ordered = assembly.layers_outside_to_inside()

    def name(layer_index: int) -> str:
        segment = ordered[layer_index].segments[0]
        material = materials.get(segment.project_material_id or "")
        return material.name if material else "n/a"

    return (name(0), name(-1)) if ordered else ("n/a", "n/a")


def check_assemblies(doc: ProjectDocumentV1, env: EnvelopeResult, snap: Snapshot, report: Report) -> None:
    materials = {m.id: m for m in doc.tables.project_materials}
    with_v0_k = _v0_conductivity_materials(materials, env, snap)
    for assembly in doc.tables.assemblies:
        v0_id = env.v0_assembly_id.get(assembly.id)
        v0 = snap.assembly_computed(v0_id) if v0_id is not None else None
        construction = calculate_construction_thermal(assembly, materials)
        new_r = construction.r_construction_m2k_w
        v0_r = v0.r_effective_si if v0 is not None and v0.is_valid else None
        abs_diff, pct, flagged = _diff(v0_r, new_r)
        steel = any(s.steel_stud_spacing_mm for layer in assembly.layers for s in layer.segments)
        membranes = sorted(
            {
                m.name
                for layer in assembly.layers
                for s in layer.segments
                if (m := materials.get(s.project_material_id or "")) is not None and is_membrane_material(m)
            }
        )
        notes: list[str] = []
        if steel:
            notes.append("steel stud: V0 derates the stud layer by AISI S250-21 (16 in, 43 mil); the target does not")
        if membranes:
            notes.append(f"membrane layers carry no R in the target: {', '.join(membranes)}")
        if v0 is None:
            notes.append("no V0 value in the snapshot")
        elif not v0.is_valid:
            notes.append(f"V0 result invalid: {'; '.join(v0.warnings)}")
        notes.extend(construction.warnings)
        outside_v0, inside_v0 = env.v0_outside_inside.get(assembly.id, ("n/a", "n/a"))
        outside_new, inside_new = _end_names(assembly, materials)
        report.assembly_checks.append(
            AssemblyCheck(
                name=assembly.name,
                v0_r_si=v0_r,
                new_r_si=_round(new_r),
                abs_diff=abs_diff,
                pct_diff=pct,
                flagged=flagged,
                new_r_with_films_si=_round(calculate_assembly_thermal(assembly, materials).r_effective_m2k_w),
                new_r_with_v0_conductivity_si=_round(
                    calculate_construction_thermal(assembly, with_v0_k).r_construction_m2k_w
                ),
                steel_stud=steel,
                outside_v0=outside_v0,
                outside_new=outside_new,
                inside_v0=inside_v0,
                inside_new=inside_new,
                note="; ".join(notes),
            )
        )
    _summarise_assemblies(report)


def _summarise_assemblies(report: Report) -> None:
    checks = [c for c in report.assembly_checks if c.pct_diff is not None]
    if not checks:
        return
    worst = max(checks, key=lambda c: abs(c.pct_diff or 0))
    stud = "steel stud" if worst.steel_stud else "no steel stud"
    report.check_notes.append(f"Worst assembly: {worst.name}, {worst.pct_diff:+.2f}% ({stud}).")
    explained, unexplained = [], []
    for c in checks:
        if c.steel_stud or not c.abs_diff or c.v0_r_si is None or c.new_r_with_v0_conductivity_si is None:
            continue
        same = abs(c.new_r_with_v0_conductivity_si - c.v0_r_si) < 1e-5
        (explained if same else unexplained).append(c)
    if explained:
        report.check_notes.append(
            f"{len(explained)} assemblies without steel studs differ from V0 only through catalog conductivities: "
            "recomputed by the target with V0's own conductivities they equal V0 to 1e-5 m²K/W "
            "(the target catalog stores 3 to 4 significant digits, for example EPS 0.037499256 → 0.0375)."
        )
    if unexplained:
        report.check_notes.append(
            "Not explained by conductivity rounding: "
            + ", ".join(f"{c.name} ({c.pct_diff:+.3f}%)" for c in unexplained)
        )
    report.check_notes.append(
        "The target's assembly calculator applies no steel-stud derating: features/envelope/thermal.py only checks "
        "that a stud spacing is positive. V0 derates the stud layer by AISI S250-21, so stud assemblies differ."
    )
    report.check_notes.append(GRID_NOTE)


def _tables_with_v0_products(doc: ProjectDocumentV1, env: EnvelopeResult, snap: Snapshot) -> ProjectDocumentTables:
    """The document's tables with every frame/glazing carrying V0's own values instead of the catalog's."""
    frames = {f.id: f for f in snap.frame_types}
    glazings = {g.id: g for g in snap.glazing_types}
    v0_frame = {s["symbolic_id"]: frames.get(s.get("v0_frame_type_id", "")) for s in env.symbolic_frames}
    v0_glazing = {s["symbolic_id"]: glazings.get(s.get("v0_glazing_type_id", "")) for s in env.symbolic_glazings}
    project_frames = [
        f.model_copy(update={"width_mm": v.width_mm, "u_value_w_m2k": v.u_value_w_m2k, "psi_g_w_mk": v.psi_g_w_mk})
        if (v := v0_frame.get(f.id)) is not None
        else f
        for f in doc.tables.project_frames
    ]
    project_glazings = [
        g.model_copy(update={"u_value_w_m2k": v.u_value_w_m2k, "g_value": v.g_value})
        if (v := v0_glazing.get(g.id)) is not None
        else g
        for g in doc.tables.project_glazings
    ]
    return doc.tables.model_copy(update={"project_frames": project_frames, "project_glazings": project_glazings})


def check_apertures(doc: ProjectDocumentV1, env: EnvelopeResult, snap: Snapshot, report: Report) -> None:
    v0_tables = _tables_with_v0_products(doc, env, snap)
    explained = 0
    for entry in doc.tables.apertures:
        v0_id = env.v0_aperture_id.get(entry.id)
        v0 = snap.aperture_computed(v0_id) if v0_id is not None else None
        terms = calculate_aperture_u_value_terms(entry, doc.tables)
        v0_u = v0.u_value_w_m2k if v0 is not None and v0.is_valid else None
        abs_diff, pct, flagged = _diff(v0_u, terms.window_u_value_w_m2k)
        if v0_id is None:
            flagged = bool(terms.warnings)  # built from Airtable: nothing to compare; flag only calculator warnings
        with_v0 = calculate_aperture_u_value_terms(entry, v0_tables).window_u_value_w_m2k
        if abs_diff and v0_u is not None and abs(with_v0 - v0_u) <= 5e-5:
            explained += 1
        notes = [w.message for w in terms.warnings]
        if v0_id is None:
            notes.append("built from Airtable: V0 holds no value to compare")
        elif v0 is None:
            notes.append("no V0 value in the snapshot")
        report.aperture_checks.append(
            ApertureCheck(
                name=entry.name,
                v0_u=v0_u,
                new_u=round(terms.window_u_value_w_m2k, 6),
                abs_diff=abs_diff,
                pct_diff=pct,
                flagged=flagged,
                note="; ".join(notes),
            )
        )
    misses = [s["name"] for s in env.symbolic_glazings if s["catalog_record_id"] is None]
    misses += [s["name"] for s in env.symbolic_frames if s["catalog_record_id"] is None]
    if misses:
        source = (
            "Airtable" if any("airtable_record_id" in s for s in env.symbolic_frames + env.symbolic_glazings) else "V0"
        )
        report.check_notes.append(
            f"{len(misses)} glazings/frames without a catalog match ({'; '.join(f'«{m}»' for m in misses)}) are "
            f"calculated here with {source}'s own values. Once they are aliased or added to the catalog they take the "
            "catalog's values, so rerun the transform and this window check after applying aliases."
        )
    checks = [c for c in report.aperture_checks if c.pct_diff is not None]
    if checks:
        worst = max(checks, key=lambda c: abs(c.pct_diff or 0))
        differing = sum(1 for c in checks if c.abs_diff)
        report.check_notes.append(
            f"Worst window type: {worst.name}, {worst.pct_diff:+.3f}%. {explained} of the {differing} window types "
            "that differ at all match V0 (to V0's 4 decimals) when the target recomputes them with V0's own frame and "
            "glazing values, so those differences are the catalog's shorter decimals (for example frame U "
            "1.192435468 → 1.1924)."
        )
