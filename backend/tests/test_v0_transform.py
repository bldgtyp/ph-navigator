"""V0 migration transform (Phase 2) on a tiny synthetic snapshot.

Every fixture is built here under ``tmp_path``; nothing reads real project data.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any, cast

import pytest

from features.project_document.document import ProjectDocumentV1
from scripts._v0_transform_build import Bundle, build_bundle, write_bundle
from scripts._v0_transform_document import validate_document
from scripts._v0_transform_models import (
    ColumnSpec,
    DeriveLink,
    MapFile,
    MapOverride,
    Report,
    SetField,
    SourceMatch,
    TableMap,
    TableOptions,
    TransformConfig,
)
from scripts._v0_transform_tables import merged_table_maps

BT = "9999"
STAMP = "2026-01-01T00:00:00+00:00"
ROOMS = "tblRooms00000001"
VENTS = "tblVents00000001"


def rec(tag: str) -> str:
    return "rec" + (tag * 14)[:14]


def _write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def _field(fid: str, name: str, ftype: str, **options: Any) -> dict[str, Any]:
    return {"id": fid, "name": name, "type": ftype, "options": options}


def _v0(root: Path) -> None:
    v0 = root / "v0"
    _write(v0 / "projects.json", [{"id": 1, "name": "Demo", "bt_number": BT, "owner_id": 1}])
    _write(v0 / "users.json", [{"id": 1, "username": "owner"}])
    _write(v0 / "airtable_tables.json", [{"id": 1, "name": "ROOMS_KEY", "at_ref": ROOMS}])
    _write(
        v0 / "assemblies.json",
        [
            {"id": 1, "name": "WALL - A", "orientation": "first_layer_outside"},
            {"id": 2, "name": "ROOF - B", "orientation": "last_layer_outside"},
        ],
    )
    # Written out of order on purpose: the transform must sort by V0 `order`.
    _write(
        v0 / "assembly_layers.json",
        [
            {"id": 12, "order": 1, "thickness_mm": 100, "assembly_id": 1},
            {"id": 11, "order": 0, "thickness_mm": 100, "assembly_id": 1},
            {"id": 21, "order": 0, "thickness_mm": 100, "assembly_id": 2},
            {"id": 22, "order": 1, "thickness_mm": 100, "assembly_id": 2},
        ],
    )
    _write(
        v0 / "assembly_layer_segments.json",
        [
            {
                "id": 111,
                "layer_id": 11,
                "material_id": "v0matOuter",
                "order": 0,
                "width_mm": 400,
                "specification_status": "NA",
            },
            {"id": 121, "layer_id": 12, "material_id": "v0matInner", "order": 0, "width_mm": 400},
            {"id": 211, "layer_id": 21, "material_id": "v0matInner", "order": 0, "width_mm": 400},
            {"id": 221, "layer_id": 22, "material_id": "v0matAlias", "order": 0, "width_mm": 400},
        ],
    )
    _write(
        v0 / "assembly_materials.json",
        [
            {"id": "v0matOuter", "name": "Outer Board", "category": "Insulations", "conductivity_w_mk": 0.05},
            {"id": "v0matInner", "name": "Inner Miss", "category": "Finishes", "conductivity_w_mk": 0.1},
            {"id": "v0matAlias", "name": "Old Name", "category": "Finishes", "conductivity_w_mk": 0.2},
        ],
    )
    _write(v0 / "apertures.json", [{"id": 5, "name": "W1", "row_heights_mm": [1000], "column_widths_mm": [800]}])
    _write(
        v0 / "aperture_elements.json",
        [
            {
                "id": 50,
                "name": "1.1",
                "row_number": 0,
                "column_number": 0,
                "row_span": 1,
                "col_span": 1,
                "aperture_id": 5,
                "glazing_id": 1,
                "frame_top_id": 1,
                "frame_right_id": 1,
                "frame_bottom_id": 1,
                "frame_left_id": 1,
                "operation": {"type": "swing", "directions": ["left"]},
            }
        ],
    )
    _write(v0 / "aperture_element_frame.json", [{"id": 1, "frame_type_id": "v0frame1"}])
    _write(v0 / "aperture_element_glazing.json", [{"id": 1, "glazing_type_id": "v0glaz1"}])
    _write(v0 / "aperture_frame_types.json", [{"id": "v0frame1", "name": "Frame One", "width_mm": 100}])
    _write(v0 / "aperture_glazing_types.json", [{"id": "v0glaz1", "name": "GLASS MISS", "u_value_w_m2k": 0.6}])
    _write(
        v0 / "project_manufacturer_filters.json",
        [
            {"id": 1, "manufacturer": "glass co", "filter_type": "glazing", "is_enabled": True},
            {"id": 2, "manufacturer": "Nobody", "filter_type": "glazing", "is_enabled": True},
        ],
    )
    _write(v0 / "material_datasheets.json", [])
    _write(root / "v0_computed" / "assembly_thermal_resistance_1.json", {"r_effective_si": 3.0, "is_valid": True})


def _airtable(root: Path) -> None:
    rooms_fields = [
        _field("fldName", "NAME", "singleLineText"),
        _field("fldArea", "AREA [FT2]", "number"),
        _field("fldIcfa", "ICFA", "number"),
        _field("fldCalc", "CALC", "formula", result={"type": "number"}),
        _field("fldFlow2", "FLOW", "formula", result={"type": "number"}),
        _field(
            "fldVTag", "VENT TAG", "multipleLookupValues", recordLinkFieldId="fldVent", fieldIdInLinkedTable="fldTag"
        ),
        _field("fldEmpty", "UNUSED", "singleLineText"),
        _field(
            "fldVent",
            "VENT",
            "multipleRecordLinks",
            linkedTableId=VENTS,
            inverseLinkFieldId="fldRooms",
            prefersSingleRecordLink=True,
        ),
    ]
    vent_fields = [
        _field("fldTag", "TAG", "singleLineText"),
        _field("fldFlow", "AIRFLOW [CFM]", "number"),
        _field("fldNotes", "NOTES", "singleLineText"),
        _field("fldSheet", "DATA_SHEET", "multipleAttachments"),
        _field("fldRooms", "ROOMS", "multipleRecordLinks", linkedTableId=ROOMS, inverseLinkFieldId="fldVent"),
    ]
    schema = {
        "tables": [
            {"id": ROOMS, "name": "ROOMS", "fields": rooms_fields},
            {"id": VENTS, "name": "VENTS", "fields": vent_fields},
        ]
    }
    _write(root / "airtable_direct" / "schema.json", schema)

    def room(tag: str, name: str, icfa: float, vent: list[str]) -> dict[str, Any]:
        fields = {"NAME": name, "AREA [FT2]": 100, "ICFA": icfa, "CALC": 7, "FLOW": 10, "VENT": vent}
        return {"id": rec(tag), "fields": fields | ({"VENT TAG": ["ERV-1"]} if vent == [rec("V")] else {})}

    _write(
        root / "airtable" / "ROOMS_KEY.json",
        [
            room("A", "Kitchen", 1.0, [rec("V")]),
            room("B", "Bath", 1.0, [rec("Z")]),  # links to a record that does not exist
            room("C", "Excluded", 1.0, []),
            room("D", "Bad iCFA", 1.5, []),  # icfa_factor must be 0..1
            room("E", "Hall", 1.0, [rec("X")]),  # links to a ventilator that fails validation
        ],
    )
    sheet = {"filename": "erv.pdf", "url": "https://example.invalid/x", "type": "application/pdf"}
    _write(
        root / "airtable_direct" / "tables" / f"{VENTS}.json",
        [
            {
                "id": rec("V"),
                "fields": {
                    "TAG": "ERV-1",
                    "AIRFLOW [CFM]": 100,
                    "DATA_SHEET": [{**sheet, "id": "attOne"}],
                    "ROOMS": [rec("A")],
                },
            },
            {"id": rec("W"), "fields": {"TAG": "ERV-2", "DATA_SHEET": [{**sheet, "id": "attTwo"}]}},
            {"id": rec("X"), "fields": {"TAG": "ERV-3", "NOTES": "x" * 4001}},  # notes are capped at 4000
        ],
    )
    files = root / "airtable" / "attachments"
    content = b"%PDF-1.4 same bytes"
    sha = hashlib.sha256(content).hexdigest()
    index: dict[str, Any] = {}
    for att in ("attOne", "attTwo"):
        (files / f"{att}__erv.pdf").parent.mkdir(parents=True, exist_ok=True)
        (files / f"{att}__erv.pdf").write_bytes(content)
        index[att] = {
            "file": f"{att}__erv.pdf",
            "original_filename": "erv.pdf",
            "mime_type": "application/pdf",
            "size": len(content),
            "sha256": sha,
        }
    _write(files / "index.json", index)


def _catalog(base: Path) -> None:
    material = {"deleted_at": None, "category": "insulation", "conductivity_w_mk": 0.05}
    _write(
        base / "catalog" / "materials.json",
        [
            {**material, "id": rec("M"), "name": "Outer Board"},
            {**material, "id": rec("N"), "name": "Inner Mess", "category": "finishes", "conductivity_w_mk": 0.1},
            {**material, "id": rec("Q"), "name": "Alias Target", "category": "finishes", "conductivity_w_mk": 0.25},
        ],
    )
    _write(
        base / "catalog" / "frame_types.json",
        [
            {
                "id": rec("F"),
                "name": "Frame One",
                "deleted_at": None,
                "width_mm": 100,
                "u_value_w_m2k": 1.0,
                "psi_g_w_mk": 0.04,
            }
        ],
    )
    _write(
        base / "catalog" / "glazing_types.json",
        [{"id": rec("G"), "name": "Glass Hit", "deleted_at": None, "manufacturer": "Glass Co"}],
    )


def _map(base: Path) -> None:
    _write(
        base / "maps" / "default-map.json",
        {
            "units": {
                "FT2": {
                    "to": {"m2": {"factor": 0.09290304}},
                    "custom": {"unit_type": "area", "si_unit": "m2", "ip_unit": "ft2"},
                },
                "CFM": {"to": {"m3_h": {"factor": 1.69901082}}},
            },
            "assemblies": {
                "type_by_name_prefix": {"WALL": "wall", "ROOF": "roof"},
                "specification_status": {"NA": "na"},
            },
            "tables": [
                {
                    "source": {"table_key": "ROOMS_KEY"},
                    "target": "rooms",
                    "columns": {
                        "NAME": {"field": "name"},
                        "ICFA": {"field": "icfa_factor"},
                        "VENT": {"field": "ventilator_id"},
                        "FLOW": {"field": "supply_airflow_m3h", "unit": "CFM"},
                        "VENT TAG": {"field": "number"},
                    },
                },
                {
                    "source": {"table_name": "VENTS"},
                    "target": "ventilators",
                    "columns": {
                        "TAG": {"field": "record_id"},
                        "AIRFLOW [CFM]": {"field": "airflow_rate_m3h"},
                        "DATA_SHEET": {"field": "datasheet_asset_ids"},
                        "NOTES": {"field": "notes"},
                    },
                },
            ],
        },
    )


@pytest.fixture
def config(tmp_path: Path) -> TransformConfig:
    root = tmp_path / "snapshots" / BT
    _write(root / "manifest.json", {"first_extracted_at": STAMP})
    _v0(root)
    _airtable(root)
    _catalog(tmp_path)
    _map(tmp_path)
    _write(
        root / "map-override.json",
        {
            "exclude_records": {rec("C"): "belongs to another project"},
            "catalog_aliases": {"materials": {"Old Name": "Alias Target"}},
            "columns": {"ROOMS_KEY": {"FLOW": {"promote": True}, "VENT TAG": {"promote": True}}},
            "assemblies": {"ROOF - B": {"exterior_condition": "ventilated"}},
            "confirmed": {"Evidence status": "confirmed as listed"},
            "table_options": {
                "VENTS": {
                    "derive_links": [{"field": "notes", "hops": [["rooms", "ventilator_id"]], "take": "name"}],
                    "set_fields": [{"field": "model", "value": "STD", "if_any": ["airflow_rate_m3h"]}],
                }
            },
        },
    )
    _write(
        tmp_path / "inherited-rows.json",
        {
            "projects": {
                BT: {
                    ROOMS: {
                        rec("A"): {"also_in": ["1111"], "identical_in": ["1111"]},
                        rec("C"): {"also_in": ["1111"], "identical_in": ["1111"]},
                    }
                }
            }
        },
    )
    return TransformConfig(
        snapshot_root=tmp_path / "snapshots",
        catalog_dir=tmp_path / "catalog",
        inherited_rows=tmp_path / "inherited-rows.json",
        maps_dir=tmp_path / "maps",
        bundles_dir=tmp_path / "bundles",
    )


@pytest.fixture
def bundle(config: TransformConfig) -> Bundle:
    return build_bundle(config, BT)


def _doc(bundle: Bundle) -> dict[str, Any]:
    return cast(dict[str, Any], bundle.files["document.json"])


def _rooms(bundle: Bundle) -> dict[str, dict[str, Any]]:
    return {row["id"]: row for row in _doc(bundle)["tables"]["rooms"]["rows"]}


def test_ids_are_deterministic_and_reruns_are_byte_identical(config: TransformConfig, tmp_path: Path) -> None:
    first = write_bundle(build_bundle(config, BT), tmp_path / "one")
    second = write_bundle(build_bundle(config, BT), tmp_path / "two")
    assert [p.read_bytes() for p in first] == [p.read_bytes() for p in second]
    doc = json.loads((tmp_path / "one" / "document.json").read_text())
    assert doc["tables"]["assemblies"][0]["id"] == "asm_v01"
    assert doc["tables"]["equipment"]["ervs"]["rows"][0]["id"] == f"vent_{rec('V')}"


def test_layer_order_and_both_orientations_carry_across(bundle: Bundle) -> None:
    assemblies = {a["name"]: a for a in _doc(bundle)["tables"]["assemblies"]}
    first = assemblies["WALL - A"]
    assert first["orientation"] == "first_layer_outside"
    assert [layer["id"] for layer in first["layers"]] == ["lyr_v011", "lyr_v012"]
    last = assemblies["ROOF - B"]
    assert last["orientation"] == "last_layer_outside" and last["type"] == "roof"
    checks = {c.name: c for c in bundle.report.assembly_checks}
    wall, roof = checks["WALL - A"], checks["ROOF - B"]
    assert (wall.outside_v0, wall.outside_new, wall.inside_new) == ("Outer Board", "Outer Board", "Inner Miss")
    # Last layer is outside: V0's "Old Name" (aliased to "Alias Target") faces outdoors in both models.
    assert (roof.outside_v0, roof.outside_new, roof.inside_new) == ("Old Name", "Alias Target", "Inner Miss")
    assert checks["WALL - A"].flagged is False and checks["WALL - A"].new_r_si == pytest.approx(3.0)


def test_catalog_match_miss_and_alias(bundle: Bundle) -> None:
    status = {(e.family, e.v0_name): e.status for e in bundle.report.catalog}
    assert status[("materials", "Outer Board")] == "match"
    assert status[("materials", "Inner Miss")] == "miss"
    assert status[("materials", "Old Name")] == "alias"
    assert status[("glazing_types", "GLASS MISS")] == "miss"
    materials = {m["name"]: m for m in _doc(bundle)["tables"]["project_materials"]}
    assert materials["Outer Board"]["catalog_origin"]["catalog_record_id"] == rec("M")
    assert materials["Inner Miss"]["catalog_origin"] is None
    glazing_miss = next(e for e in bundle.report.catalog if e.v0_name == "GLASS MISS")
    assert glazing_miss.closest[0] == "Glass Hit"
    assert any("«GLASS MISS»" in item for d in bundle.report.decisions for item in d.items)


def test_units_convert_by_the_map_factor(bundle: Bundle) -> None:
    vent = _doc(bundle)["tables"]["equipment"]["ervs"]["rows"][0]
    assert vent["custom_values"]["airflow_rate_m3h"] == pytest.approx(169.901082)
    room = _rooms(bundle)[f"rm_{rec('A')}"]
    area_key = "cf_fldArea"
    assert room["custom_values"][area_key] == pytest.approx(9.290304)


def test_formula_column_is_not_stored_and_is_reported(bundle: Bundle) -> None:
    calc = next(c for c in bundle.report.columns if c.column == "CALC")
    assert calc.disposition.startswith("computed: LOST unless promoted")
    assert all("cf_fldCalc" not in row["custom_values"] for row in _rooms(bundle).values())
    assert any("«CALC»" in item for d in bundle.report.decisions for item in d.items)


def test_unmapped_column_becomes_a_custom_field_and_empty_column_is_skipped(bundle: Bundle) -> None:
    defs = {fd["field_key"]: fd for fd in _doc(bundle)["tables"]["rooms"]["field_defs"]}
    area = defs["cf_fldArea"]
    assert (area["field_type"], area["display_name"], area["origin"]) == ("number", "AREA", "custom")
    assert area["config"]["units"]["si_unit"] == "m2"
    assert "cf_fldEmpty" not in defs
    unused = next(c for c in bundle.report.columns if c.column == "UNUSED")
    assert unused.disposition == "not created: empty in every record"


def test_links_resolve_and_unresolved_links_are_reported(bundle: Bundle) -> None:
    rooms = _rooms(bundle)
    assert rooms[f"rm_{rec('A')}"]["custom_links"]["ventilator_id"] == [f"vent_{rec('V')}"]
    link = next(lr for lr in bundle.report.links if lr.column == "VENT")
    assert link.resolved == 1
    assert [(u.record_id, u.linked_id) for u in link.unresolved] == [(rec("B"), rec("Z")), (rec("E"), rec("X"))]
    reverse = next(c for c in bundle.report.columns if c.column == "ROOMS")
    assert reverse.disposition.startswith("reverse side of «ROOMS» «VENT»")


def test_attachments_dedupe_by_hash_and_keep_every_link(bundle: Bundle) -> None:
    assets = cast(dict[str, Any], bundle.files["assets.json"])["assets"]
    erv_files = [a for a in assets if a["original_filename"] == "erv.pdf"]
    assert len(erv_files) == 1
    assert sorted(link["target_row"] for link in erv_files[0]["links"]) == [f"vent_{rec('V')}", f"vent_{rec('W')}"]
    sym = erv_files[0]["symbolic_id"]
    assert all(row["datasheet_asset_ids"] == [sym] for row in _doc(bundle)["tables"]["equipment"]["ervs"]["rows"])


def test_inherited_rows_are_flagged_and_override_excludes(bundle: Bundle) -> None:
    rows = {r.record_id: r for t in bundle.report.inherited for r in t.rows}
    assert rows[rec("A")].identical_in == ["1111"] and rows[rec("A")].excluded is False
    assert rows[rec("C")].excluded is True
    assert f"rm_{rec('C')}" not in _rooms(bundle)
    assert f"rm_{rec('A')}" in _rooms(bundle)


def test_invalid_row_is_excluded_and_reported(bundle: Bundle) -> None:
    total = next(t for t in bundle.report.totals if t.target == "rooms")
    assert total.records_in == 5 and total.rows_out == 3
    reasons = {e.source_id: e.reason for e in total.excluded}
    assert "icfa_factor" in reasons[f"rm_{rec('D')}"]
    assert f"rm_{rec('D')}" not in _rooms(bundle)


def test_assembled_document_validates(bundle: Bundle) -> None:
    assert bundle.report.document_valid
    doc = ProjectDocumentV1.model_validate(_doc(bundle))
    assert doc.project.bt_number == BT
    assert doc.tables.apertures[0].elements[0].glazing_id == "pglz_sym_v0glaz1"
    assert doc.tables.apertures[0].elements[0].row_span == (0, 0)


def test_override_promotes_a_formula_and_unwraps_a_lookup_keeping_the_map_target(bundle: Bundle) -> None:
    room = _rooms(bundle)[f"rm_{rec('A')}"]
    # The override line holds only {"promote": true}; field and unit come from the default map.
    assert room["custom_values"]["supply_airflow_m3h"] == pytest.approx(16.9901082)
    assert room["custom_values"]["number"] == "ERV-1"


def test_row_failing_its_model_is_excluded_and_links_to_it_are_cleared(bundle: Bundle) -> None:
    vents = next(t for t in bundle.report.totals if t.target == "ventilators")
    assert [e.source_id for e in vents.excluded] == [f"vent_{rec('X')}"]
    hall = _rooms(bundle)[f"rm_{rec('E')}"]
    assert hall["custom_links"].get("ventilator_id", []) == []
    link = next(lr for lr in bundle.report.links if lr.column == "VENT")
    assert any(u.linked_id == rec("X") and "failed validation" in u.reason for u in link.unresolved)


def test_document_validation_excludes_the_row_an_error_names(bundle: Bundle) -> None:
    raw = copy.deepcopy(_doc(bundle))
    bad = raw["tables"]["rooms"]["rows"][0]
    bad["floor_level"] = "opt_missing"
    report = Report(bt_number=BT, snapshot_extracted_at=STAMP)
    validated = validate_document(raw, {bad["id"]: "bad room"}, report)
    assert bad["id"] not in {row.id for row in validated.tables.rooms.rows}
    excluded = next(t for t in report.totals if t.target == "rooms").excluded
    assert [e.source_id for e in excluded] == ["bad room"] and "floor-level" in excluded[0].reason


def test_alias_makes_a_catalog_match_with_the_catalog_values_and_origin(bundle: Bundle) -> None:
    aliased = next(m for m in _doc(bundle)["tables"]["project_materials"] if m["id"] == "pmat_v0matAlias")
    assert (aliased["name"], aliased["conductivity_w_mk"]) == ("Alias Target", 0.25)  # V0 had «Old Name», 0.2
    assert aliased["catalog_origin"]["catalog_table"] == "materials"
    assert aliased["catalog_origin"]["catalog_record_id"] == rec("Q")


def test_assembly_override_and_na_status_mark_datasheet_not_required(bundle: Bundle) -> None:
    assemblies = {a["name"]: a for a in _doc(bundle)["tables"]["assemblies"]}
    assert assemblies["ROOF - B"]["exterior_condition"] == "ventilated"
    assert assemblies["WALL - A"]["exterior_condition"] == "outdoor_air"
    outer = next(m for m in _doc(bundle)["tables"]["project_materials"] if m["name"] == "Outer Board")
    assert (outer["specification_status"], outer["datasheet_status"], outer["datasheet_not_required"]) == (
        "na",
        "na",
        True,
    )
    assert any(d.topic == "Assemblies" for d in bundle.report.decisions)


def test_filter_names_take_the_catalog_spelling_and_unmatched_names_are_kept(bundle: Bundle) -> None:
    filters = _doc(bundle)["tables"]["manufacturer_filters"]
    assert filters["glazing_manufacturers_enabled"] == ["Glass Co", "Nobody"]
    assert any("«glass co» → «Glass Co»" in item for a in bundle.report.applied for item in a.items)
    assert any("«Nobody»" in w for w in bundle.report.warnings)


def test_confirmed_decision_moves_to_applied(bundle: Bundle) -> None:
    assert all(d.key != "Evidence status" for d in bundle.report.decisions)
    applied = next(a for a in bundle.report.applied if a.topic == "Evidence status")
    assert applied.applied.startswith("confirmed as listed")


def test_table_options_derive_a_unique_link_value_and_set_conditional_fields(bundle: Bundle) -> None:
    vents = {row["id"]: row for row in _doc(bundle)["tables"]["equipment"]["ervs"]["rows"]}
    first, second = vents[f"vent_{rec('V')}"], vents[f"vent_{rec('W')}"]
    assert first["notes"] == "Kitchen"  # one room reaches this ventilator
    assert second["notes"] is None  # no room reaches it: left empty and listed
    assert first["custom_values"]["model"] == "STD" and "model" not in second["custom_values"]
    derive = next(a for a in bundle.report.applied if "derive notes" in a.question)
    assert derive.items == ["«ERV-2»: no candidates; left empty"]


def test_override_table_with_the_same_source_replaces_the_default_map() -> None:
    source = SourceMatch(table_key="DHW_TANKS", table_name="DHW TANKS")
    mapfile = MapFile(tables=[TableMap(source=source, target="hot_water_tanks")])
    override = MapOverride(
        tables=[TableMap(source=source, target="hot_water_heaters")],
        columns={"DHW_TANKS": {"MODEL": ColumnSpec(field="model")}},
    )
    maps = merged_table_maps(mapfile, override)
    assert [m.target for m in maps] == ["hot_water_heaters"]
    assert maps[0].columns["MODEL"].field == "model"


# Phase 5 follow-ups (STATUS "Known follow-ups in the tools") and standing answers


def _add_table(config: TransformConfig, tid: str, name: str, fields: list[Any], records: list[Any]) -> None:
    root = config.snapshot_root / BT
    schema = json.loads((root / "airtable_direct" / "schema.json").read_text())
    schema["tables"].append({"id": tid, "name": name, "fields": fields})
    _write(root / "airtable_direct" / "schema.json", schema)
    _write(root / "airtable_direct" / "tables" / f"{tid}.json", records)


def _edit_json(path: Path, **changes: Any) -> None:
    _write(path, json.loads(path.read_text()) | changes)


CONFIG_MAP = {
    "source": {"table_name": "CONFIG"},
    "key_column": "FIELD_NAME",
    "value_column": "VALUE",
    "section_column": "SECTION",
    "status_section": "CERT_STATUS",
    "project_section": "PROJ_DATA",
    "step_prefix": "STEP_",
    "current_step_key": "CURRENT_STATUS",
    "project_fields": {"PROJECT_NAME": "name"},
}


def _config_table(config: TransformConfig, current: object, section: object = "CERT_STATUS") -> None:
    fields = [_field(f"fld{n}", n, "singleLineText") for n in ("FIELD_NAME", "VALUE", "SECTION")]
    steps = [
        {"id": rec(str(n)), "fields": {"FIELD_NAME": f"STEP_{n}", "VALUE": f"Step {n}", "SECTION": section}}
        for n in (1, 2, 3)
    ]
    now = {"FIELD_NAME": "CURRENT_STATUS", "VALUE": current, "SECTION": section}
    name = {"FIELD_NAME": "PROJECT_NAME", "VALUE": "Demo From Config", "SECTION": "PROJ_DATA"}
    _add_table(
        config,
        "tblConfig0000001",
        "CONFIG",
        fields,
        [*steps, {"id": rec("4"), "fields": now}, {"id": rec("5"), "fields": name}],
    )
    _edit_json(config.maps_dir / "default-map.json", config_table=CONFIG_MAP)


@pytest.mark.parametrize("current", ["nan", float("inf"), True])
def test_a_current_step_that_is_not_a_finite_number_marks_nothing_done(
    config: TransformConfig, current: object
) -> None:
    _config_table(config, current)
    items = cast(list[dict[str, Any]], build_bundle(config, BT).files["status_items.json"])
    assert {i["state"] for i in items} == {"todo"}


@pytest.mark.parametrize("current", [2, 2.0, "2"])
def test_a_numeric_current_step_marks_the_steps_up_to_it_done(config: TransformConfig, current: object) -> None:
    _config_table(config, current)
    items = cast(list[dict[str, Any]], build_bundle(config, BT).files["status_items.json"])
    assert [(i["source_key"], i["state"]) for i in items] == [
        ("STEP_1", "done"),
        ("STEP_2", "done"),
        ("STEP_3", "todo"),
    ]


def test_a_config_section_held_as_a_one_item_list_reads_as_its_value(config: TransformConfig) -> None:
    _config_table(config, 2, section=["CERT_STATUS"])
    items = cast(list[dict[str, Any]], build_bundle(config, BT).files["status_items.json"])
    assert [(i["source_key"], i["state"]) for i in items] == [
        ("STEP_1", "done"),
        ("STEP_2", "done"),
        ("STEP_3", "todo"),
    ]


def test_the_latest_model_file_is_chosen_by_date_not_by_text(config: TransformConfig) -> None:
    fields = [_field("fldDn", "DISPLAY_NAME", "singleLineText"), _field("fldDate", "DATE", "date")]
    records = [
        {"id": rec("s"), "fields": {"DISPLAY_NAME": "September", "DATE": "9/1/2025"}},
        {"id": rec("o"), "fields": {"DISPLAY_NAME": "October", "DATE": "10/1/2025"}},
        {"id": rec("a"), "fields": {"DISPLAY_NAME": "October 2", "DATE": "2025-10-02T10:00:00.000Z"}},
        {"id": rec("u"), "fields": {"DISPLAY_NAME": "Late Sept", "DATE": "2025-09-30T12:00:00-04:00"}},
    ]
    _add_table(config, "tblHbjson0000001", "HBJSON", fields, records)
    hbjson_map = {
        "source": {"table_name": "HBJSON"},
        "display_name_column": "DISPLAY_NAME",
        "model_column": "HBJSON_FILE",
        "date_column": "DATE",
    }
    _edit_json(config.maps_dir / "default-map.json", hbjson_table=hbjson_map)
    files = cast(list[dict[str, Any]], build_bundle(config, BT).files["hbjson_files.json"])
    assert [f["display_name"] for f in files if f["load"]] == ["October 2"]  # a datetime beats a plain date


def test_an_excluded_model_row_is_left_out_and_the_next_latest_loads(config: TransformConfig) -> None:
    fields = [_field("fldDn", "DISPLAY_NAME", "singleLineText"), _field("fldDate", "DATE", "date")]
    records = [
        {"id": rec("o"), "fields": {"DISPLAY_NAME": "Own", "DATE": "2025-09-01"}},
        {"id": rec("c"), "fields": {"DISPLAY_NAME": "Copied", "DATE": "2026-01-15"}},
    ]
    _add_table(config, "tblHbjson0000001", "HBJSON", fields, records)
    hbjson_map = {
        "source": {"table_name": "HBJSON"},
        "display_name_column": "DISPLAY_NAME",
        "model_column": "HBJSON_FILE",
        "date_column": "DATE",
    }
    _edit_json(config.maps_dir / "default-map.json", hbjson_table=hbjson_map)
    _edit_json(config.snapshot_root / BT / "map-override.json", exclude_records={rec("c"): "another project's model"})
    files = cast(list[dict[str, Any]], build_bundle(config, BT).files["hbjson_files.json"])
    assert [(f["display_name"], f["load"]) for f in files] == [("Own", True)]


def test_an_unresolved_link_is_listed_once_when_a_single_link_field_has_several(config: TransformConfig) -> None:
    path = config.snapshot_root / BT / "airtable" / "ROOMS_KEY.json"
    rooms = json.loads(path.read_text())
    rooms.append({"id": rec("F"), "fields": {"NAME": "Two vents", "ICFA": 1.0, "VENT": [rec("V"), rec("W"), rec("Z")]}})
    _write(path, rooms)
    link = next(lr for lr in build_bundle(config, BT).report.links if lr.column == "VENT")
    listed = [u.linked_id for u in link.unresolved if u.record_id == rec("F")]
    assert sorted(listed) == sorted([rec("V"), rec("W"), rec("Z")])


def test_project_metadata_questions_name_the_config_table_from_the_map(config: TransformConfig) -> None:
    _config_table(config, 1)
    _edit_json(config.maps_dir / "default-map.json", config_table={**CONFIG_MAP, "source": {"table_name": "SETTINGS"}})
    schema_path = config.snapshot_root / BT / "airtable_direct" / "schema.json"
    schema = json.loads(schema_path.read_text())
    schema["tables"][-1]["name"] = "SETTINGS"
    _write(schema_path, schema)
    decision = next(d for d in build_bundle(config, BT).report.decisions if d.key == "project:name")
    assert "Airtable «SETTINGS» has «Demo From Config»" in decision.question
    assert "CONFIG" not in decision.question


def test_an_override_phius_number_is_used_and_makes_the_project_phius(config: TransformConfig) -> None:
    _edit_json(config.snapshot_root / BT / "map-override.json", project={"phius_number": "1841"})
    project = cast(dict[str, Any], build_bundle(config, BT).files["project.json"])
    assert (project["phius_number"], project["cert_programs"]) == ("1841", ["phius"])


def test_an_empty_v0_phius_number_is_emitted_as_null(config: TransformConfig) -> None:
    project_row = {"id": 1, "name": "Demo", "bt_number": BT, "owner_id": 1, "phius_number": ""}
    _write(config.snapshot_root / BT / "v0" / "projects.json", [project_row])
    project = cast(dict[str, Any], build_bundle(config, BT).files["project.json"])
    assert project["phius_number"] is None  # the server stores an empty number as null


def test_filter_names_are_ordered_as_the_server_stores_them(config: TransformConfig) -> None:
    rows = [
        {"id": n, "manufacturer": name, "filter_type": "glazing", "is_enabled": True}
        for n, name in enumerate(["smartwin", "Zola", "Viking", "ZOLA"], start=1)
    ]
    _write(config.snapshot_root / BT / "v0" / "project_manufacturer_filters.json", rows)
    filters = _doc(build_bundle(config, BT))["tables"]["manufacturer_filters"]
    assert filters["glazing_manufacturers_enabled"] == ["smartwin", "Viking", "ZOLA"]  # casefold order, one per name


def test_a_used_manufacturer_the_filter_leaves_out_is_enabled(config: TransformConfig) -> None:
    rows = [{"id": 1, "manufacturer": "Nobody", "filter_type": "glazing", "is_enabled": True}]
    _write(config.snapshot_root / BT / "v0" / "project_manufacturer_filters.json", rows)
    aliases = {"glazing_types": {"GLASS MISS": "Glass Hit"}}  # a pick from «Glass Co»
    _edit_json(config.snapshot_root / BT / "map-override.json", catalog_aliases=aliases)
    filters = _doc(build_bundle(config, BT))["tables"]["manufacturer_filters"]
    assert filters["glazing_manufacturers_enabled"] == ["Glass Co", "Nobody"]  # the server refuses to strand a pick


def test_standing_answers_in_the_default_map_apply_unless_the_override_answers(config: TransformConfig) -> None:
    standing = {"Evidence status": "standing: as listed", "project:client": "standing: left empty"}
    _edit_json(config.maps_dir / "default-map.json", confirmed=standing)
    report = build_bundle(config, BT).report
    assert not {"Evidence status", "project:client"} & {d.key for d in report.decisions}
    applied = {a.topic: a.applied for a in report.applied}
    assert applied["Evidence status"].startswith("confirmed as listed (map-override.json")  # the override wins
    assert applied["Project metadata"] == "standing: left empty (default-map.json: confirmed['project:client'])"
    assert "Assemblies" in {d.key for d in report.decisions}  # not answered anywhere: still asked


def test_a_promote_line_on_a_stored_column_is_not_reported_as_a_promotion(config: TransformConfig) -> None:
    path = config.maps_dir / "default-map.json"
    data = json.loads(path.read_text())
    data["tables"][0]["columns"]["NAME"]["promote"] = True  # NAME is a stored text column
    _write(path, data)
    bundle = build_bundle(config, BT)
    name = next(c for c in bundle.report.columns if c.column == "NAME")
    assert name.disposition == "built-in"
    promoted = next(a for a in bundle.report.applied if a.question.startswith("Promote Airtable computed"))
    assert not any("«NAME»" in item for item in promoted.items)
    kitchen = _rooms(bundle)[f"rm_{rec('A')}"]
    assert kitchen.get("name", kitchen["custom_values"].get("name")) == "Kitchen"


def test_table_options_repeated_by_the_override_run_once() -> None:
    rule = SetField(field="model", value="STD", if_any=["airflow_rate_m3h"])
    derive = DeriveLink(field="notes", hops=[("rooms", "ventilator_id")], take="name")
    options = TableOptions(derive_links=[derive], set_fields=[rule])
    source = SourceMatch(table_name="VENTS")
    mapfile = MapFile(tables=[TableMap(source=source, target="ventilators", options=options)])
    override = MapOverride(table_options={"VENTS": options.model_copy(deep=True)})
    merged = merged_table_maps(mapfile, override)[0].options
    assert (merged.derive_links, merged.set_fields) == ([derive], [rule])


def test_an_override_rule_fills_a_field_before_a_conflicting_default_rule() -> None:
    source = SourceMatch(table_name="VENTS")
    default = TableOptions(set_fields=[SetField(field="model", value="DEFAULT", if_any=["airflow_rate_m3h"])])
    mapfile = MapFile(tables=[TableMap(source=source, target="ventilators", options=default)])
    mine = SetField(field="model", value="MINE", if_any=["airflow_rate_m3h"])
    override = MapOverride(table_options={"VENTS": TableOptions(set_fields=[mine])})
    assert [r.value for r in merged_table_maps(mapfile, override)[0].options.set_fields] == ["MINE", "DEFAULT"]


def test_an_unreadable_current_step_is_warned_about(config: TransformConfig) -> None:
    _config_table(config, "Step 4")
    report = build_bundle(config, BT).report
    assert any("holds «Step 4», not a step number" in w for w in report.warnings)


# Phase 5 §3.2: window types from Airtable unit, frame and glazing tables


UNITS, FRAMES, GLAZINGS = "tblUnits00000001", "tblFrames0000001", "tblGlazing000001"
WINDOW_MAP = {
    "units": {"table_name": "UNITS"},
    "frames": {"table_name": "FRAMES"},
    "glazings": {"table_name": "GLAZINGS"},
    "unit_name": "LABEL",
    "group_pattern": r"^(?P<type>.+?)(?:/c(?P<column>\d*)r(?P<row>\d*))?$",
    "width_mm": [{"column": "W [IN]", "factor": 25.4}],
    "height_mm": [{"column": "H [IN]", "factor": 25.4}],
    "sides": {"top": ["F TOP"], "right": ["F RIGHT"], "bottom": ["F BOT"], "left": ["F LEFT"]},
    "glazing": ["GLASS"],
    "operation": ["OP"],
    "operations": {"Turn": {"type": "swing"}, "Fixed": None},
    "install_columns": ["INST"],
    "frame_name": "FNAME",
    "frame_manufacturer": ["MAKER"],
    "frame_width_mm": [{"column": "FW [MM]"}],
    "frame_u_value": [{"column": "FU"}],
    "frame_psi_g": [{"column": "FPSI"}],
    "glazing_name": "GNAME",
    "glazing_u_value": [{"column": "GU"}],
    "glazing_g_value": [{"column": "GG"}],
}


def _unit(tag: str, label: str, w: float | None, h: float | None, frame: str | None, op: str | None) -> dict[str, Any]:
    fields: dict[str, Any] = {"LABEL": label, "OP": op}
    if w is not None and h is not None:
        fields |= {"W [IN]": w, "H [IN]": h}
    if frame is not None:
        fields |= {side: [frame] for side in ("F TOP", "F RIGHT", "F BOT", "F LEFT")} | {"GLASS": [rec("g")]}
    return {"id": rec(tag), "fields": fields}


def _windows(config: TransformConfig, units: list[dict[str, Any]], **override: Any) -> Bundle:
    root = config.snapshot_root / BT
    _write(root / "v0" / "apertures.json", [])
    _write(root / "v0" / "aperture_elements.json", [])
    text = lambda name: _field(f"fld{name.replace(' ', '')}", name, "singleLineText")  # noqa: E731
    link = lambda name, table: _field(f"fld{name.replace(' ', '')}", name, "multipleRecordLinks", linkedTableId=table)  # noqa: E731
    unit_fields = [text("LABEL"), text("OP"), _field("fldW", "W [IN]", "number"), _field("fldH", "H [IN]", "number")]
    unit_fields += [link(n, FRAMES) for n in ("F TOP", "F RIGHT", "F BOT", "F LEFT")] + [link("GLASS", GLAZINGS)]
    _add_table(config, UNITS, "UNITS", [*unit_fields, link("INST", "tblNowhere")], units)
    frame_fields = [text("FNAME"), text("MAKER"), _field("fldFw", "FW [MM]", "number"), _field("fldFu", "FU", "number")]
    frame_fields += [_field("fldFpsi", "FPSI", "number"), _field("fldSheet2", "SHEET", "multipleAttachments")]
    frames = [
        {"id": rec("f"), "fields": {"FNAME": "Frame One", "FW [MM]": 100, "FU": 1.0, "FPSI": 0.04}},
        {
            "id": rec("o"),
            "fields": {
                "FNAME": "Odd Frame",
                "MAKER": "Odd Co",
                "FW [MM]": 90,
                "FU": 0.9,
                "FPSI": 0.03,
                "SHEET": [{"id": "attOne", "filename": "erv.pdf"}],
            },
        },
    ]
    _add_table(config, FRAMES, "FRAMES", frame_fields, frames)
    glazing_fields = [text("GNAME"), _field("fldGu", "GU", "number"), _field("fldGg", "GG", "number")]
    _add_table(
        config,
        GLAZINGS,
        "GLAZINGS",
        glazing_fields,
        [{"id": rec("g"), "fields": {"GNAME": "Glass Hit", "GU": 0.6, "GG": 0.5}}],
    )
    _edit_json(config.maps_dir / "default-map.json", window_units=WINDOW_MAP)
    if override:
        _edit_json(config.snapshot_root / BT / "map-override.json", **override)
    return build_bundle(config, BT)


def _types(bundle: Bundle) -> dict[str, dict[str, Any]]:
    return {a["name"]: a for a in _doc(bundle)["tables"]["apertures"]}


def test_airtable_units_become_window_types_on_a_grid_with_frames_glazing_and_operation(
    config: TransformConfig,
) -> None:
    units = [
        _unit("a", "A/c1r1", 40, 30, rec("f"), "Turn"),
        _unit("b", "A/c1r2", 40, 20, rec("f"), "Fixed"),
        _unit("c", "A/c2r1", 20, 50, rec("o"), "Weird"),  # spans both rows: 50 = 30 + 20
        _unit("d", "B", 30, 30, None, None),
        _unit("e", "C", None, None, rec("f"), None),
    ]
    units[0]["fields"]["INST"] = [rec("i")]
    bundle = _windows(config, units, window_units_first_row="top")
    types = _types(bundle)
    assert sorted(types) == ["A", "B"]
    a = types["A"]
    assert a["row_heights_mm"] == pytest.approx([762.0, 508.0]) and a["column_widths_mm"] == pytest.approx(
        [1016.0, 508.0]
    )
    elements = {e["name"]: e for e in a["elements"]}
    assert (elements["A/c2r1"]["row_span"], elements["A/c2r1"]["column_span"]) == ([0, 1], [1, 1])
    assert elements["A/c1r1"]["frames"] == {s: f"pfrm_sym_{rec('f')}" for s in ("top", "right", "bottom", "left")}
    assert elements["A/c1r1"]["glazing_id"] == f"pglz_sym_{rec('g')}"
    assert elements["A/c1r1"]["operation"] == {"type": "swing", "directions": []}
    assert elements["A/c1r2"]["operation"] is None and elements["A/c2r1"]["operation"] is None
    assert types["B"]["elements"][0]["frames"]["top"] is None and types["B"]["elements"][0]["glazing_id"] is None
    total = next(t for t in bundle.report.totals if t.target == "apertures")
    assert (total.records_in, total.rows_out) == (5, 2)
    assert [(e.source_id, "no width or height" in e.reason) for e in total.excluded] == [(rec("e"), True)]
    built = next(a.applied for a in bundle.report.applied if a.topic == "Airtable windows")
    assert built.startswith("2 window types built: 1 with a frame on every side") and "1 geometry only" in built
    assert "airtable_windows:first_row" in {d.key for d in bundle.report.decisions}
    assert any("«Weird»" in w for w in bundle.report.warnings)
    assert any(w.startswith("1 window units link install psi rows") for w in bundle.report.warnings)


def test_row_one_is_the_bottom_row_unless_the_project_says_top(config: TransformConfig) -> None:
    units = [_unit("a", "D/c1r1", 30, 40, rec("f"), "Turn"), _unit("b", "D/c1r2", 30, 10, rec("f"), "Fixed")]
    bottom = {e["name"]: e["row_span"] for e in _types(_windows(config, units))["D"]["elements"]}
    assert bottom == {"D/c1r1": [1, 1], "D/c1r2": [0, 0]}
    top = {
        e["name"]: e["row_span"] for e in _types(_windows(config, units, window_units_first_row="top"))["D"]["elements"]
    }
    assert top == {"D/c1r1": [0, 0], "D/c1r2": [1, 1]}


def test_a_unit_taller_than_the_rows_it_spans_excludes_its_type(config: TransformConfig) -> None:
    units = [
        _unit("a", "E/c1r1", 20, 30, rec("f"), None),
        _unit("b", "E/c1r2", 20, 20, rec("f"), None),
        _unit("c", "E/c2r1", 20, 70, rec("f"), None),
    ]
    bundle = _windows(config, units, window_units_first_row="top")
    assert "E" not in _types(bundle)
    total = next(t for t in bundle.report.totals if t.target == "apertures")
    assert all("1778 mm tall but spans rows summing to 1270" in e.reason for e in total.excluded)


def test_airtable_frames_and_glazings_resolve_by_catalog_name_and_misses_are_asked(config: TransformConfig) -> None:
    bundle = _windows(config, [_unit("a", "A", 40, 30, rec("f"), None), _unit("b", "B", 40, 30, rec("o"), None)])
    frames = {f["name"]: f for f in _doc(bundle)["tables"]["project_frames"]}
    assert frames["Frame One"]["catalog_origin"]["catalog_record_id"] == rec("F")
    assert frames["Odd Frame"]["catalog_origin"] is None
    assert (frames["Odd Frame"]["manufacturer"], frames["Odd Frame"]["width_mm"]) == ("Odd Co", 90)
    symbolic = {s["name"]: s for s in cast(dict[str, Any], bundle.files["id_map.json"])["symbolic"]["project_frames"]}
    assert symbolic["Odd Frame"]["loader_action"] == "BLOCKED: no catalog row"
    assert symbolic["Frame One"]["catalog_record_id"] == rec("F")
    misses = next(d for d in bundle.report.decisions if d.topic == "Catalog: frames and glazings")
    assert any("«Odd Frame»" in item for item in misses.items)


def test_airtable_frames_aliased_to_one_catalog_row_become_one_project_frame(config: TransformConfig) -> None:
    units = [_unit("a", "A", 40, 30, rec("f"), None), _unit("b", "B", 40, 30, rec("o"), None)]
    bundle = _windows(config, units, catalog_aliases={"frame_types": {"Odd Frame": "Frame One"}})
    doc = _doc(bundle)
    frames = doc["tables"]["project_frames"]
    assert [f["name"] for f in frames] == ["Frame One"]
    sides = {s for a in doc["tables"]["apertures"] for e in a["elements"] for s in e["frames"].values()}
    assert sides == {frames[0]["id"]}  # both units point at the one row the server will pick


def test_the_window_tables_are_disposed_as_consumed_and_keep_their_files(config: TransformConfig) -> None:
    bundle = _windows(config, [_unit("a", "A", 40, 30, rec("o"), None)])
    reasons = {n.source: n.reason for n in bundle.report.not_migrated}
    assert reasons["«UNITS»"].startswith("window types built") and "«FRAMES»" in reasons
    assert not any("«UNITS»" in d.question for d in bundle.report.decisions if d.key == "No home")
    assets = cast(dict[str, Any], bundle.files["assets.json"])["assets"]
    links = [link for a in assets for link in a["links"] if link["source_table"] == "FRAMES"]
    assert [link["source_row"] for link in links] == [rec("o")]


def test_copied_window_units_are_asked_and_v0_window_types_win(config: TransformConfig) -> None:
    path = config.inherited_rows
    inherited = json.loads(path.read_text())
    inherited["projects"][BT][UNITS] = {rec("a"): {"also_in": ["1111"], "identical_in": ["1111"]}}
    _write(path, inherited)
    bundle = _windows(config, [_unit("a", "A", 40, 30, rec("f"), None)])
    assert "airtable_windows:inherited" in {d.key for d in bundle.report.decisions}

    _v0(config.snapshot_root / BT)  # V0 holds window types again: the unit table is not read
    v0_first = build_bundle(config, BT)
    assert [a["id"] for a in _doc(v0_first)["tables"]["apertures"]] == ["apt_v05"]


def test_a_unit_spanning_rows_tiles_when_row_one_is_the_bottom(config: TransformConfig) -> None:
    units = [
        _unit("a", "A/c1r1", 40, 30, rec("f"), None),
        _unit("b", "A/c1r2", 40, 20, rec("f"), None),
        _unit("c", "A/c2r1", 20, 50, rec("f"), None),
    ]
    a = _types(_windows(config, units))["A"]  # the default: row 1 is the bottom row
    assert a["row_heights_mm"] == pytest.approx([508.0, 762.0])
    spans = {e["name"]: (e["row_span"], e["column_span"]) for e in a["elements"]}
    assert spans == {"A/c1r1": ([1, 1], [0, 0]), "A/c1r2": ([0, 0], [0, 0]), "A/c2r1": ([0, 1], [1, 1])}


def test_units_that_disagree_on_a_column_width_exclude_their_type(config: TransformConfig) -> None:
    units = [_unit("a", "A/c1r1", 40, 30, rec("f"), None), _unit("b", "A/c1r2", 41, 20, rec("f"), None)]
    bundle = _windows(config, units)
    assert _types(bundle) == {}
    excluded = next(d for d in bundle.report.decisions if d.key == "airtable_windows:excluded")
    assert excluded.items == ["«A» (2 units): column 1 width differs between units (1016, 1041.4 mm)"]


def test_blank_names_and_non_finite_sizes_are_not_read_as_values(config: TransformConfig) -> None:
    blank = _unit("a", "", 40, 30, rec("f"), None)
    del blank["fields"]["LABEL"]
    infinite = _unit("b", "B", 40, 30, rec("f"), None)
    infinite["fields"]["W [IN]"] = "inf"
    bundle = _windows(config, [blank, infinite])
    assert sorted(_types(bundle)) == [rec("a")]  # a unit with no name is named by its record id
    total = next(t for t in bundle.report.totals if t.target == "apertures")
    assert [e.source_id for e in total.excluded] == [rec("b")]


def test_excluded_window_units_are_left_out_and_copied_ones_are_listed(config: TransformConfig) -> None:
    path = config.inherited_rows
    inherited = json.loads(path.read_text())
    inherited["projects"][BT][UNITS] = {rec("b"): {"also_in": ["1111"], "identical_in": ["1111"]}}
    _write(path, inherited)
    units = [_unit("a", "A", 40, 30, rec("f"), None), _unit("b", "B", 40, 30, rec("f"), None)]
    bundle = _windows(config, units, exclude_records={rec("b"): "another project's window"})
    assert sorted(_types(bundle)) == ["A"]
    rows = next(t for t in bundle.report.inherited if t.table == "«UNITS»").rows
    assert [(r.record_id, r.excluded) for r in rows] == [(rec("b"), True)]
    assert "airtable_windows:inherited" not in {d.key for d in bundle.report.decisions}  # nothing copied is built
    mapped = next(d for d in bundle.report.decisions if d.key == "Inherited rows")
    assert not any("UNITS" in item for item in mapped.items)  # the mapped tables' question leaves window units out


def test_each_side_takes_its_own_frame_and_untileable_grids_are_excluded(config: TransformConfig) -> None:
    sided = _unit("a", "A", 40, 30, rec("f"), "Turn")
    sided["fields"]["F BOT"] = [rec("o")]
    del sided["fields"]["F LEFT"]
    units = [
        sided,
        _unit("b", "H/c1r1", 20, 30, rec("f"), None),  # column 2 starts at row 2: a hole at column 2, row 1
        _unit("c", "H/c1r2", 20, 20, rec("f"), None),
        _unit("d", "H/c2r2", 20, 20, rec("f"), None),
        _unit("e", "D/c1r1", 20, 20, rec("f"), None),
        _unit("g", "D/c1r1", 20, 20, rec("f"), None),  # the same position twice
    ]
    bundle = _windows(config, units, window_units_first_row="top")
    frames = _types(bundle)["A"]["elements"][0]["frames"]
    assert frames == {
        "top": f"pfrm_sym_{rec('f')}",
        "right": f"pfrm_sym_{rec('f')}",
        "bottom": f"pfrm_sym_{rec('o')}",
        "left": None,
    }
    items = next(d for d in bundle.report.decisions if d.key == "airtable_windows:excluded").items
    assert items[0] == "«D» (2 units): two units at column 1, row 1"
    assert items[1].startswith("«H» (3 units): ") and "not covered" in items[1] and "input_value" not in items[1]


def test_airtable_window_checks_are_reported_apart_from_v0_comparisons(config: TransformConfig) -> None:
    from scripts._v0_transform_report import render

    bundle = _windows(config, [_unit("a", "A", 40, 30, rec("f"), None)])
    check = next(c for c in bundle.report.aperture_checks if c.name == "A")
    # Nothing to compare: flagged only for the calculator's own warning (the catalog glazing has no U-value).
    assert check.v0_u is None and "built from Airtable" in check.note
    assert check.flagged and "is incomplete" in check.note
    assert "Window types within 0.5%: 0 of 0. 1 built from Airtable have no V0 value to compare." in render(
        bundle.report
    )
