"""V0 migration loader (Phase 3) on a tiny synthetic bundle and a fake MCP server.

Every fixture is built here under ``tmp_path``; nothing reads real project data
and nothing contacts a server. ``FakeServer`` keeps just enough document state
for the loader's call sequence to round-trip, so the read-back diff is real.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import TypeAdapter

from features.envelope.commands.registry import apply_command
from features.envelope.models import EnvelopeCommand
from features.project_document.document import ProjectMaterial
from features.project_document.envelope_models import APERTURE_DEFAULT_FRAME_ID, APERTURE_DEFAULT_GLAZING_ID
from features.project_document.templates import empty_project_document
from features.projects.models import CreateProjectRequest
from scripts import v0_load
from scripts._v0_load_bundle import (
    BundleError,
    IdMaps,
    asset_plan,
    load_bundle,
    remap,
    row_tables,
    symbolic_references,
    table_options,
    verify_files,
)
from scripts._v0_load_client import Credentials, LoadError, Phn, ToolError, read_credentials
from scripts._v0_load_diff import ABSENT, check_apertures, check_assemblies, deep_diff, split_allowed
from scripts._v0_load_envelope import MAX_COMMANDS, assembly_batches, assembly_commands, membrane_materials
from scripts._v0_load_preflight import resolve_by_name
from scripts._v0_load_run import LoadOptions, LoadResult, Log, PreflightFailed, load
from scripts._v0_transform_targets import TARGET_TABLES

BT = "9999"
NEW_BT = "NEW-1"
LOCAL = "http://localhost:8000"
STAMP = "2026-01-01T00:00:00Z"
FILES = {"asset_sym_aaa": b"%PDF-a", "asset_sym_bbb": b"%PDF-b", "asset_sym_hb": b"{}", "asset_sym_epw": b"LOC"}
WRITE_TOOLS = {
    "create_project",
    "create_asset_upload_intents",
    "replace_table",
    "apply_envelope_command",
    "apply_aperture_command",
    "create_status_items",
    "save_draft",
    "save_draft_as",
}


def _origin(record: str, table: str) -> dict[str, Any]:
    return {
        "catalog_record_id": record,
        "catalog_table": table,
        "catalog_schema_version": None,
        "catalog_version_id": None,
        "local_overrides": [],
        "synced_at": STAMP,
    }


def _seg(sid: str, order: int, material: str | None, width: float = 400.0) -> dict[str, Any]:
    return {
        "id": sid,
        "order": order,
        "width_mm": width,
        "is_continuous_insulation": False,
        "steel_stud_spacing_mm": None,
        "project_material_id": material,
        "use_site_notes": None,
        "photo_asset_ids": [],
        "photo_status": "needed",
        "photo_not_required": False,
    }


def _evidence(**over: Any) -> dict[str, Any]:
    base = {
        "specification_status": "needed",
        "datasheet_status": "needed",
        "photo_status": "needed",
        "datasheet_not_required": False,
        "photo_not_required": False,
        "datasheet_asset_ids": [],
        "photo_asset_ids": [],
    }
    return {**base, **over}


def _document() -> dict[str, Any]:
    doc = empty_project_document(CreateProjectRequest(name="Demo", bt_number=BT, cert_programs=[])).model_dump(
        mode="json"
    )
    t = doc["tables"]
    t["project_materials"] = [
        {
            "id": "pmat_a",
            "name": "Mat A",
            "catalog_origin": _origin("recMatBundle", "materials"),
            "datasheet_asset_ids": ["asset_sym_aaa"],
        }
    ]
    t["assemblies"] = [
        {
            "id": "asm_1",
            "name": "WALL - A",
            "type": "wall",
            "orientation": "first_layer_outside",
            "exterior_condition": "ground",
            "air_barrier": None,
            "layers": [
                {"id": "lyr_1", "order": 0, "thickness_mm": 100.0, "segments": [_seg("seg_1", 0, "pmat_a")]},
                {
                    "id": "lyr_2",
                    "order": 1,
                    "thickness_mm": 50.0,
                    "segments": [_seg("seg_2", 0, "pmat_a"), _seg("seg_3", 1, None, 300.0)],
                },
            ],
        }
    ]
    t["project_frames"] = [
        {
            "id": "pfrm_sym_f1",
            "name": "Maker | Frame",
            "manufacturer": "Maker",
            "u_value_w_m2k": 1.0,
            "catalog_origin": _origin("recFrameBundle", "frame_types"),
            **_evidence(specification_status="complete"),
        }
    ]
    t["project_glazings"] = [
        {
            "id": "pglz_sym_g1",
            "name": "Maker | Glass",
            "manufacturer": "Maker",
            "u_value_w_m2k": 0.6,
            "catalog_origin": _origin("recGlzBundle", "glazing_types"),
            **_evidence(),
        }
    ]
    t["apertures"] = [
        {
            "id": "apt_1",
            "name": "A",
            "elements": [{"id": "aptel_1", "frames": {"top": "pfrm_sym_f1"}, "glazing_id": "pglz_sym_g1"}],
        }
    ]
    t["manufacturer_filters"] = {"frame_manufacturers_enabled": ["Maker"], "glazing_manufacturers_enabled": ["Maker"]}
    t["equipment"]["fans"]["rows"] = [
        {"id": "fan_1", "custom_values": {"name": "F1"}, "datasheet_asset_ids": ["asset_sym_bbb"]}
    ]
    t["rooms"]["field_defs"].append(
        {"field_key": "cf_fan", "field_type": "linked_record", "config": {"target_table_path": ["equipment", "fans"]}}
    )
    t["rooms"]["rows"] = [{"id": "rm_1", "custom_values": {"cf_note": "x"}, "custom_links": {"cf_fan": ["fan_1"]}}]
    doc["single_select_options"]["rooms.cf_sel"] = [{"id": "opt_a", "label": "A", "color": "#aaaaaa", "order": 0}]
    return doc


def _write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def _manifest_entry(sym: str, data: bytes, kind: str = "datasheet") -> dict[str, Any]:
    return {
        "symbolic_id": sym,
        "asset_kind": kind,
        "mime_type": "application/pdf",
        "original_filename": f"{sym}.pdf",
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "snapshot_path": f"files/{sym}.bin",
    }


@pytest.fixture
def bundle_dir(tmp_path: Path) -> Path:
    snap = tmp_path / "snapshots" / BT
    files = {**FILES, "asset_sym_unused": b"never-uploaded"}
    for sym, data in files.items():
        (snap / "files").mkdir(parents=True, exist_ok=True)
        (snap / "files" / f"{sym}.bin").write_bytes(data)
    out = tmp_path / "bundles" / BT
    _write(out / "document.json", _document())
    _write(
        out / "project.json",
        {
            "name": "Demo",
            "bt_number": BT,
            "cert_programs": [],
            "client": None,
            "phius_number": None,
            "phius_dropbox_url": None,
        },
    )
    kinds = {"asset_sym_hb": "hbjson", "asset_sym_epw": "epw"}
    _write(
        out / "assets.json",
        {
            "snapshot_root": f"snapshots/{BT}",
            "assets": [_manifest_entry(s, d, kinds.get(s, "datasheet")) for s, d in files.items()],
        },
    )
    _write(
        out / "status_items.json",
        [
            {
                "title": "Step 1",
                "state": "done",
                "completion_date": None,
                "description": None,
                "order_index": 0,
                "source_key": "s1",
            },
            {
                "title": "Step 2",
                "state": "todo",
                "completion_date": None,
                "description": "d",
                "order_index": 1,
                "source_key": "s2",
            },
        ],
    )
    _write(
        out / "hbjson_files.json",
        [
            {"display_name": "old", "load": False, "hbjson": [{"symbolic_asset_id": "asset_sym_unused"}], "epw": []},
            {
                "display_name": "M1",
                "load": True,
                "hbjson": [{"symbolic_asset_id": "asset_sym_hb"}],
                "epw": [{"symbolic_asset_id": "asset_sym_epw"}],
            },
        ],
    )
    _write(
        out / "report.json",
        {"assembly_checks": [{"name": "WALL - A", "new_r_si": 2.5}], "aperture_checks": [{"name": "A", "new_u": 0.8}]},
    )
    _write(out / "id_map.json", {})
    return out


@dataclass
class _Text:
    text: str


@dataclass
class _Result:
    content: list[_Text]
    isError: bool = False


class FakeServer:
    """Answers the loader's tools and keeps the draft body it writes."""

    def __init__(self, taken: tuple[str, ...] = (), uploaded: dict[str, str] | None = None) -> None:
        self.body = empty_project_document(
            CreateProjectRequest(name="Demo", bt_number=BT, cert_programs=[])
        ).model_dump(mode="json")
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.taken = taken
        self.existing_assets = uploaded or {}  # sha -> upload_status of a row already in the project
        self.catalog = {
            "materials": [{"id": "recMatBundle", "name": "Mat A"}, {"id": "recMatOther", "name": "Mat A"}],
            "frames": [{"id": "recFrameTarget", "name": "Maker | Frame"}],
            "glazings": [{"id": "recGlzTarget", "name": "Maker | Glass"}],
        }
        self.status: list[dict[str, Any]] = []
        self.stamp_done_dates = False
        self.r_value = 2.5
        self.minted = 0
        self.puts: list[tuple[str, bytes]] = []
        self.listing_hides_taken = False
        self.model_readable = True
        self.model_row: dict[str, Any] = {}
        self.project_meta: dict[str, Any] = {}
        self.saved_body: dict[str, Any] = {}
        self.draft_committed = False
        self.weather_ref: str | None = None
        self.model_status = ""

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> _Result:
        args = copy.deepcopy(arguments or {})
        self.calls.append((name, args))
        try:
            data = getattr(self, "t_" + name)(args)
        except _Refuse as exc:
            return _Result([_Text(json.dumps({"code": exc.code, "message": exc.code}))], isError=True)
        return _Result([_Text(json.dumps(data))])

    def tools(self) -> list[str]:
        return [name for name, _ in self.calls]

    def _mint(self, prefix: str) -> str:
        self.minted += 1
        return f"{prefix}_t{self.minted}"

    # reads
    def t_list_projects(self, _: dict[str, Any]) -> Any:
        visible = () if self.listing_hides_taken else self.taken
        return {"projects": [{"id": "other", "bt_number": bt} for bt in visible]}

    def _catalog(self, family: str, args: dict[str, Any]) -> Any:
        return {"items": [r for r in self.catalog[family] if args["query"] in r["name"]], "truncated": False}

    def t_search_catalog_materials(self, args: dict[str, Any]) -> Any:
        return self._catalog("materials", args)

    def t_list_catalog_frame_types(self, args: dict[str, Any]) -> Any:
        return self._catalog("frames", args)

    def t_list_catalog_glazing_types(self, args: dict[str, Any]) -> Any:
        return self._catalog("glazings", args)

    def t_get_document(self, args: dict[str, Any]) -> Any:
        saved = args["version_id"] == "ver_saved" or self.draft_committed  # a committed draft reads as the version
        body = self.saved_body if saved else self.body
        return {
            "version_body_etag": "ve",
            "draft_etag": None if saved else "de",
            "source": "version" if saved else "draft",
            "body": copy.deepcopy(body),
        }

    def t_get_project(self, _: dict[str, Any]) -> Any:
        return {"project": {**self.project_meta}, "active_version": {"id": "ver_1"}, "versions": []}

    def t_get_envelope_assembly_thermal(self, _: dict[str, Any]) -> Any:
        return {"r_construction_m2k_w": self.r_value}

    def t_calculate_aperture_u_values(self, _: dict[str, Any]) -> Any:
        return {
            "results": [
                {"aperture_type_id": a["id"], "window_u_value_w_m2k": 0.8} for a in self.body["tables"]["apertures"]
            ]
        }

    def t_list_status_items(self, _: dict[str, Any]) -> Any:
        return {"items": copy.deepcopy(self.status)}

    # writes
    def t_create_project(self, args: dict[str, Any]) -> Any:
        if args["bt_number"] in self.taken:
            raise _Refuse("bt_number_taken")
        self.body["project"]["bt_number"] = args["bt_number"]
        self.project_meta = {k: v for k, v in args.items()}
        return {"project": {"id": "proj_1"}, "active_version": {"id": "ver_1"}, "versions": []}

    def t_create_asset_upload_intents(self, args: dict[str, Any]) -> Any:
        out = []
        for i, item in enumerate(args["items"]):
            status = self.existing_assets.get(item["content_hash_sha256"])
            if status:
                out.append(
                    {
                        "index": i,
                        "ok": True,
                        "duplicate_of": "asset_old",
                        "upload_url": None,
                        "asset": {"id": "asset_old", "upload_status": status},
                    }
                )
            else:
                out.append(
                    {
                        "index": i,
                        "ok": True,
                        "duplicate_of": None,
                        "upload_url": f"http://localhost:9000/u/{i}",
                        "asset": {"id": self._mint("asset")},
                    }
                )
        return {"items": out, "partial_failure": False}

    def t_complete_asset_uploads(self, args: dict[str, Any]) -> Any:
        return {
            "items": [{"index": i, "asset_id": a, "ok": True} for i, a in enumerate(args["asset_ids"])],
            "partial_failure": False,
        }

    def t_replace_table(self, args: dict[str, Any]) -> Any:
        name, rows = args["table_name"], args["rows"]
        tables = self.body["tables"]
        if name in ("project_materials", "apertures"):
            tables[name] = rows
        elif name == "assembly_segments":
            segments = {s["id"]: s for a in tables["assemblies"] for x in a["layers"] for s in x["segments"]}
            for row in rows:
                segments[row["id"]].update(row)
        elif name in TARGET_TABLES:
            node = tables
            for part in TARGET_TABLES[name].path:
                node = node[part]
            node["rows"], node["field_defs"] = rows["rows"], rows["field_defs"]
            self.body["single_select_options"].update(rows["single_select_options"])
        else:
            raise AssertionError(f"unexpected replace_table {name}")
        return {"draft_etag": "de2"}

    def t_apply_envelope_command(self, args: dict[str, Any]) -> Any:
        t = self.body["tables"]
        for c in args["commands"]:
            kind = c["kind"]
            asm = next((a for a in t["assemblies"] if a["id"] == c.get("assembly_id")), None)
            if kind == "create_assembly":
                seg = _seg(c["segment_id"], 0, None, c["width_mm"])
                layer = {"id": c["layer_id"], "order": 0, "thickness_mm": c["thickness_mm"], "segments": [seg]}
                keys = ("name", "type", "orientation", "exterior_condition")
                t["assemblies"].append(
                    {"id": c["assembly_id"], **{k: c[k] for k in keys}, "air_barrier": None, "layers": [layer]}
                )
            elif kind == "add_layer":
                assert asm is not None
                at = next(i for i, x in enumerate(asm["layers"]) if x["id"] == c["target_layer_id"])
                layer = {
                    "id": c["layer_id"],
                    "order": 0,
                    "thickness_mm": c["thickness_mm"],
                    "segments": [_seg(c["segment_id"], 0, None)],
                }
                asm["layers"].insert(at + 1, layer)
                for i, x in enumerate(asm["layers"]):
                    x["order"] = i
            elif kind == "add_segment":
                assert asm is not None
                layer = next(x for x in asm["layers"] if x["id"] == c["layer_id"])
                layer["segments"].append(_seg(c["segment_id"], len(layer["segments"]), None, c["width_mm"]))
            elif kind in ("update_segment", "pick_project_material", "update_segment_use_site_notes"):
                assert asm is not None
                seg = next(s for x in asm["layers"] for s in x["segments"] if s["id"] == c["segment_id"])
                seg.update({k: v for k, v in c.items() if k not in ("kind", "assembly_id", "layer_id", "segment_id")})
            elif kind == "set_assembly_air_barrier":
                assert asm is not None
                asm["air_barrier"] = c["air_barrier"]
            elif kind == "remove_project_frame":
                t["project_frames"] = [f for f in t["project_frames"] if f["id"] != c["project_frame_id"]]
            elif kind == "remove_project_glazing":
                t["project_glazings"] = [g for g in t["project_glazings"] if g["id"] != c["project_glazing_id"]]
            elif kind in ("update_project_frame", "update_project_glazing"):
                table, key = (
                    ("project_frames", "project_frame_id")
                    if kind.endswith("frame")
                    else ("project_glazings", "project_glazing_id")
                )
                row = next(r for r in t[table] if r["id"] == c[key])
                row.update({k: v for k, v in c.items() if k not in ("kind", key)})
            else:
                raise AssertionError(f"unexpected envelope command {kind}")
        return {"draft_etag": "de3"}

    def _picked(self, table: str, prefix: str, ref: dict[str, Any]) -> None:
        rows = self.body["tables"][table]
        record = ref["catalog_origin"]["catalog_record_id"]
        if any(r["catalog_origin"]["catalog_record_id"] == record for r in rows):
            return
        origin = {**ref["catalog_origin"], "synced_at": "2026-12-31T00:00:00Z", "catalog_schema_version": 1}
        rows.append({**ref, "id": self._mint(prefix), **_evidence(), "catalog_origin": origin})

    def t_apply_aperture_command(self, args: dict[str, Any]) -> Any:
        c, t = args["command"], self.body["tables"]
        if c["kind"] == "createApertureType":
            t["apertures"].append({"id": "apt_tmp", "name": c["proposed_name"], "elements": [{"id": "aptel_tmp"}]})
            self._picked(
                "project_frames",
                "pfrm",
                {"name": "PHN-Default-Frame", "catalog_origin": _origin(APERTURE_DEFAULT_FRAME_ID, "frame_types")},
            )
            self._picked(
                "project_glazings",
                "pglz",
                {
                    "name": "PHN-Default-Glass",
                    "u_value_w_m2k": 1.0,
                    "catalog_origin": _origin(APERTURE_DEFAULT_GLAZING_ID, "glazing_types"),
                },
            )
        elif c["kind"] == "pickFrame":
            self._picked("project_frames", "pfrm", c["frame"])
        elif c["kind"] == "pickGlazing":
            self._picked("project_glazings", "pglz", c["glazing"])
        elif c["kind"] == "setManufacturerFilters":
            t["manufacturer_filters"] = {k: v for k, v in c.items() if k != "kind"}
        else:
            raise AssertionError(f"unexpected aperture command {c['kind']}")
        return {"response": {"draft_etag": "de4"}}

    def t_create_hbjson_file(self, args: dict[str, Any]) -> Any:
        self.model_status = "pending"
        self.model_row = {"id": "hbf_1", "asset_id": args["asset_id"], "display_name": args["display_name"]}
        return {**self.model_row, "extraction_status": "pending"}

    def t_list_hbjson_spaces(self, _: dict[str, Any]) -> Any:
        if self.model_readable:
            self.model_status = "success"
            return {"spaces": []}
        self.model_status = "failed"
        raise _Refuse("hbjson_extraction_failed")

    def t_list_hbjson_files(self, _: dict[str, Any]) -> Any:
        return {"items": [{**self.model_row, "extraction_status": self.model_status}]}

    def t_attach_weather_source(self, args: dict[str, Any]) -> Any:
        self.weather_ref = args["epw_asset_id"]
        return {}

    def t_create_status_items(self, args: dict[str, Any]) -> Any:
        created = []
        for item in args["items"]:
            row = {**item, "id": self._mint("st")}
            if self.stamp_done_dates and item["state"] == "done" and item["completion_date"] is None:
                row["completion_date"] = "2026-12-09"
            created.append(row)
        self.status.extend(created)
        return {"items": copy.deepcopy(created)}

    def t_list_project_climate_sources(self, _: dict[str, Any]) -> Any:
        return {"items": [{"kind": "weather", "ref": self.weather_ref}] if self.weather_ref else []}

    def t_update_status_item(self, args: dict[str, Any]) -> Any:
        row = next(s for s in self.status if s["id"] == args["item_id"])
        row.update(args["changes"])
        return row

    def t_save_draft(self, args: dict[str, Any]) -> Any:
        if self.draft_committed:
            raise ToolError("save_draft", '{"code":"draft_not_found"}')
        if args.get("if_match") != "ve":
            raise ToolError("save_draft", '{"code":"version_etag_mismatch"}')
        self.saved_body = copy.deepcopy(self.body)
        self.draft_committed = True
        return {"version": {"id": args["version_id"]}}

    def t_save_draft_as(self, args: dict[str, Any]) -> Any:
        self.saved_body = copy.deepcopy(self.body)
        return {"version": {"id": "ver_saved", "name": args["name"]}}


class _Refuse(Exception):
    def __init__(self, code: str) -> None:
        self.code = code


def _run(
    server: FakeServer,
    bundle_dir: Path,
    tmp_path: Path,
    api: str = LOCAL,
    save_as: str | None = None,
    save: bool = False,
) -> LoadResult:
    async def put(url: str, data: bytes, content_type: str) -> int:
        server.puts.append((url, data))
        return 200

    options = LoadOptions(api=api, bt_number=NEW_BT, out_dir=tmp_path / "out", save_as=save_as, save=save)
    result = asyncio.run(load(Phn(server), load_bundle(bundle_dir), options, put, Log(None)))
    return result


def test_full_load_round_trips_with_only_the_pick_stamps_different(bundle_dir: Path, tmp_path: Path) -> None:
    server = FakeServer()
    result = _run(server, bundle_dir, tmp_path)
    diff = json.loads((tmp_path / "out" / "load_diff.json").read_text())
    assert result.passed, diff["unexpected"]
    assert result.allowed == 4  # synced_at and catalog_schema_version on one frame and one glazing
    assert diff["counts"]["equal"]
    assert "save_draft_as" not in server.tools()
    maps = json.loads((tmp_path / "out" / "load_id_maps.json").read_text())
    assert maps["catalog"] == {
        "recMatBundle": "recMatBundle",
        "recFrameBundle": "recFrameTarget",
        "recGlzBundle": "recGlzTarget",
    }
    assert set(maps["assets"]) == set(FILES)


def test_a_built_in_default_glazing_verifies_in_the_order_the_server_keeps(bundle_dir: Path, tmp_path: Path) -> None:
    doc_path = bundle_dir / "document.json"
    doc = json.loads(doc_path.read_text())
    default = {"id": "pglz_sym_g0", "name": "PHN-Default-Glass", "u_value_w_m2k": 1.0, **_evidence()}
    default["catalog_origin"] = _origin(APERTURE_DEFAULT_GLAZING_ID, "glazing_types")
    doc["tables"]["project_glazings"].append(default)  # after the bundle's own glazing
    _write(doc_path, doc)
    server = FakeServer()
    server.catalog["glazings"].append({"id": APERTURE_DEFAULT_GLAZING_ID, "name": "PHN-Default-Glass"})
    result = _run(server, bundle_dir, tmp_path)
    diff = json.loads((tmp_path / "out" / "load_diff.json").read_text())
    assert result.passed, diff["unexpected"]  # the pick reuses the temporary type's row, which comes first
    assert [g["name"] for g in server.body["tables"]["project_glazings"]] == ["PHN-Default-Glass", "Maker | Glass"]


def test_call_sequence_follows_the_spec_order(bundle_dir: Path, tmp_path: Path) -> None:
    server = FakeServer()
    _run(server, bundle_dir, tmp_path)
    tools = server.tools()
    first = {name: tools.index(name) for name in reversed(tools)}
    order = [
        "list_projects",
        "create_project",
        "create_asset_upload_intents",
        "complete_asset_uploads",
        "apply_envelope_command",
        "apply_aperture_command",
        "create_hbjson_file",
        "attach_weather_source",
        "create_status_items",
    ]
    assert [first[t] for t in order] == sorted(first[t] for t in order)
    replaced = [a["table_name"] for n, a in server.calls if n == "replace_table"]
    assert replaced[:2] == ["project_materials", "apertures"]
    assert replaced.index("fans") < replaced.index("rooms")  # link target first


def test_unreferenced_files_are_not_uploaded_and_bytes_go_to_the_signed_url(bundle_dir: Path, tmp_path: Path) -> None:
    server = FakeServer()
    _run(server, bundle_dir, tmp_path)
    sent = [i["original_filename"] for n, a in server.calls if n == "create_asset_upload_intents" for i in a["items"]]
    assert sorted(sent) == sorted(f"{s}.pdf" for s in FILES)
    assert sorted(d for _, d in server.puts) == sorted(FILES.values())


def test_preflight_lists_every_problem_and_writes_nothing(bundle_dir: Path, tmp_path: Path) -> None:
    (tmp_path / "snapshots" / BT / "files" / "asset_sym_aaa.bin").write_bytes(b"changed")
    server = FakeServer(taken=(NEW_BT,))
    server.catalog["frames"] = []
    with pytest.raises(PreflightFailed) as caught:
        _run(server, bundle_dir, tmp_path)
    problems = "\n".join(caught.value.problems)
    assert "already in use" in problems
    assert "no catalog row named 'Maker | Frame'" in problems
    assert "asset_sym_aaa" in problems
    assert not WRITE_TOOLS & set(server.tools())


def test_taken_number_is_refused_by_the_server_even_when_the_listing_misses_it(
    bundle_dir: Path, tmp_path: Path
) -> None:
    server = FakeServer(taken=(NEW_BT,))
    server.listing_hides_taken = True  # another owner's project: invisible to this token
    with pytest.raises(Exception, match="bt_number_taken"):
        _run(server, bundle_dir, tmp_path)
    assert "replace_table" not in server.tools()


def test_a_remote_run_saves_into_the_active_version_when_asked(bundle_dir: Path, tmp_path: Path) -> None:
    server = FakeServer()
    result = _run(server, bundle_dir, tmp_path, api="https://api.example.com", save=True)
    assert result.passed and result.saved_version_id == result.version_id
    assert "save_draft" in server.tools() and "save_draft_as" not in server.tools()
    with pytest.raises(LoadError, match="not both"):
        _run(FakeServer(), bundle_dir, tmp_path, save=True, save_as="V0 import")


def test_remote_run_without_save_ends_at_the_draft(bundle_dir: Path, tmp_path: Path) -> None:
    server = FakeServer()
    result = _run(server, bundle_dir, tmp_path, api="https://api.example.com")
    assert result.passed
    assert not {"save_draft", "save_draft_as"} & set(server.tools())


def test_local_run_saves_only_when_asked(bundle_dir: Path, tmp_path: Path) -> None:
    server = FakeServer()
    result = _run(server, bundle_dir, tmp_path, save_as="V0 import")
    assert result.saved_version_id == "ver_saved"
    assert [a["name"] for n, a in server.calls if n == "save_draft_as"] == ["V0 import"]


def test_failed_verification_is_not_saved(bundle_dir: Path, tmp_path: Path) -> None:
    server = FakeServer()
    server.r_value = 9.9
    with pytest.raises(LoadError, match="verification failed"):
        _run(server, bundle_dir, tmp_path, save=True)
    assert not {"save_draft", "save_draft_as"} & set(server.tools())
    checks = json.loads((tmp_path / "out" / "load_checks.json").read_text())
    assert checks["assemblies"]["mismatches"] == [{"name": "WALL - A", "report_new_r_si": 2.5, "target_r": 9.9}]


def test_status_dates_are_sent_as_explicit_nulls_and_a_stamped_date_is_cleared(
    bundle_dir: Path, tmp_path: Path
) -> None:
    server = FakeServer()
    server.stamp_done_dates = True
    result = _run(server, bundle_dir, tmp_path)
    sent = next(a for n, a in server.calls if n == "create_status_items")["items"]
    assert sent[0] == {
        "title": "Step 1",
        "state": "done",
        "completion_date": None,
        "description": None,
        "order_index": 0,
    }
    updates = [a["changes"] for n, a in server.calls if n == "update_status_item"]
    assert updates == [{"completion_date": None}]
    assert result.status_mismatches == 0


def test_finished_duplicate_is_reused_and_an_unfinished_one_stops_the_load(bundle_dir: Path, tmp_path: Path) -> None:
    sha = hashlib.sha256(FILES["asset_sym_aaa"]).hexdigest()
    result = _run(FakeServer(uploaded={sha: "uploaded"}), bundle_dir, tmp_path)
    assert result.files_reused == 1
    with pytest.raises(LoadError, match=r"asset_sym_aaa .*'pending'"):
        _run(FakeServer(uploaded={sha: "pending"}), bundle_dir, tmp_path)


def test_resolve_by_name_is_exact_and_prefers_the_bundle_id() -> None:
    hits = [{"id": "r1", "name": "Mat A"}, {"id": "r2", "name": "Mat A"}, {"id": "r3", "name": "Mat A plus"}]
    assert resolve_by_name("materials", "Mat A", "r2", hits, False) == ("r2", None)
    target, problem = resolve_by_name("materials", "Mat A", "zz", hits, False)
    assert target is None and problem and "2 catalog rows" in problem
    assert resolve_by_name("materials", "Mat", "zz", hits, False)[1] == "materials: no catalog row named 'Mat'"
    # A truncated search decides only when it shows the bundle's own id.
    assert resolve_by_name("materials", "Mat A", "r2", hits, True) == ("r2", None)
    assert resolve_by_name("materials", "Mat A plus", "zz", hits, True)[0] is None


def test_remap_replaces_symbolic_and_catalog_ids_and_refuses_an_unmapped_one() -> None:
    maps = IdMaps(catalog={"recA": "recB"}, frames={"pfrm_sym_x": "pfrm_1"}, assets={"asset_sym_a": "asset_1"})
    value = {
        "catalog_origin": {"catalog_record_id": "recA"},
        "name": "recA",
        "frames": {"top": "pfrm_sym_x"},
        "photo_asset_ids": ["asset_sym_a"],
    }
    assert remap(value, maps) == {
        "catalog_origin": {"catalog_record_id": "recB"},
        "name": "recA",
        "frames": {"top": "pfrm_1"},
        "photo_asset_ids": ["asset_1"],
    }
    with pytest.raises(BundleError, match="pglz_sym_y"):
        remap({"glazing_id": "pglz_sym_y"}, maps)


def test_diff_allows_only_the_pick_stamps_on_frames_and_glazings() -> None:
    expected: dict[str, Any] = {
        "tables": {
            "project_frames": [{"id": "f", "catalog_origin": {"synced_at": "a", "catalog_schema_version": None}}],
            "project_materials": [{"id": "m", "catalog_origin": {"synced_at": "a"}}],
            "rooms": {"rows": [{"id": "r1"}, {"id": "r2"}]},
        }
    }
    actual = copy.deepcopy(expected)
    actual["tables"]["project_frames"][0]["catalog_origin"] = {"synced_at": "b", "catalog_schema_version": 1}
    actual["tables"]["project_materials"][0]["catalog_origin"]["synced_at"] = "b"
    actual["tables"]["rooms"]["rows"].reverse()
    allowed, unexpected = split_allowed(deep_diff(expected, actual))
    assert len(allowed) == 2
    assert sorted(d.path for d in unexpected) == [
        "doc.tables.project_materials[m].catalog_origin.synced_at",
        "doc.tables.rooms.rows<order>",
    ]


def test_row_tables_put_link_targets_first_and_refuse_a_cycle(bundle_dir: Path) -> None:
    doc = load_bundle(bundle_dir).document
    names = [t.name for t in row_tables(doc)]
    assert names.index("fans") < names.index("rooms")
    assert (
        names.index("heat_pumps_outdoor_equip")
        < names.index("heat_pumps_outdoor_units")
        < names.index("heat_pumps_indoor_units")
    )
    doc["tables"]["equipment"]["fans"]["field_defs"].append(
        {"field_key": "cf_room", "field_type": "linked_record", "config": {"target_table_path": ["rooms"]}}
    )
    with pytest.raises(BundleError, match="link cycle"):
        row_tables(doc)


def test_table_options_send_every_owned_list_and_only_owned_lists() -> None:
    doc_options = {
        "heat_pumps.manufacturer": ["old"],
        "heat_pumps.refrigerant": ["r"],
        "heat_pumps_indoor_units.status": ["s"],
    }
    bundle_options = {"heat_pumps.manufacturer": ["new"], "rooms.cf_x": ["c"]}
    units = table_options(TARGET_TABLES["heat_pumps_indoor_units"], doc_options, bundle_options)
    assert units == {"heat_pumps_indoor_units.status": ["s"]}
    outdoor = table_options(TARGET_TABLES["heat_pumps_outdoor_equip"], doc_options, bundle_options)
    assert outdoor["heat_pumps.manufacturer"] == ["new"] and "heat_pumps.refrigerant" in outdoor
    assert "rooms.cf_x" in table_options(TARGET_TABLES["rooms"], doc_options, bundle_options)


def test_assembly_batches_keep_assemblies_whole_under_the_cap(bundle_dir: Path) -> None:
    assembly = load_bundle(bundle_dir).document["tables"]["assemblies"][0]
    per = len(assembly_batches([assembly])[0])
    many = [{**copy.deepcopy(assembly), "id": f"asm_{i}"} for i in range(MAX_COMMANDS // per + 1)]
    batches = assembly_batches(many)
    assert len(batches) == 2 and all(len(b) % per == 0 and len(b) <= MAX_COMMANDS for b in batches)


def test_asset_plan_and_file_check(bundle_dir: Path) -> None:
    bundle = load_bundle(bundle_dir)
    plan = asset_plan(bundle)
    assert sorted(a.symbolic_id for a in plan) == sorted(FILES)
    assert verify_files(plan, bundle.snapshot_root) == []
    plan[0].path.unlink()
    assert len(verify_files(plan, bundle.snapshot_root)) == 1
    outside = replace(plan[1], path=bundle.snapshot_root / ".." / ".." / "bundles" / BT / "project.json")
    assert "leaves the snapshot root" in verify_files([outside], bundle.snapshot_root)[0]


def test_credentials_never_render_the_token() -> None:
    creds = Credentials(phn_api=LOCAL, token="secret-token-value")
    assert "secret-token-value" not in repr(creds) and "secret-token-value" not in str(creds)


def _edit_bundle(bundle_dir: Path, edit: Any) -> None:
    path = bundle_dir / "document.json"
    doc = json.loads(path.read_text())
    edit(doc)
    path.write_text(json.dumps(doc))


def test_air_barrier_and_segment_photo_evidence_round_trip(bundle_dir: Path, tmp_path: Path) -> None:
    photo = b"\x89PNG-photo"
    (tmp_path / "snapshots" / BT / "files" / "asset_sym_photo.bin").write_bytes(photo)
    manifest = json.loads((bundle_dir / "assets.json").read_text())
    manifest["assets"].append(_manifest_entry("asset_sym_photo", photo, "site_photo"))
    (bundle_dir / "assets.json").write_text(json.dumps(manifest))

    def edit(doc: dict[str, Any]) -> None:
        asm = doc["tables"]["assemblies"][0]
        asm["air_barrier"] = {"layer_id": "lyr_1", "face": "exterior"}
        asm["layers"][0]["segments"][0].update(photo_asset_ids=["asset_sym_photo"], photo_status="complete")

    _edit_bundle(bundle_dir, edit)
    server = FakeServer()
    result = _run(server, bundle_dir, tmp_path)
    assert result.passed, json.loads((tmp_path / "out" / "load_diff.json").read_text())["unexpected"]
    segments = next(a for n, a in server.calls if n == "replace_table" and a["table_name"] == "assembly_segments")
    assert segments["rows"][0]["photo_asset_ids"][0].startswith("asset_t")


def test_two_rows_resolving_to_one_catalog_row_stop_in_preflight(bundle_dir: Path, tmp_path: Path) -> None:
    def edit(doc: dict[str, Any]) -> None:
        frames = doc["tables"]["project_frames"]
        frames.append({**copy.deepcopy(frames[0]), "id": "pfrm_sym_f2"})

    _edit_bundle(bundle_dir, edit)
    server = FakeServer()
    with pytest.raises(PreflightFailed) as caught:
        _run(server, bundle_dir, tmp_path)
    assert any("pfrm_sym_f2" in p and "merge" in p for p in caught.value.problems)
    assert not WRITE_TOOLS & set(server.tools())


def test_link_cycle_and_missing_manifest_entry_stop_in_preflight(bundle_dir: Path, tmp_path: Path) -> None:
    def edit(doc: dict[str, Any]) -> None:
        doc["tables"]["equipment"]["fans"]["field_defs"].append(
            {"field_key": "cf_room", "field_type": "linked_record", "config": {"target_table_path": ["rooms"]}}
        )
        doc["tables"]["equipment"]["fans"]["rows"][0]["datasheet_asset_ids"].append("asset_sym_nowhere")

    _edit_bundle(bundle_dir, edit)
    server = FakeServer()
    with pytest.raises(PreflightFailed) as caught:
        _run(server, bundle_dir, tmp_path)
    problems = "\n".join(caught.value.problems)
    assert "link cycle" in problems and "asset_sym_nowhere" in problems
    assert not WRITE_TOOLS & set(server.tools())


def test_unreadable_model_file_fails_verification(bundle_dir: Path, tmp_path: Path) -> None:
    server = FakeServer()
    server.model_readable = False
    result = _run(server, bundle_dir, tmp_path)
    assert not result.passed
    assert result.file_problems and "cannot be read" in result.file_problems[0]


def test_file_changed_after_preflight_is_not_uploaded(bundle_dir: Path, tmp_path: Path) -> None:
    server = FakeServer()
    original = server.t_create_asset_upload_intents

    def swap_then_intend(args: dict[str, Any]) -> Any:
        (tmp_path / "snapshots" / BT / "files" / "asset_sym_aaa.bin").write_bytes(b"%PDF-z")  # same size
        return original(args)

    server.t_create_asset_upload_intents = swap_then_intend  # ty: ignore[invalid-assignment]
    with pytest.raises(LoadError, match="asset_sym_aaa changed on disk"):
        _run(server, bundle_dir, tmp_path)
    assert b"%PDF-z" not in [d for _, d in server.puts]


def test_status_items_go_in_batches_of_fifty(bundle_dir: Path, tmp_path: Path) -> None:
    items = [
        {"title": f"S{i}", "state": "todo", "completion_date": None, "description": None, "order_index": i}
        for i in range(51)
    ]
    (bundle_dir / "status_items.json").write_text(json.dumps(items))
    server = FakeServer()
    result = _run(server, bundle_dir, tmp_path)
    assert [len(a["items"]) for n, a in server.calls if n == "create_status_items"] == [50, 1]
    assert result.status_mismatches == 0


def test_computed_checks_match_nulls_and_reject_non_finite_values() -> None:
    report = {
        "assembly_checks": [{"name": "A", "new_r_si": None}],
        "aperture_checks": [{"name": "W", "new_u": float("nan")}],
    }
    assert check_assemblies(report, [("A", None)]) == []
    assert len(check_assemblies(report, [("A", 1.0)])) == 1
    assert len(check_assemblies(report, [])) == 1
    assert len(check_assemblies(report, [("A", ABSENT)])) == 1  # an omitted value is not a null
    assert len(check_assemblies(report, [("A", None), ("A", None)])) == 1  # each name exactly once
    assert len(check_apertures(report, [("W", 0.8)])) == 1


def test_credentials_refuse_a_malformed_token_or_a_plain_http_remote_api(tmp_path: Path) -> None:
    path = tmp_path / "creds.json"
    path.write_text(json.dumps({"phn_api": LOCAL, "token": "tok-with-newline\n"}))
    with pytest.raises(LoadError) as caught:
        read_credentials(path)
    assert "tok-with-newline" not in str(caught.value)
    path.write_text(json.dumps({"phn_api": "http://api.example.com", "token": "tok"}))
    with pytest.raises(LoadError, match="https"):
        read_credentials(path)


def test_bundle_without_manufacturer_filters_or_windows_loads(bundle_dir: Path, tmp_path: Path) -> None:
    def edit(doc: dict[str, Any]) -> None:
        doc["tables"].update(manufacturer_filters=None, apertures=[], project_frames=[], project_glazings=[])

    _edit_bundle(bundle_dir, edit)
    report = json.loads((bundle_dir / "report.json").read_text())
    (bundle_dir / "report.json").write_text(json.dumps({**report, "aperture_checks": []}))
    server = FakeServer()
    assert _run(server, bundle_dir, tmp_path).passed
    assert all(
        a["command"]["kind"] != "setManufacturerFilters" for n, a in server.calls if n == "apply_aperture_command"
    )


def test_remap_covers_the_transform_id_alphabet() -> None:
    maps = IdMaps(frames={"pfrm_sym_frame-01_a": "pfrm_1"})
    assert remap({"frames": {"top": "pfrm_sym_frame-01_a"}}, maps) == {"frames": {"top": "pfrm_1"}}


def test_two_weather_files_stop_in_preflight(bundle_dir: Path, tmp_path: Path) -> None:
    files = json.loads((bundle_dir / "hbjson_files.json").read_text())
    files[1]["epw"].append({"symbolic_asset_id": "asset_sym_aaa"})
    (bundle_dir / "hbjson_files.json").write_text(json.dumps(files))
    with pytest.raises(PreflightFailed) as caught:
        _run(FakeServer(), bundle_dir, tmp_path)
    assert any("2 weather files" in p for p in caught.value.problems)


def test_status_items_sharing_an_order_index_keep_their_own_dates(bundle_dir: Path, tmp_path: Path) -> None:
    items = [
        {"title": "Dated", "state": "done", "completion_date": "2020-01-01", "description": None, "order_index": 1},
        {"title": "Undated", "state": "done", "completion_date": None, "description": None, "order_index": 1},
    ]
    (bundle_dir / "status_items.json").write_text(json.dumps(items))
    server = FakeServer()
    server.stamp_done_dates = True
    result = _run(server, bundle_dir, tmp_path)
    assert result.status_mismatches == 0
    assert {s["title"]: s["completion_date"] for s in server.status} == {"Dated": "2020-01-01", "Undated": None}


def test_membrane_layer_gets_its_thickness_back_after_the_pick() -> None:
    assembly = {
        "id": "asm_m",
        "name": "M",
        "type": "wall",
        "orientation": "first_layer_outside",
        "exterior_condition": "outdoor_air",
        "air_barrier": None,
        "layers": [{"id": "lyr_m", "order": 0, "thickness_mm": 30.0, "segments": [_seg("seg_m", 0, "pmat_wrb")]}],
    }
    membranes = membrane_materials([{"id": "pmat_wrb", "category": " Membrane "}, {"id": "pmat_x", "category": "x"}])
    cmds = assembly_commands(assembly, membranes)
    assert cmds[-1] == {
        "kind": "update_layer_thickness",
        "assembly_id": "asm_m",
        "layer_id": "lyr_m",
        "thickness_mm": 30.0,
    }
    assert [c["kind"] for c in cmds].index("pick_project_material") < len(cmds) - 1


def test_project_number_is_trimmed_and_a_retry_clears_old_evidence(bundle_dir: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "load_result.json").write_text('{"passed": true}')
    server = FakeServer(taken=(NEW_BT,))
    options = LoadOptions(api=LOCAL, bt_number=f"  {NEW_BT} ", out_dir=out)

    async def put(url: str, data: bytes, content_type: str) -> int:
        return 200

    with pytest.raises(PreflightFailed, match="problem"):
        asyncio.run(load(Phn(server), load_bundle(bundle_dir), options, put, Log(None)))
    assert not (out / "load_result.json").exists()


def test_api_origin_must_be_bare(tmp_path: Path) -> None:
    path = tmp_path / "creds.json"
    for api in ("https://user:pw@api.example.com", "https://api.example.com/?key=secret", "https://api.example.com/x"):
        path.write_text(json.dumps({"phn_api": api, "token": "tok"}))
        with pytest.raises(LoadError) as caught:
            read_credentials(path)
        assert "pw" not in str(caught.value) and "secret" not in str(caught.value)


def test_text_that_looks_like_a_symbolic_id_is_left_alone() -> None:
    maps = IdMaps(assets={"asset_sym_a": "asset_1"})
    value = {"notes": "asset_sym_a", "datasheet_asset_ids": ["asset_sym_a"], "frames": {"top": "asset_sym_a"}}
    assert remap(value, maps) == {
        "notes": "asset_sym_a",
        "datasheet_asset_ids": ["asset_1"],
        "frames": {"top": "asset_1"},
    }
    assert symbolic_references({"notes": "pglz_sym_zz"}) == []


def test_split_membrane_layer_stops_in_preflight(bundle_dir: Path, tmp_path: Path) -> None:
    _edit_bundle(bundle_dir, lambda doc: doc["tables"]["project_materials"][0].update(category="membrane"))
    with pytest.raises(PreflightFailed) as caught:
        _run(FakeServer(), bundle_dir, tmp_path)
    assert any("lyr_2" in p and "membrane" in p for p in caught.value.problems)


def test_saved_version_is_diffed_again(bundle_dir: Path, tmp_path: Path) -> None:
    server = FakeServer()
    original = server.t_save_draft_as

    def save_something_else(args: dict[str, Any]) -> Any:
        out = original(args)
        server.saved_body["tables"]["assemblies"] = []
        return out

    server.t_save_draft_as = save_something_else  # ty: ignore[invalid-assignment]
    with pytest.raises(LoadError, match="already saved but differs"):
        _run(server, bundle_dir, tmp_path, save_as="V0 import")


def test_missing_u_result_wrong_model_asset_and_client_fail_verification(bundle_dir: Path, tmp_path: Path) -> None:
    server = FakeServer()
    server.t_calculate_aperture_u_values = lambda _: {"results": []}  # ty: ignore[invalid-assignment]
    original = server.t_list_hbjson_files
    server.t_list_hbjson_files = lambda a: {"items": [{**original(a)["items"][0], "asset_id": "asset_other"}]}  # ty: ignore[invalid-assignment]
    original_project = server.t_get_project
    server.t_get_project = lambda a: {**original_project(a), "project": {**server.project_meta, "client": "Someone"}}  # ty: ignore[invalid-assignment]
    result = _run(server, bundle_dir, tmp_path)
    checks = json.loads((tmp_path / "out" / "load_checks.json").read_text())
    assert not result.passed
    assert {"aperture_type_id": "apt_1", "results": 0} in checks["apertures"]["mismatches"]
    assert any("asset_other" in p for p in result.file_problems)
    assert checks["project"]["mismatches"] == [{"field": "client", "expected": None, "actual": "Someone"}]


def test_tool_errors_are_redacted() -> None:
    err = ToolError("x", 'failed: Bearer tok123 at "https://store/b/k?X-Amz-Signature=sig"')
    assert "tok123" not in str(err) and "sig" not in str(err)


def test_startup_failure_clears_an_earlier_pass(bundle_dir: Path, tmp_path: Path) -> None:
    out = tmp_path / "evidence"
    out.mkdir()
    (out / "load_result.json").write_text('{"passed": true}')
    code = v0_load.main(
        ["--bundle", str(bundle_dir), "--credentials", str(tmp_path / "none.json"), "--out-dir", str(out)]
    )
    assert code == 2 and not (out / "load_result.json").exists()


def test_membrane_thickness_survives_the_real_command_handlers() -> None:
    body = empty_project_document(CreateProjectRequest(name="Membrane", bt_number="MEMB"))
    wrb = ProjectMaterial(id="pmat_wrb", name="WRB", category="membrane", conductivity_w_mk=0.2)
    body = body.model_copy(
        update={"tables": body.tables.model_copy(update={"project_materials": [*body.tables.project_materials, wrb]})}
    )
    assembly = {
        "id": "asm_m",
        "name": "M",
        "type": "wall",
        "orientation": "first_layer_outside",
        "exterior_condition": "outdoor_air",
        "air_barrier": None,
        "layers": [
            {"id": "lyr_m", "order": 0, "thickness_mm": 30.0, "segments": [_seg("seg_m", 0, "pmat_wrb")]},
        ],
    }
    adapter: TypeAdapter[EnvelopeCommand] = TypeAdapter(EnvelopeCommand)
    for command in assembly_commands(assembly, membrane_materials([wrb.model_dump()])):
        body = apply_command(cast(Any, None), body, adapter.validate_python(command))
    layer = next(a for a in body.tables.assemblies if a.id == "asm_m").layers[0]
    assert layer.thickness_mm == 30.0


def test_stored_values_compare_exactly_and_booleans_by_type() -> None:
    expected = {"tables": {"rooms": {"rows": [{"id": "r1", "n": 1_000_000_000, "flag": True}]}}}
    actual = copy.deepcopy(expected)
    actual["tables"]["rooms"]["rows"][0].update(n=1_000_000_001, flag=1)
    assert sorted(d.path for d in deep_diff(expected, actual)) == [
        "doc.tables.rooms.rows[r1].flag",
        "doc.tables.rooms.rows[r1].n",
    ]


def test_u_value_check_holds_the_fourth_decimal() -> None:
    report = {"aperture_checks": [{"name": "W", "new_u": 0.8}]}
    assert check_apertures(report, [("W", 0.8)]) == []
    assert len(check_apertures(report, [("W", 0.8004)])) == 1


def test_one_symbolic_id_on_two_files_stops_before_create(bundle_dir: Path, tmp_path: Path) -> None:
    other = b"%PDF-other"
    (tmp_path / "snapshots" / BT / "files" / "asset_sym_aaa_2.bin").write_bytes(other)
    manifest = json.loads((bundle_dir / "assets.json").read_text())
    duplicate = _manifest_entry("asset_sym_aaa", other)
    duplicate["snapshot_path"] = "files/asset_sym_aaa_2.bin"
    manifest["assets"].append(duplicate)
    (bundle_dir / "assets.json").write_text(json.dumps(manifest))
    server = FakeServer()
    with pytest.raises(PreflightFailed) as caught:
        _run(server, bundle_dir, tmp_path)
    assert "asset_sym_aaa" in str(caught.value.problems)
    assert all(name != "create_project" for name, _ in server.calls)


@pytest.mark.parametrize("name", ["", "   "])
def test_blank_save_name_is_refused_before_any_call(bundle_dir: Path, tmp_path: Path, name: str) -> None:
    server = FakeServer()
    with pytest.raises(LoadError, match="needs a version name"):
        _run(server, bundle_dir, tmp_path, save_as=name)
    assert server.calls == []
