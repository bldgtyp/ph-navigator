"""Pure HBJSON → CombinedModelData extraction (US-VIEW-7).

Ported from V1 (`ph-navigator/backend/features/hb_model/services/
model_elements.py`) with the V2 deltas:

- Model units are normalized to Meters before extraction — HBJSON
  exports arrive in Inches/Feet/Meters and the wire is SI everywhere.
- Airflow stays m³/s (V1's pre-Pydantic ×3600 conversion is removed).
- AirBoundary skips are logged AND counted in `load_summary` (Q-VIEW-1).
- Constructions carry all four thermal fields (D-12).

This module is deliberately free of DB/R2 concerns: dict in, DTOs out.
The upload-job / artifact workflow lives in `model_data.py`.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from importlib import metadata
from math import isfinite
from numbers import Real
from typing import Any

import structlog
from honeybee.boundarycondition import Ground, Outdoors
from honeybee.model import Model
from honeybee.shade import Shade
from honeybee.shademesh import ShadeMesh
from honeybee_phhvac.hot_water_piping import PhHvacPipeElement
from honeybee_phhvac.hot_water_system import PhHotWaterSystem
from ladybug_geometry.geometry3d.mesh import Mesh3D
from ladybug_geometry.geometry3d.pointvector import Point3D
from pydantic import ValidationError

from features.model_viewer.schemas.combined import CombinedModelDataSchema, LoadSummarySchema
from features.model_viewer.schemas.honeybee import (
    AperturePhPropertiesSchema,
    FaceSchema,
    ShadeGeometrySchema,
    ShadeGroupSchema,
    ShadeSchema,
)
from features.model_viewer.schemas.honeybee_energy import (
    DetailedOpaqueConstructionSchema,
    FaceConstructionSummarySchema,
    WindowConstructionSchema,
)
from features.model_viewer.schemas.honeybee_ph import SpaceSchema
from features.model_viewer.schemas.honeybee_phhvac import (
    PhHotWaterSystemSchema,
    PhVentilationSystemSchema,
)
from features.model_viewer.schemas.ladybug_geometry import Mesh3DSchema

log = structlog.get_logger(__name__)

# Tolerance for treating two shade vertices as coincident when joining a
# display_name group into one mesh (V1 parity; model units are Meters by
# the time merging runs, so this is 0.1 µm).
_SHADE_MERGE_TOLERANCE = 1e-7
_SHADING_FACTOR_FIELDS = ("summer_shading_factor", "winter_shading_factor")
_APERTURE_PH_PARSE_DEFAULTS: dict[str, Any] = {
    "type": "AperturePhPropertiesAbridged",
    "id_num": 0,
    "winter_shading_factor": None,
    "summer_shading_factor": None,
    "variant_type": "_unnamed_type_",
    "install_depth": None,
    "default_monthly_shading_correction_factor": 1.0,
}
_MISSING = object()

# Bump when the pre-parse patches below change what can parse.
_PARSE_PATCH_REVISION = 1
# What decides whether an HBJSON parses: the parsing libraries and this
# module's pre-parse patches. A parse failure is permanent only under the
# parser that produced it (D-16): when this changes, a stored failure is
# retried (model_data.is_current_failure).
PARSER_VERSION = " ".join(
    [
        *(
            f"{name}=={metadata.version(name)}"
            for name in ("honeybee-core", "honeybee-energy", "honeybee-ph", "honeybee-schema", "ladybug-geometry")
        ),
        f"patches=={_PARSE_PATCH_REVISION}",
    ]
)


class ModelParseError(Exception):
    """HBJSON could not be parsed into a honeybee Model — permanent (D-16).

    Permanent means re-requesting cannot succeed: the bytes are invalid
    HBJSON or were exported against a newer honeybee-schema than the
    backend pin. The message names the cause including both versions so
    the file popover tooltip is actionable.
    """


class ModelReadError(Exception):
    """The model parsed, but its viewer data could not be read from it — also permanent (D-16).

    The same bytes fail the same way until this backend's own code changes.
    `PARSER_VERSION` does not track that code, so the caller must not store
    this as 'failed': the file would stay failed after the fix.
    """


def parse_hb_model(hbjson: dict[str, Any]) -> Model:
    """Parse an HBJSON dict and normalize units to Meters.

    Normalization happens before any extraction so every downstream
    quantity (areas, volumes, mesh coordinates, pipe lengths) is SI
    without per-field conversion.
    """
    declared_version = str(hbjson.get("version", "unknown"))
    backend_pin = metadata.version("honeybee-schema")
    ph_patches: list[tuple[dict[str, Any], object]] = []
    try:
        ph_patches.extend(_patch_incomplete_aperture_ph_properties(hbjson))
        ph_patches.extend(_patch_empty_equipment_ph_properties(hbjson))
        model = Model.from_dict(hbjson)
    except Exception as exc:
        raise ModelParseError(
            f"Invalid HBJSON: {exc} (file schema version {declared_version}; "
            f"backend supports honeybee-schema {backend_pin})"
        ) from exc
    finally:
        _restore_aperture_ph_properties(ph_patches)
    if model.units != "Meters":
        model.convert_to_units("Meters")
    return model


def _patch_empty_equipment_ph_properties(
    hbjson: dict[str, Any],
) -> list[tuple[dict[str, Any], object]]:
    """Treat type-only optional equipment extensions as the library's empty default.

    honeybee-ph requires a legacy equipment_collection even for an empty bag.
    Omit only type-only bags during parsing; populated bags must still validate.
    The caller restores the original input on both success and failure.
    """
    energy = hbjson.get("properties", {}).get("energy", {})
    owners = list(energy.get("program_types") or [])
    owners.extend(room.get("properties", {}).get("energy", {}) for room in hbjson.get("rooms", []))
    patches: list[tuple[dict[str, Any], object]] = []
    for owner in owners:
        equipment = owner.get("electric_equipment") or {}
        properties = equipment.get("properties") or {}
        ph = properties.get("ph")
        if ph in (
            {"type": "ElectricEquipmentPhProperties"},
            {"type": "ElectricEquipmentPhPropertiesAbridged"},
        ):
            patches.append((properties, ph))
            del properties["ph"]
    if patches:
        log.warning("model_viewer.extraction.empty_equipment_ph_defaulted", count=len(patches))
    return patches


def _patch_incomplete_aperture_ph_properties(
    hbjson: dict[str, Any],
) -> list[tuple[dict[str, Any], object]]:
    """Let honeybee-ph parse Apertures whose optional PH bag is incomplete.

    The extension parser currently indexes every PH key directly. Patch only
    malformed bags for the synchronous parse, then restore the caller's input.
    """
    patches: list[tuple[dict[str, Any], object]] = []
    for properties in _aperture_properties(hbjson):
        ph = properties.get("ph")
        if isinstance(ph, dict) and _APERTURE_PH_PARSE_DEFAULTS.keys() <= ph.keys():
            continue
        original = properties.get("ph", _MISSING)
        patches.append((properties, original))
        properties["ph"] = {
            **_APERTURE_PH_PARSE_DEFAULTS,
            **(ph if isinstance(ph, dict) else {}),
        }
    return patches


def _restore_aperture_ph_properties(patches: list[tuple[dict[str, Any], object]]) -> None:
    for properties, original in patches:
        if original is _MISSING:
            properties.pop("ph")
        else:
            properties["ph"] = original


def _aperture_properties(hbjson: dict[str, Any]) -> Iterable[dict[str, Any]]:
    for room in hbjson.get("rooms", []):
        for face in room.get("faces", []):
            for aperture in face.get("apertures") or []:
                properties = aperture.get("properties")
                if isinstance(properties, dict):
                    yield properties
    for aperture in hbjson.get("orphaned_apertures") or []:
        properties = aperture.get("properties")
        if isinstance(properties, dict):
            yield properties


@dataclass
class _InvalidFactorSummary:
    count: int = 0
    aperture_ids: list[str] = dataclass_field(default_factory=list)

    def add(self, aperture_id: str) -> None:
        self.count += 1
        if len(self.aperture_ids) < 20:
            self.aperture_ids.append(aperture_id)


@dataclass(frozen=True)
class GeometrySummary:
    """Upload-time geometry summary persisted on `project_hbjson_files`.

    Nothing consumes these yet (US-ENV-14 Airtightness is FUTURE); they
    are extracted now so the one upload parse does both jobs (D-13).
    """

    volume_m3: float
    envelope_area_m2: float
    floor_area_m2: float


def extract_geometry_summary(model: Model) -> GeometrySummary:
    """Envelope area = faces with Outdoors/Ground boundary conditions (the
    PH airtightness envelope); floor area = iCFA, i.e. weighted PH-space
    floor area × space quantity."""
    spaces = [space for room in model.rooms for space in room.properties.ph.spaces]
    return GeometrySummary(
        volume_m3=sum(room.volume for room in model.rooms),
        envelope_area_m2=sum(
            face.area for face in model.faces if isinstance(face.boundary_condition, (Outdoors, Ground))
        ),
        floor_area_m2=sum(space.weighted_floor_area * space.quantity for space in spaces),
    )


def extract_model_data(model: Model) -> CombinedModelDataSchema:
    """Build the full viewer payload from a parsed, Meters-normalized model.

    The sun path is not part of this artifact (D-SP-1): it is location-reactive
    and served by the project-scoped `GET /projects/{id}/sun-path` endpoint.
    """
    summary = LoadSummarySchema()
    faces, constructions = _faces_from_model(model, summary)
    spaces = _spaces_from_model(model, summary)
    shade_groups = _shade_groups_from_model(model)
    summary.faces_extracted = len(faces)
    summary.spaces_extracted = len(spaces)
    summary.shade_groups_extracted = len(shade_groups)
    return CombinedModelDataSchema(
        faces=faces,
        constructions=constructions,
        spaces=spaces,
        hot_water_systems=_hot_water_systems_from_model(model, summary),
        ventilation_systems=_ventilation_systems_from_model(model, summary),
        shading_elements=shade_groups,
        load_summary=summary,
    )


def _faces_from_model(
    model: Model,
    summary: LoadSummarySchema,
) -> tuple[list[FaceSchema], dict[str, DetailedOpaqueConstructionSchema]]:
    """Opaque faces with punched, triangulated meshes + D-12 constructions.

    Each unique opaque construction is parsed once and returned in the
    deduplicated `constructions` map with its full layer/segment detail
    (construction-detail D-2); faces carry only the thin summary keyed by
    identifier. Parsing per unique construction (not per face) matters at
    scale: dense models have thousands of faces sharing dozens of
    constructions, and the detailed parse recursively validates every
    layer's division cells.

    Faces whose construction fails opaque validation (AirBoundaries) are
    skipped, logged, and counted per face — V1 parity made explicit
    (Q-VIEW-1). The failed identifiers are cached so shared AirBoundary
    constructions are not re-parsed per face.
    """
    face_dtos: list[FaceSchema] = []
    constructions: dict[str, DetailedOpaqueConstructionSchema] = {}
    summaries: dict[str, FaceConstructionSummarySchema] = {}
    non_opaque_identifiers: set[str] = set()
    invalid_shading_factors = {field: _InvalidFactorSummary() for field in _SHADING_FACTOR_FIELDS}
    for hb_face in model.faces:
        construction = hb_face.properties.energy.construction
        identifier = construction.identifier
        if identifier not in summaries and identifier not in non_opaque_identifiers:
            try:
                detailed = DetailedOpaqueConstructionSchema(**construction.to_dict())
            except ValidationError:
                non_opaque_identifiers.add(identifier)
            else:
                _apply_thermal_fields(detailed, construction)
                constructions[identifier] = detailed
                # NOT model_validate(detailed): Pydantic passes subclass
                # instances through unchanged, which would put the full
                # materials payload back on every face.
                summaries[identifier] = FaceConstructionSummarySchema(**detailed.model_dump(exclude={"materials"}))
        if identifier in non_opaque_identifiers:
            log.warning(
                "model_viewer.extraction.face_skipped",
                face=hb_face.display_name,
                construction=construction.display_name,
            )
            summary.air_boundaries_skipped += 1
            continue

        face_dict = hb_face.to_dict()
        for aperture in face_dict.get("apertures", []):
            aperture["properties"].pop("ph", None)
        face_dto = FaceSchema(**face_dict)
        face_dto.geometry.mesh = Mesh3DSchema(**hb_face.punched_geometry.triangulated_mesh3d.to_dict())
        face_dto.geometry.area = hb_face.punched_geometry.area
        face_dto.properties.energy.construction = summaries[identifier]

        for aperture_dto, hb_aperture in zip(face_dto.apertures, hb_face.apertures, strict=True):
            aperture_dto.geometry.mesh = Mesh3DSchema(**hb_aperture.geometry.triangulated_mesh3d.to_dict())
            aperture_dto.geometry.area = hb_aperture.geometry.area
            aperture_dto.properties.ph = AperturePhPropertiesSchema(
                **{
                    field: _validated_shading_factor(
                        getattr(hb_aperture.properties.ph, field, None),
                        field,
                        hb_aperture.identifier,
                        invalid_shading_factors,
                    )
                    for field in _SHADING_FACTOR_FIELDS
                }
            )
            ap_energy_construction = hb_aperture.properties.energy.construction
            try:
                ap_construction = WindowConstructionSchema(**ap_energy_construction.to_dict())
            except ValidationError:
                summary.extraction_warnings.append(
                    f"Aperture '{hb_aperture.display_name}' construction could not be read; "
                    "shown without construction data."
                )
                continue
            _apply_thermal_fields(ap_construction, ap_energy_construction)
            aperture_dto.properties.energy.construction = ap_construction

        face_dtos.append(face_dto)
    _append_shading_factor_warnings(summary, invalid_shading_factors)
    return face_dtos, constructions


def _validated_shading_factor(
    value: Any,
    field: str,
    aperture_id: str,
    invalid_by_field: dict[str, _InvalidFactorSummary],
) -> float | None:
    if value is None:
        return None
    if isinstance(value, Real) and not isinstance(value, bool):
        factor = float(value)
        if isfinite(factor) and 0 <= factor <= 1:
            return factor
    invalid_by_field[field].add(aperture_id)
    return None


def _append_shading_factor_warnings(
    summary: LoadSummarySchema,
    invalid_by_field: dict[str, _InvalidFactorSummary],
) -> None:
    for field, invalid in invalid_by_field.items():
        if invalid.count == 0:
            continue
        season = field.removesuffix("_shading_factor").title()
        shown = ", ".join(invalid.aperture_ids)
        omitted = invalid.count - len(invalid.aperture_ids)
        warning = f"{season} shading factor: {invalid.count} invalid values stored as Missing. Apertures: {shown}."
        if omitted > 0:
            warning += f" Omitted identifiers: {omitted}."
        summary.extraction_warnings.append(warning)


def _apply_thermal_fields(dto: FaceConstructionSummarySchema | WindowConstructionSchema, construction: Any) -> None:
    """D-12: ship Factor (air films included) AND Value (films excluded),
    straight from honeybee-energy, no relabeling."""
    dto.u_factor = getattr(construction, "u_factor", 0.0)
    dto.u_value = getattr(construction, "u_value", 0.0)
    dto.r_factor = getattr(construction, "r_factor", 0.0)
    dto.r_value = getattr(construction, "r_value", 0.0)


def _spaces_from_model(model: Model, summary: LoadSummarySchema) -> list[SpaceSchema]:
    """PH-Spaces with volumes, floor segments, and m³/s airflow.

    No unit conversion here — `space.to_dict()` reports airflow in m³/s
    and the wire is SI canonical (US-VIEW-7 crit. 1).
    """
    spaces: list[SpaceSchema] = []
    for room in model.rooms:
        # Room-level ventilation unit shared by every space in this room
        # (Item 15). Same object `_ventilation_systems_from_model` reads.
        vent_system = room.properties.ph_hvac.ventilation_system
        vent_unit = vent_system.ventilation_unit if vent_system is not None else None
        for space in room.properties.ph.spaces:
            try:
                space_dto = SpaceSchema(**space.to_dict(include_mesh=True))
            except ValidationError as exc:
                summary.extraction_warnings.append(f"Space '{space.display_name}' could not be read: {exc.title}")
                continue
            space_dto.net_volume = space.net_volume
            space_dto.floor_area = space.floor_area
            space_dto.weighted_floor_area = space.weighted_floor_area
            space_dto.avg_clear_height = space.avg_clear_height
            space_dto.average_floor_weighting_factor = space.average_floor_weighting_factor
            if vent_unit is not None:
                space_dto.ventilation_unit_id = vent_unit.identifier
                space_dto.ventilation_unit_name = vent_unit.display_name
            spaces.append(space_dto)
    return spaces


def _ventilation_systems_from_model(model: Model, summary: LoadSummarySchema) -> list[PhVentilationSystemSchema]:
    """Unique ventilation systems, one per identifier across rooms.

    An identifier is one installation: the parse refuses two different systems
    under one. A display name is not, as unnamed systems all share a default.

    `duct_type` is normalized from list membership (US-VIEW-7 crit. 7):
    real GH exports carry duct_type=1 on exhaust ducts too, and the
    Ventilation lens color-splits on this field — which list the duct
    lives in is the source of truth.
    """
    systems: dict[str, Any] = {}
    for room in model.rooms:
        system = room.properties.ph_hvac.ventilation_system
        if system is not None:
            systems[system.identifier] = system
    dtos: list[PhVentilationSystemSchema] = []
    for system in systems.values():
        try:
            dto = PhVentilationSystemSchema(**system.to_dict())
        except ValidationError as exc:
            summary.extraction_warnings.append(
                f"Ventilation system '{system.display_name}' could not be read: {exc.title}"
            )
            continue
        for duct in dto.supply_ducting:
            duct.duct_type = 1
        for duct in dto.exhaust_ducting:
            duct.duct_type = 2
        dtos.append(dto)
    return dtos


def _hot_water_systems_from_model(model: Model, summary: LoadSummarySchema) -> list[PhHotWaterSystemSchema]:
    """Unique hot-water systems, one per identifier across rooms (see ventilation)."""
    systems: dict[str, Any] = {}
    for room in model.rooms:
        system = room.properties.ph_hvac.hot_water_system
        if system is not None:
            systems[system.identifier] = system
    dtos: list[PhHotWaterSystemSchema] = []
    for system in systems.values():
        try:
            dtos.append(PhHotWaterSystemSchema(**_hot_water_system_dict(system)))
        except ValidationError as exc:
            summary.extraction_warnings.append(
                f"Hot-water system '{system.display_name}' could not be read: {exc.title}"
            )
    return dtos


def _hot_water_system_dict(system: PhHotWaterSystem) -> dict[str, Any]:
    """The system's dict, plus the derived values of each pipe element.

    `to_dict(_include_properties=True)` adds them too, but it raises when the
    segments of one element differ in material, as a PEX and copper run does (#147).
    """
    system_dict: dict[str, Any] = system.to_dict()
    for trunk in system.distribution_piping:
        trunk_dict = system_dict["distribution_piping"][trunk.identifier]
        _add_pipe_element_properties(trunk_dict["pipe_element"], trunk.pipe_element)
        for branch in trunk.branches:
            branch_dict = trunk_dict["branches"][branch.identifier]
            _add_pipe_element_properties(branch_dict["pipe_element"], branch.pipe_element)
            for fixture in branch.fixtures:
                _add_pipe_element_properties(branch_dict["fixtures"][fixture.identifier], fixture)
    for element in system.recirc_piping:
        _add_pipe_element_properties(system_dict["recirc_piping"][element.identifier], element)
    return system_dict


def _add_pipe_element_properties(element_dict: dict[str, Any], element: PhHvacPipeElement) -> None:
    for segment in element.segments:
        element_dict["segments"][segment.identifier]["length"] = segment.length
    # Sorted, so that the artifact's bytes and ETag do not depend on set order.
    materials = sorted({segment.material.value for segment in element.segments})
    element_dict.update(
        length=element.length,
        water_temp=element.water_temp_c,
        daily_period=element.daily_period,
        material_name=", ".join(materials) or element.material_name,
        diameter=element.diameter_mm,
    )


def _shade_groups_from_model(model: Model) -> list[ShadeGroupSchema]:
    """Shades and ShadeMeshes grouped by display_name, each group joined into ONE mesh.

    Server-side merging means one draw call per group on the frontend
    regardless of how many source shades the group held (US-VIEW-7
    crit. 5). The join is tolerance-aware so co-located vertices from
    different source shades collapse to a single vertex. The first Shade
    speaks for its group; a ShadeMesh does so only when there is no Shade.
    """
    groups: dict[str, tuple[list[Shade], list[ShadeMesh]]] = defaultdict(lambda: ([], []))
    for shade in model.shades:
        groups[shade.display_name][0].append(shade)
    for shade_mesh in model.shade_meshes:
        groups[shade_mesh.display_name][1].append(shade_mesh)

    group_dtos: list[ShadeGroupSchema] = []
    for shades, shade_meshes in groups.values():
        meshes = [shade_mesh.geometry for shade_mesh in shade_meshes]
        if shades:
            shade_dto = ShadeSchema(**shades[0].to_dict())
            meshes.insert(
                0,
                _join_mesh_faces(
                    vertices for shade in shades for vertices in shade.geometry.triangulated_mesh3d.face_vertices
                ),
            )
        else:
            shade_dto = _shade_dto_from_mesh(shade_meshes[0])
        shade_dto.geometry.mesh = _concatenate_meshes(meshes)
        group_dtos.append(ShadeGroupSchema(shades=[shade_dto]))
    return group_dtos


def _shade_dto_from_mesh(shade_mesh: ShadeMesh) -> ShadeSchema:
    return ShadeSchema(
        type="ShadeMesh",
        identifier=shade_mesh.identifier,
        user_data=shade_mesh.user_data,
        display_name=shade_mesh.display_name,
        is_detached=shade_mesh.is_detached,
        geometry=ShadeGeometrySchema(),
    )


def _concatenate_meshes(meshes: Iterable[Mesh3D]) -> Mesh3DSchema:
    """Put meshes in one vertex list, with every quad split into two triangles.

    A ShadeMesh already shares its vertices, so it skips the per-vertex
    lookup in `_join_mesh_faces`, which is costly for large tree meshes.
    """
    vertices: list[list[float]] = []
    faces: list[list[int]] = []
    for mesh in meshes:
        # Indexing a range reads a negative index from the end of this mesh, as ladybug does.
        joined_index = range(len(vertices), len(vertices) + len(mesh.vertices))
        vertices.extend([point.x, point.y, point.z] for point in mesh.vertices)
        for face in mesh.faces:
            faces.extend([joined_index[index] for index in triangle] for triangle in _triangles(face, mesh.vertices))
    return Mesh3DSchema(vertices=vertices, faces=faces)


def _triangles(face: tuple[int, ...], vertices: tuple[Point3D, ...]) -> list[tuple[int, ...]]:
    """Split a quad along the diagonal that lies inside it, which matters when it is concave."""
    if len(face) == 3:
        return [face]
    a, b, c, d = face
    diagonal = vertices[c] - vertices[a]
    first_normal = (vertices[b] - vertices[a]).cross(diagonal)
    second_normal = diagonal.cross(vertices[d] - vertices[a])
    if first_normal.dot(second_normal) < 0:
        return [(a, b, d), (b, c, d)]
    return [(a, b, c), (a, c, d)]


def _join_mesh_faces(mesh_faces: Iterable[tuple[Point3D, ...]]) -> Mesh3D:
    """Join triangle faces into one Mesh3D, merging coincident vertices.

    Tolerance-aware replacement for `Mesh3D.from_face_vertices` (which
    only merges exactly-equal vertices). Vertices are bucketed by rounded
    coordinates so lookup is O(1) per vertex instead of V1's linear scan —
    the 253-shade Hillandale group made the O(n²) original impractical.
    Checking the 27 neighboring buckets preserves the is_equivalent
    semantics for points that round across a bucket edge.
    """
    vertices: list[Point3D] = []
    # A plain dict: a defaultdict would store every empty cell the search looks at (#159).
    buckets: dict[tuple[int, int, int], list[int]] = {}
    faces: list[tuple[int, ...]] = []

    def bucket_key(point: Point3D) -> tuple[int, int, int]:
        return (
            round(point.x / _SHADE_MERGE_TOLERANCE),
            round(point.y / _SHADE_MERGE_TOLERANCE),
            round(point.z / _SHADE_MERGE_TOLERANCE),
        )

    def find_or_add(point: Point3D) -> int:
        key = bucket_key(point)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for index in buckets.get((key[0] + dx, key[1] + dy, key[2] + dz), ()):
                        if point.is_equivalent(vertices[index], _SHADE_MERGE_TOLERANCE):
                            return index
        vertices.append(point)
        buckets.setdefault(key, []).append(len(vertices) - 1)
        return len(vertices) - 1

    for mesh_face in mesh_faces:
        faces.append(tuple(find_or_add(point) for point in mesh_face))
    return Mesh3D(tuple(vertices), tuple(faces))
