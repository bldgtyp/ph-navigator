"""Model Viewer Phase 2: pure-extraction contract tests (US-VIEW-7).

Golden counts come from the two canonical fixtures (PLAN.md Phase 2
coverage map, corrected against the actual parsed models — see
STATUS.md). Paths neither fixture covers (AirBoundary skip, Adiabatic,
recirc piping, m³/s airflow values) are synthesized by mutating the
parsed primary model in-place.

No DB / no HTTP here — `extraction.py` is dict-in/DTOs-out by design.
The artifact + job workflow is covered in `test_model_viewer_model_data.py`.
"""

from __future__ import annotations

import json
import os
import tracemalloc
from collections import Counter
from pathlib import Path
from typing import Any, TypedDict, cast

import pytest
from honeybee.facetype import face_types
from honeybee.model import Model
from honeybee.shademesh import ShadeMesh

# Adiabatic's real home — honeybee_energy injects it into
# honeybee.boundarycondition at import time, invisible to static analysis.
from honeybee_energy.boundarycondition import Adiabatic
from honeybee_phhvac import hot_water_piping as hwp
from ladybug_geometry.geometry3d.line import LineSegment3D
from ladybug_geometry.geometry3d.mesh import Mesh3D
from ladybug_geometry.geometry3d.pointvector import Point3D

from features.model_viewer.extraction import (
    ModelParseError,
    _concatenate_meshes,
    _join_mesh_faces,
    extract_geometry_summary,
    extract_model_data,
    parse_hb_model,
)
from features.model_viewer.schemas.combined import CombinedModelDataSchema
from features.model_viewer.schemas.honeybee import ApertureSchema
from features.model_viewer.schemas.honeybee_phhvac import PhHvacPipeElementSchema

FIXTURES = Path(__file__).parent / "fixtures"
PRIMARY_FIXTURE = FIXTURES / "ph_nav_v2_example.hbjson"
# The same model, saved by honeybee-ph 2.0.3 (PH format 2). PRIMARY_FIXTURE stays
# as honeybee-ph 1.x wrote it: files in both formats have to load.
PH_FORMAT_2_FIXTURE = FIXTURES / "ph_nav_v2_example_hbph2.hbjson"
# Hillandale is a real, licensed multifamily project model — it is NOT committed
# to this public repo. Keep it locally at the default path below, or point at it
# via PHN_HILLANDALE_FIXTURE. The `hillandale` canary tests skip when it is
# absent, so public CI skips them while local dev (with the file) still runs them.
HILLANDALE_FIXTURE = Path(
    os.environ.get(
        "PHN_HILLANDALE_FIXTURE",
        str(FIXTURES / "Hillandale_Gateway_NAR_260402.hbjson"),
    )
)


class ShadingFactorFixture(TypedDict):
    """Synthetic PH factor cases applied to the public HBJSON fixture."""

    hbjson: dict[str, Any]
    aperture_ids: list[str]


@pytest.fixture
def shading_factor_hbjson() -> ShadingFactorFixture:
    """HBJSON with distinct, missing, out-of-range, and non-finite factors."""
    hbjson = json.loads(PRIMARY_FIXTURE.read_text())
    apertures = [
        aperture for room in hbjson["rooms"] for face in room["faces"] for aperture in face.get("apertures") or []
    ]
    factor_pairs = [
        (0.2, 0.8),
        (None, 0.5),
        (-0.1, 1.1),
        (float("nan"), float("inf")),
        ("not-a-number", 0.4),
    ]
    for aperture, (summer, winter) in zip(
        apertures[: len(factor_pairs)],
        factor_pairs,
        strict=True,
    ):
        aperture["properties"]["ph"]["summer_shading_factor"] = summer
        aperture["properties"]["ph"]["winter_shading_factor"] = winter
    return {
        "hbjson": hbjson,
        "aperture_ids": [aperture["identifier"] for aperture in apertures[: len(factor_pairs)]],
    }


def _load_primary_model() -> Model:
    return parse_hb_model(json.loads(PRIMARY_FIXTURE.read_text()))


def _assert_pipe_element_aggregates(element: PhHvacPipeElementSchema) -> None:
    assert element.length == pytest.approx(sum(segment.length for segment in element.segments.values()))
    assert element.material_name
    assert element.diameter >= 0
    if not element.segments:
        return

    segments = list(element.segments.values())
    assert element.water_temp == pytest.approx(
        sum(segment.length * segment.water_temp_c for segment in segments) / element.length
    )
    assert element.daily_period == pytest.approx(
        sum(segment.length * segment.daily_period for segment in segments) / element.length
    )
    assert element.diameter == pytest.approx(
        sum(segment.length * segment.diameter_mm for segment in segments) / element.length
    )
    material_values = {segment.material_value for segment in segments}
    if len(material_values) == 1:
        assert element.material_name == next(iter(material_values))


@pytest.fixture(scope="module")
def primary_data() -> CombinedModelDataSchema:
    """Extract the canonical fixture once for all read-only assertions."""
    return extract_model_data(_load_primary_model())


# ----------------------- primary fixture goldens ---------------------------


def test_primary_face_golden_counts(primary_data: CombinedModelDataSchema) -> None:
    assert primary_data.load_summary.faces_extracted == 25
    assert primary_data.load_summary.air_boundaries_skipped == 0
    assert primary_data.load_summary.extraction_warnings == []
    assert Counter(f.face_type for f in primary_data.faces) == {"Wall": 16, "Floor": 5, "RoofCeiling": 4}
    assert Counter(f.boundary_condition.type for f in primary_data.faces) == {
        "Outdoors": 12,
        "Ground": 7,
        "Surface": 6,
    }
    assert sum(len(f.apertures) for f in primary_data.faces) == 30
    # Every face ships a punched, triangulated mesh + area.
    for face in primary_data.faces:
        assert face.geometry.mesh is not None
        assert face.geometry.mesh.faces
        assert all(len(tri) == 3 for tri in face.geometry.mesh.faces)
        assert face.geometry.area is not None and face.geometry.area > 0


def test_primary_constructions_carry_all_four_thermal_fields(primary_data: CombinedModelDataSchema) -> None:
    """D-12: Factor (films included) AND Value (films excluded), opaque + window."""
    face = primary_data.faces[0]
    construction = face.properties.energy.construction
    assert construction is not None
    assert construction.u_factor > 0
    assert construction.u_value > construction.u_factor  # removing films always raises U
    assert construction.r_factor > construction.r_value > 0

    aperture = next(a for f in primary_data.faces for a in f.apertures)
    window = aperture.properties.energy.construction
    assert window is not None
    assert window.u_factor > 0
    assert window.u_value > 0
    assert window.r_factor > window.r_value > 0


def test_primary_spaces_and_floor_segments(primary_data: CombinedModelDataSchema) -> None:
    assert primary_data.load_summary.spaces_extracted == 4
    segments = [seg for s in primary_data.spaces for v in s.volumes for seg in v.floor.floor_segments]
    assert len(segments) == 5
    for space in primary_data.spaces:
        assert space.net_volume > 0
        assert space.floor_area > 0
        assert space.weighted_floor_area > 0
        assert space.wufi_type == 99
        assert space.properties.ph is not None


def test_primary_spaces_carry_ventilation_unit(primary_data: CombinedModelDataSchema) -> None:
    """Item 15: each space carries its room's ventilation unit (ERV/HRV). The
    fixture's one system spans all 4 rooms, so every space resolves to the same
    non-null unit id + name (the room-level assignment, carried through to the
    space DTO so the viewer can color by unit)."""
    unit_ids = {space.ventilation_unit_id for space in primary_data.spaces}
    assert len(unit_ids) == 1
    (unit_id,) = unit_ids
    assert unit_id is not None
    for space in primary_data.spaces:
        assert space.ventilation_unit_id == unit_id
        assert space.ventilation_unit_name is not None


def test_primary_shade_groups_merged(primary_data: CombinedModelDataSchema) -> None:
    """5 distinct display_names → 5 groups, each ONE merged mesh (crit. 5)."""
    assert primary_data.load_summary.shade_groups_extracted == 5
    assert len(primary_data.shading_elements) == 5
    for group in primary_data.shading_elements:
        assert len(group.shades) == 1
        mesh = group.shades[0].geometry.mesh
        assert mesh is not None
        assert mesh.faces


def _primary_hbjson_with_window_overhang() -> dict[str, Any]:
    """The primary fixture plus one window overhang, as a saved HBJSON dict.

    Honeybee writes `is_detached` only when it is true, so the overhang's
    dict has no such key; the fixture's own shades are all detached.
    """
    model = _load_primary_model()
    model.apertures[0].overhang(0.5)
    hbjson = model.to_dict()
    overhangs = [
        shade
        for room in hbjson["rooms"]
        for face in room["faces"]
        for aperture in face.get("apertures") or []
        for shade in aperture.get("outdoor_shades") or []
    ]
    assert overhangs and all("is_detached" not in shade for shade in overhangs)
    return hbjson


def test_window_overhang_loads_as_attached_shade_group(primary_data: CombinedModelDataSchema) -> None:
    """Issue #143: a shade with no `is_detached` key reads as attached."""
    data = extract_model_data(parse_hb_model(_primary_hbjson_with_window_overhang()))

    assert data.load_summary.shade_groups_extracted == primary_data.load_summary.shade_groups_extracted + 1
    detached = {group.shades[0].is_detached for group in data.shading_elements}
    assert detached == {True, False}
    (overhang,) = [group.shades[0] for group in data.shading_elements if not group.shades[0].is_detached]
    assert overhang.geometry.mesh is not None
    assert overhang.geometry.mesh.faces

    wire = data.model_dump(mode="json", by_alias=True)
    assert [group["shades"][0]["is_detached"] for group in wire["shading_elements"]].count(False) == 1


def _primary_hbjson_with_shade_meshes(*display_names: str, units: str = "Meters") -> dict[str, Any]:
    """The primary fixture plus one ShadeMesh per name, each one quad and one triangle."""
    model = _load_primary_model()
    for index, display_name in enumerate(display_names):
        corners = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (2, 0, 1)]
        vertices = tuple(Point3D(x + 10 * index, y, z) for x, y, z in corners)
        shade_mesh = ShadeMesh(f"mesh_{index}", Mesh3D(vertices, ((0, 1, 2, 3), (1, 4, 2))))
        shade_mesh.display_name = display_name
        model.add_shade_mesh(shade_mesh)
    model.convert_to_units(units)
    return cast(dict[str, Any], json.loads(json.dumps(model.to_dict())))


def test_shade_meshes_load_as_one_triangulated_group_per_name() -> None:
    """Issue #142: a file whose only shading is ShadeMeshes shows it, quads and triangles both."""
    hbjson = _primary_hbjson_with_shade_meshes("Trees", "Trees", units="Feet")
    del hbjson["orphaned_shades"]
    model = parse_hb_model(hbjson)
    assert not model.shades
    data = extract_model_data(model)

    assert data.load_summary.shade_groups_extracted == 1
    trees = data.shading_elements[0].shades[0]
    assert (trees.type, trees.display_name, trees.is_detached) == ("ShadeMesh", "Trees", True)
    assert trees.geometry.boundary is None and trees.geometry.plane is None
    assert trees.geometry.mesh is not None
    assert trees.geometry.mesh.faces == [[0, 1, 2], [0, 2, 3], [1, 4, 2], [5, 6, 7], [5, 7, 8], [6, 9, 7]]
    assert trees.geometry.mesh.vertices[4] == pytest.approx([2, 0, 1])
    assert trees.geometry.mesh.vertices[9] == pytest.approx([12, 0, 1])


@pytest.mark.parametrize(
    ("face", "triangles"),
    [
        ((0, 1, 2, 3), [[0, 1, 3], [1, 2, 3]]),  # Concave at 1: the 0-2 diagonal is outside.
        ((1, 2, 3, 0), [[1, 2, 3], [1, 3, 0]]),
        ((0, 1, -1), [[0, 1, 3]]),
    ],
)
def test_shade_mesh_faces_stay_inside_their_own_outline(face: tuple[int, ...], triangles: list[list[int]]) -> None:
    dart = Mesh3D((Point3D(0, 0), Point3D(1, 0.5), Point3D(2, 0), Point3D(1, 2)), (face,))

    assert _concatenate_meshes([dart]).faces == triangles
    offset_faces = _concatenate_meshes([dart, dart]).faces[len(triangles) :]
    assert offset_faces == [[4 + index for index in triangle] for triangle in triangles]


def test_shade_mesh_joins_the_shades_of_the_same_name(primary_data: CombinedModelDataSchema) -> None:
    shade = primary_data.shading_elements[0].shades[0]
    data = extract_model_data(parse_hb_model(_primary_hbjson_with_shade_meshes(shade.display_name)))

    assert data.shading_elements[1:] == primary_data.shading_elements[1:]
    joined = data.shading_elements[0].shades[0]
    assert joined.model_copy(update={"geometry": None}) == shade.model_copy(update={"geometry": None})
    assert joined.geometry.boundary == shade.geometry.boundary
    assert joined.geometry.mesh is not None and shade.geometry.mesh is not None
    offset = len(shade.geometry.mesh.vertices)
    assert joined.geometry.mesh.vertices[:offset] == shade.geometry.mesh.vertices
    added = [[offset + index for index in face] for face in ([0, 1, 2], [0, 2, 3], [1, 4, 2])]
    assert joined.geometry.mesh.faces == shade.geometry.mesh.faces + added


def test_joining_shades_merges_vertices_across_a_cell_edge() -> None:
    """0.4e-7 and 0.6e-7 are within the merge tolerance but round to neighbouring cells."""
    first = (Point3D(0.4e-7, 0), Point3D(1, 0), Point3D(0, 1))
    second = (Point3D(0.6e-7, 0), Point3D(1, 0), Point3D(0, -1))

    joined = _join_mesh_faces([first, second])

    assert joined.faces == ((0, 1, 2), (0, 1, 3))
    assert joined.vertices == (*first, second[2])


def test_joining_shades_stores_only_the_cells_that_hold_a_vertex() -> None:
    """Issue #159: looking around each vertex must not store the empty cells it finds."""
    count = 1000
    triangles = [(Point3D(i, 0), Point3D(i, 1), Point3D(i, 2, 1)) for i in range(count)]
    _join_mesh_faces(triangles[:1])

    tracemalloc.start()
    try:
        joined = _join_mesh_faces(triangles)
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert len(joined.vertices) == 3 * count
    assert peak_bytes / len(joined.vertices) < 2000


def test_primary_ventilation_duct_type_normalized(primary_data: CombinedModelDataSchema) -> None:
    """One system shared across 4 rooms dedupes to one DTO; duct_type is
    forced from list membership (crit. 7) — the fixture's GH export tags
    the exhaust duct duct_type=1 like the supply duct."""
    assert len(primary_data.ventilation_systems) == 1
    system = primary_data.ventilation_systems[0]
    assert len(system.supply_ducting) == 1
    assert len(system.exhaust_ducting) == 1
    assert all(d.duct_type == 1 for d in system.supply_ducting)
    assert all(d.duct_type == 2 for d in system.exhaust_ducting)
    assert sum(len(d.segments) for d in system.supply_ducting) == 3
    assert sum(len(d.segments) for d in system.exhaust_ducting) == 2
    for duct in system.supply_ducting + system.exhaust_ducting:
        expected_length = sum(segment.geometry.vector_length for segment in duct.segments.values())
        assert duct.length == pytest.approx(expected_length)
        for segment in duct.segments.values():
            assert segment.length == pytest.approx(segment.geometry.vector_length)
            assert segment.diameter > 0


def test_primary_hot_water_tree_depth(primary_data: CombinedModelDataSchema) -> None:
    """System → Trunk → Branch → Fixture → 4 segments (crit.: HW tree)."""
    assert len(primary_data.hot_water_systems) == 1
    system = primary_data.hot_water_systems[0]
    assert len(system.distribution_piping) == 1
    trunk = next(iter(system.distribution_piping.values()))
    assert len(trunk.branches) == 1
    branch = next(iter(trunk.branches.values()))
    assert len(branch.fixtures) == 1
    fixture = next(iter(branch.fixtures.values()))
    assert len(fixture.segments) == 4
    for element in (trunk.pipe_element, branch.pipe_element, fixture):
        _assert_pipe_element_aggregates(element)
    for segment in fixture.segments.values():
        assert segment.length > 0
        assert segment.diameter_mm > 0


def test_primary_geometry_summary() -> None:
    summary = extract_geometry_summary(_load_primary_model())
    assert summary.volume_m3 == pytest.approx(1129.65, abs=0.5)
    assert summary.envelope_area_m2 == pytest.approx(832.32, abs=0.5)
    assert summary.floor_area_m2 == pytest.approx(376.55, abs=0.5)


def test_ph_format_2_file_extracts_like_the_format_1_file(primary_data: CombinedModelDataSchema) -> None:
    """Issue #141: honeybee-ph 2.x moved the PH objects from the rooms to the
    model. A file saved that way must give the viewer the same data."""
    hbjson = json.loads(PH_FORMAT_2_FIXTURE.read_text())
    for extension in ("ph", "ph_hvac"):
        assert hbjson["properties"][extension]["format_version"] == 2
    assert "bldg_segments" not in hbjson["properties"]["ph"]

    data = extract_model_data(parse_hb_model(hbjson))

    assert data.ventilation_systems and data.hot_water_systems
    assert data.model_dump(mode="json", by_alias=True) == primary_data.model_dump(mode="json", by_alias=True)


# ------------------- systems that share a display name ---------------------


def _model_with_same_named_systems() -> Model:
    """The primary model, its last room moved to a second installation of each kind.

    Honeybee's `prefixed` gives the copy its own identifiers and keeps its
    display name, as unnamed systems do. Saved and read back, as an upload is.
    """
    model = _load_primary_model()
    hvac = model.rooms[-1].properties.ph_hvac
    hvac.set_ventilation_system(hvac.ventilation_system.prefixed("second"))
    hvac.set_hot_water_system(hvac.hot_water_system.prefixed("second"))
    return parse_hb_model(model.to_dict())


def test_ventilation_systems_with_one_display_name_all_reach_the_payload() -> None:
    """Issue #146: the later system replaced the earlier one, so its ducts were
    missing and its spaces named a ventilation unit that was not in the payload."""
    data = extract_model_data(_model_with_same_named_systems())

    systems = data.ventilation_systems
    assert len({system.display_name for system in systems}) == 1
    assert len(systems) == len({system.identifier for system in systems}) == 2
    assert all(system.supply_ducting and system.exhaust_ducting for system in systems)
    units = {system.ventilation_unit.identifier for system in systems if system.ventilation_unit}
    assert len(units) == 2
    assert {space.ventilation_unit_id for space in data.spaces} == units


def test_hot_water_systems_with_one_display_name_all_reach_the_payload() -> None:
    """Issue #146, for the hot water piping."""
    data = extract_model_data(_model_with_same_named_systems())

    systems = data.hot_water_systems
    assert len({system.display_name for system in systems}) == 1
    assert len(systems) == len({system.identifier for system in systems}) == 2
    assert all(system.distribution_piping for system in systems)


# ----------------------------- wire format ---------------------------------


def test_aperture_shading_factor_wire_contract(
    shading_factor_hbjson: ShadingFactorFixture,
) -> None:
    """Desired artifact contract: valid factors survive; bad values are null."""
    data = extract_model_data(parse_hb_model(shading_factor_hbjson["hbjson"]))
    payload = data.model_dump(mode="json", by_alias=True)
    by_id = {aperture["identifier"]: aperture for face in payload["faces"] for aperture in face["apertures"]}
    first, missing, out_of_range, non_finite, nonnumeric = shading_factor_hbjson["aperture_ids"]

    assert by_id[first]["properties"]["ph"] == {
        "summer_shading_factor": 0.2,
        "winter_shading_factor": 0.8,
    }
    assert by_id[missing]["properties"]["ph"] == {
        "summer_shading_factor": None,
        "winter_shading_factor": 0.5,
    }
    assert by_id[out_of_range]["properties"]["ph"] == {
        "summer_shading_factor": None,
        "winter_shading_factor": None,
    }
    assert by_id[non_finite]["properties"]["ph"] == {
        "summer_shading_factor": None,
        "winter_shading_factor": None,
    }
    assert by_id[nonnumeric]["properties"]["ph"] == {
        "summer_shading_factor": None,
        "winter_shading_factor": 0.4,
    }
    assert len(data.load_summary.extraction_warnings) == 2
    assert data.load_summary.extraction_warnings[0].startswith(
        "Summer shading factor: 3 invalid values stored as Missing."
    )
    assert data.load_summary.extraction_warnings[1].startswith(
        "Winter shading factor: 2 invalid values stored as Missing."
    )


def test_legacy_aperture_without_ph_properties_loads_as_missing(
    primary_data: CombinedModelDataSchema,
) -> None:
    """Old immutable artifacts omit `properties.ph` and must remain readable."""
    aperture_payload = primary_data.faces[0].apertures[0].model_dump(mode="json", by_alias=True)
    aperture_payload["properties"].pop("ph", None)

    legacy = ApertureSchema.model_validate(aperture_payload)

    assert legacy.properties.ph is None


def test_source_aperture_without_ph_properties_extracts_as_missing() -> None:
    """Missing source PH data is ordinary Missing, not a parser failure."""
    hbjson = json.loads(PRIMARY_FIXTURE.read_text())
    aperture = next(
        aperture for room in hbjson["rooms"] for face in room["faces"] for aperture in face.get("apertures") or []
    )
    aperture["properties"].pop("ph")

    data = extract_model_data(parse_hb_model(hbjson))
    extracted = next(
        candidate
        for face in data.faces
        for candidate in face.apertures
        if candidate.identifier == aperture["identifier"]
    )

    assert extracted.properties.ph is not None
    assert extracted.properties.ph.summer_shading_factor is None
    assert extracted.properties.ph.winter_shading_factor is None
    assert data.load_summary.extraction_warnings == []
    assert "ph" not in aperture["properties"]


def test_shading_factor_warnings_are_aggregated_and_bounded() -> None:
    hbjson = json.loads(PRIMARY_FIXTURE.read_text())
    apertures = [
        aperture for room in hbjson["rooms"] for face in room["faces"] for aperture in face.get("apertures") or []
    ]
    for aperture in apertures[:22]:
        aperture["properties"]["ph"]["summer_shading_factor"] = -0.1

    data = extract_model_data(parse_hb_model(hbjson))

    assert len(data.load_summary.extraction_warnings) == 1
    warning = data.load_summary.extraction_warnings[0]
    assert warning.startswith("Summer shading factor: 22 invalid values stored as Missing.")
    assert "Omitted identifiers: 2." in warning
    assert apertures[19]["identifier"] in warning
    assert apertures[20]["identifier"] not in warning


def test_airflow_wire_is_m3s_with_v1_alias_names() -> None:
    """US-VIEW-7 crit. 1: m³/s on the wire, no ×3600; alias names match
    V1's wire (`properties.ph._v_sup`) for the frontend loaders."""
    model = _load_primary_model()
    space = model.rooms[0].properties.ph.spaces[0]
    space.properties.ph._v_sup = 0.125
    space.properties.ph._v_eta = 0.100
    space.properties.ph._v_tran = 0.025

    data = extract_model_data(model)
    payload = data.model_dump(mode="json", by_alias=True)
    ph_props = [s["properties"]["ph"] for s in payload["spaces"] if s["properties"]["ph"]["_v_sup"] is not None]
    assert len(ph_props) == 1
    assert ph_props[0]["_v_sup"] == pytest.approx(0.125)  # NOT 450 (m³/h)
    assert ph_props[0]["_v_eta"] == pytest.approx(0.100)
    assert ph_props[0]["_v_tran"] == pytest.approx(0.025)


# --------------------------- synthetic paths -------------------------------


def test_air_boundary_face_skipped_logged_and_counted() -> None:
    """Q-VIEW-1: AirBoundary faces are dropped from the wire but counted."""
    model = _load_primary_model()
    model.faces[0].type = face_types.air_boundary
    data = extract_model_data(model)
    assert data.load_summary.air_boundaries_skipped == 1
    assert data.load_summary.faces_extracted == 24


def test_adiabatic_boundary_condition_on_wire_and_out_of_envelope() -> None:
    """Neither fixture has Adiabatic faces; they must pass through to the
    wire (Boundary theme bucket) but stay out of the envelope-area summary."""
    model = _load_primary_model()
    # honeybee forbids Adiabatic on faces with apertures — pick a bare one.
    target = next(f for f in model.faces if type(f.boundary_condition).__name__ == "Outdoors" and not f.apertures)
    baseline = extract_geometry_summary(model)
    target.boundary_condition = Adiabatic()

    data = extract_model_data(model)
    assert Counter(f.boundary_condition.type for f in data.faces)["Adiabatic"] == 1
    summary = extract_geometry_summary(model)
    assert summary.envelope_area_m2 < baseline.envelope_area_m2


def test_recirc_piping_on_wire() -> None:
    """Neither fixture carries recirculation piping (flat list, no
    trunk/branch/fixture nesting) — synthesize one segment.

    The rooms share one read-only system, so every room gets the same edited
    copy. A copy per room would be different systems under one identifier.
    """
    model = _load_primary_model()
    system = model.rooms[0].properties.ph_hvac.hot_water_system.duplicate()
    element = hwp.PhHvacPipeElement()
    element.add_segment(hwp.PhHvacPipeSegment(LineSegment3D.from_end_points(Point3D(0, 0, 0), Point3D(2, 0, 0))))
    system.add_recirc_piping(element)
    shared = system.as_read_only()
    for room in model.rooms:
        room.properties.ph_hvac.set_hot_water_system(shared)

    data = extract_model_data(model)
    recirc = data.hot_water_systems[0].recirc_piping
    assert len(recirc) == 1
    element = next(iter(recirc.values()))
    _assert_pipe_element_aggregates(element)
    segment = next(iter(element.segments.values()))
    assert segment.length == pytest.approx(2.0)
    assert element.length == pytest.approx(2.0)
    assert segment.geometry.p == (0.0, 0.0, 0.0)


def test_invalid_hbjson_raises_permanent_parse_error() -> None:
    """D-16: the error names the cause incl. declared vs. supported schema
    versions so the file-popover tooltip is actionable."""
    with pytest.raises(ModelParseError) as excinfo:
        parse_hb_model({"type": "Model", "identifier": "junk", "version": "99.0.0"})
    message = str(excinfo.value)
    assert "99.0.0" in message
    assert "honeybee-schema" in message


# ------------------------- Hillandale scale fixture ------------------------


@pytest.fixture(scope="module")
def hillandale() -> tuple[CombinedModelDataSchema, Any]:
    """Parse + extract the 52 MB multifamily fixture once per module.

    This module-scoped single parse IS the D-15 perf canary — the
    `hillandale` marker keeps it out of quick local loops
    (`-m 'not hillandale'`); CI always runs it.
    """
    if not HILLANDALE_FIXTURE.exists():
        pytest.skip(
            f"Hillandale fixture not found at {HILLANDALE_FIXTURE} — it is "
            "licensed and not committed to this public repo; keep it locally "
            "and/or set PHN_HILLANDALE_FIXTURE to its path."
        )
    model = parse_hb_model(json.loads(HILLANDALE_FIXTURE.read_text()))
    return extract_model_data(model), extract_geometry_summary(model)


@pytest.mark.hillandale
def test_hillandale_golden_counts(hillandale: tuple[CombinedModelDataSchema, Any]) -> None:
    data, _ = hillandale
    assert data.load_summary.faces_extracted == 6178
    assert data.load_summary.spaces_extracted == 583
    assert data.load_summary.air_boundaries_skipped == 0
    assert Counter(f.face_type for f in data.faces) == {"Wall": 4591, "Floor": 798, "RoofCeiling": 789}
    assert Counter(f.boundary_condition.type for f in data.faces) == {
        "Outdoors": 831,
        "Surface": 5248,
        "Ground": 99,
    }
    assert sum(len(f.apertures) for f in data.faces) == 1024
    window_constructions = {
        a.properties.energy.construction.identifier
        for f in data.faces
        for a in f.apertures
        if a.properties.energy.construction is not None
    }
    assert len(window_constructions) == 62


@pytest.mark.hillandale
def test_hillandale_253_shades_merge_to_one_group(hillandale: tuple[CombinedModelDataSchema, Any]) -> None:
    """253 orphaned shades share one display_name → ONE merged mesh —
    the shade-merging stress test."""
    data, _ = hillandale
    assert data.load_summary.shade_groups_extracted == 1
    assert len(data.shading_elements) == 1
    mesh = data.shading_elements[0].shades[0].geometry.mesh
    assert mesh is not None
    assert len(mesh.faces) >= 253  # at least one triangle per source shade


@pytest.mark.hillandale
def test_hillandale_floor_weighting_buckets(hillandale: tuple[CombinedModelDataSchema, Any]) -> None:
    data, _ = hillandale
    segments = [seg for s in data.spaces for v in s.volumes for seg in v.floor.floor_segments]
    assert len(segments) == 583
    weighting = Counter(round(seg.weighting_factor, 2) for seg in segments)
    assert weighting == {1.0: 561, 0.0: 22}


@pytest.mark.hillandale
def test_hillandale_inches_normalized_to_meters(hillandale: tuple[CombinedModelDataSchema, Any]) -> None:
    """The source file is Inches; everything on the wire must be Meters.

    The frozen values are golden (first verified 2026-06-12); the sanity
    check below them is unit-scale-sensitive — in inches the average
    storey height would be ~100, not ~3.5.
    """
    _, summary = hillandale
    assert summary.volume_m3 == pytest.approx(129409, rel=1e-3)
    assert summary.envelope_area_m2 == pytest.approx(24071, rel=1e-3)
    assert summary.floor_area_m2 == pytest.approx(36279, rel=1e-3)
    assert 2.0 < summary.volume_m3 / summary.floor_area_m2 < 5.0


@pytest.mark.hillandale
def test_hillandale_mep_length_fields(hillandale: tuple[CombinedModelDataSchema, Any]) -> None:
    data, _ = hillandale
    ducts = [duct for system in data.ventilation_systems for duct in [*system.supply_ducting, *system.exhaust_ducting]]
    assert len(ducts) == 48
    for duct in ducts:
        assert duct.length == pytest.approx(sum(segment.geometry.vector_length for segment in duct.segments.values()))
        assert duct.length > 0
        for segment in duct.segments.values():
            assert segment.length == pytest.approx(segment.geometry.vector_length)
            assert segment.length > 0

    pipe_elements = []
    for system in data.hot_water_systems:
        for trunk in system.distribution_piping.values():
            pipe_elements.append(trunk.pipe_element)
            for branch in trunk.branches.values():
                pipe_elements.append(branch.pipe_element)
                pipe_elements.extend(branch.fixtures.values())
        pipe_elements.extend(system.recirc_piping.values())
    assert pipe_elements
    for element in pipe_elements:
        _assert_pipe_element_aggregates(element)
