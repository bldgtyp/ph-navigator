"""Merge a V0 bundle into a project that already exists in PH-Navigator (``v0_load --merge-into``).

Decision D-4, per project: when the production copy is newer for some data and
legacy alone holds the rest, the legacy rows go into the production project's
empty tables and nothing it already holds is touched.

Two runs, because there is no resume and no undo but ``discard_draft``:

1. ``--merge-into <id>``: preflight (reads only), upload the files the written
   rows reference, write project materials, assemblies and the allow-listed row
   tables into the token owner's draft, verify, stop at the draft. The project
   document read before any write is kept as ``merge_before.json``.
2. ``--merge-into <id> --finish --save-as <name>``: verify the draft again
   against the bundle and ``merge_before.json``, Save As, read the saved version
   back, then the project-level steps no draft can undo: status items (only when
   the project has none), the weather source and the Phius Dropbox link (only
   where the project has none). If the owner saved the draft in the browser, the
   saved version is verified instead and the Save As is skipped.

Verify has two parts. Part A diffs every written table against the bundle.
Part B diffs everything else against the pre-merge document, with no allowed
differences: windows, frames, glazings, install types, filters, project data.
Windows, model files and project identity are never written.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from scripts._v0_load_bundle import (
    Bundle,
    IdMaps,
    leftover_symbolic,
    missing_references,
    remap,
    row_tables,
    symbolic_references,
    table_envelope,
    table_options,
    verify_files,
    weather_files,
)
from scripts._v0_load_client import LoadError, Phn, body_of
from scripts._v0_load_diff import Difference, check_assemblies, deep_diff, short
from scripts._v0_load_envelope import (
    load_assemblies,
    load_materials,
    membrane_materials,
    oversized_assemblies,
    split_membrane_layers,
)
from scripts._v0_load_files import PutBytes, upload_files
from scripts._v0_load_preflight import CATALOG_LIMIT, resolve_by_name
from scripts._v0_load_run import (
    ID_MAPS_FILE,
    LoadResult,
    Log,
    PreflightFailed,
    _write,
    load_status_items,
    save_id_maps,
)
from scripts._v0_transform_targets import TargetTable

# Row tables a merge may fill. Never the window family (apertures, frames, glazings, install types).
MERGE_TABLES = frozenset(
    {
        "rooms",
        "space_types",
        "thermal_bridges",
        "ventilators",
        "fans",
        "pumps",
        "hot_water_tanks",
        "hot_water_heaters",
        "appliances",
        "electric_heaters",
        "heat_pumps_indoor_equip",
        "heat_pumps_outdoor_equip",
        "heat_pumps_outdoor_units",
        "heat_pumps_indoor_units",
    }
)
ENVELOPE_TABLES = ("project_materials", "assemblies")
# Tools a merge never calls: project identity, windows and model files belong to the production copy.
FORBIDDEN = frozenset({"create_project", "update_project", "apply_aperture_command", "create_hbjson_file"})
BEFORE_FILE = "merge_before.json"


def _node(doc: dict[str, Any], path: tuple[str, ...]) -> Any:
    node: Any = doc["tables"]
    for part in path:
        node = node[part]
    return node


def merge_tables(bundle: Bundle) -> list[TargetTable]:
    """The allow-listed row tables the bundle has rows for, in the loader's link order."""
    return [t for t in row_tables(bundle.document) if t.name in MERGE_TABLES and _node(bundle.document, t.path)["rows"]]


def _written_paths(bundle: Bundle) -> list[tuple[str, ...]]:
    paths = [(name,) for name in ENVELOPE_TABLES if bundle.document["tables"].get(name)]
    return paths + [t.path for t in merge_tables(bundle)]


def _strip(doc: dict[str, Any], paths: list[tuple[str, ...]], owned_options: set[str]) -> dict[str, Any]:
    """The document without the written tables and their option lists: what part B compares."""
    out = copy.deepcopy(doc)
    for path in paths:
        parent: Any = out["tables"]
        for part in path[:-1]:
            parent = parent[part]
        parent.pop(path[-1], None)
    for key in owned_options:
        out["single_select_options"].pop(key, None)
    return out


def merge_asset_plan(bundle: Bundle) -> list[Any]:
    """Only the files the written rows reference: no model file, and the weather file waits for the save."""
    if missing := missing_references(bundle):
        raise LoadError(f"document references assets absent from the manifest: {missing}")
    parts = [_node(bundle.document, p) for p in _written_paths(bundle)]
    wanted = {s for s in symbolic_references(parts) if s.startswith("asset_sym_")}
    return [a for a in bundle.assets if a.symbolic_id in wanted]


async def merge_preflight(phn: Phn, bundle: Bundle, project_id: str, bt_number: str) -> tuple[dict[str, Any], IdMaps]:
    """Reads only. Returns the pre-merge document and the catalog map; raises with every problem found."""
    problems: list[str] = []
    project = await phn.call("get_project", {"project_id": project_id})
    if (number := str(project["project"].get("bt_number"))) != bt_number:
        raise LoadError(f"project {project_id} holds number {number!r}, not {bt_number!r}; not merging")
    phn.project_id, phn.version_id = project_id, project["active_version"]["id"]
    doc = await phn.document()
    if doc.get("source") != "version":
        problems.append("the token owner already has a draft on this project: a merge needs a clean start")
    before = body_of(doc)
    for path in _written_paths(bundle):
        node = _node(before, path)
        rows = node["rows"] if isinstance(node, dict) else node
        if rows:
            problems.append(f"{'.'.join(path)} already holds {len(rows)} row(s): a merge fills empty tables only")
        if isinstance(node, dict):
            custom = [f["field_key"] for f in node.get("field_defs", []) if f.get("origin", "built_in") != "built_in"]
            if custom:
                problems.append(f"{'.'.join(path)} already has custom fields {custom}")
    maps = IdMaps()
    seen: set[str] = set()
    for row in bundle.document["tables"].get("project_materials", []):
        origin = row.get("catalog_origin")
        if not origin or origin["catalog_record_id"] in seen:
            continue
        seen.add(origin["catalog_record_id"])
        res = await phn.call("search_catalog_materials", {"query": row["name"], "limit": CATALOG_LIMIT})
        target, problem = resolve_by_name(
            "materials", row["name"], origin["catalog_record_id"], res.get("items", []), bool(res.get("truncated"))
        )
        if target:
            maps.catalog[origin["catalog_record_id"]] = target
        if problem:
            problems.append(problem)
    problems.extend(verify_files(merge_asset_plan(bundle), bundle.snapshot_root))
    membranes = membrane_materials(bundle.document["tables"].get("project_materials", []))
    problems.extend(oversized_assemblies(bundle.document["tables"].get("assemblies", []), membranes))
    problems.extend(split_membrane_layers(bundle.document["tables"].get("assemblies", []), membranes))
    if len(weather_files(bundle)) > 1:
        problems.append("more than one weather file on the loaded model entry; the project holds one")
    if problems:
        raise PreflightFailed(problems)
    return before, maps


async def merge(
    phn: Phn, bundle: Bundle, project_id: str, bt_number: str, out_dir: Path, put: PutBytes, log: Log
) -> LoadResult:
    """Run 1: write the legacy rows into the draft, verify, stop unsaved."""
    log(f"merge into project {project_id}: preflight (no writes)")
    before, maps = await merge_preflight(phn, bundle, project_id, bt_number)
    _write(out_dir / BEFORE_FILE, {"project_id": project_id, "version_id": phn.version_id, "document": before})
    result = LoadResult(project_id=project_id, version_id=phn.version_id)
    save_id_maps(out_dir, phn, maps, "catalog")

    plan = merge_asset_plan(bundle)
    log(f"upload {len(plan)} files")
    maps.assets, result.files_reused = await upload_files(phn, plan, put)
    result.files_uploaded = len(plan) - result.files_reused
    save_id_maps(out_dir, phn, maps, "assets")

    log("project materials and assemblies")
    if bundle.document["tables"].get("project_materials"):
        await load_materials(phn, bundle, maps)
    if bundle.document["tables"].get("assemblies"):
        batches = await load_assemblies(phn, bundle, maps)
        log(f"  {len(bundle.document['tables']['assemblies'])} assemblies in {batches} batch(es)")

    doc_options = body_of(await phn.document())["single_select_options"]
    payloads: list[tuple[str, dict[str, Any]]] = []
    for table in merge_tables(bundle):
        env = table_envelope(bundle.document, table)
        payload = {
            "rows": remap(env["rows"], maps),
            "field_defs": env["field_defs"],
            "single_select_options": table_options(table, doc_options, bundle.document["single_select_options"]),
        }
        await phn.replace_table(table.name, payload)
        payloads.append((table.name, payload))
        log(f"  {table.name}: {len(env['rows'])} rows")
    for name, payload in payloads:  # as a load does: a replace fills defaults only on the rows it adds
        await phn.replace_table(name, payload)
    save_id_maps(out_dir, phn, maps, "tables")

    await verify_merge(phn, bundle, maps, before, body_of(await phn.document()), result, out_dir, log)
    log("stopped at the draft (not saved): review it, then run again with --finish --save-as")
    return result


async def finish_merge(
    phn: Phn, bundle: Bundle, project_id: str, bt_number: str, out_dir: Path, save_as: str, put: PutBytes, log: Log
) -> LoadResult:
    """Run 2: verify the reviewed draft, Save As, verify the saved version, then the project-level steps."""
    if not save_as.strip():
        raise LoadError("--finish needs --save-as <version name>")
    saved = json.loads((out_dir / BEFORE_FILE).read_text())
    if saved["project_id"] != project_id:
        raise LoadError(f"{BEFORE_FILE} belongs to project {saved['project_id']}, not {project_id}")
    before = saved["document"]
    stored = json.loads((out_dir / ID_MAPS_FILE).read_text())
    if stored.get("project_id") != project_id or "tables" not in stored.get("steps", []):
        raise LoadError(f"{ID_MAPS_FILE} does not record a finished merge write for project {project_id}")
    maps = IdMaps(
        catalog=stored["catalog"], frames=stored["frames"], glazings=stored["glazings"], assets=stored["assets"]
    )
    project = await phn.call("get_project", {"project_id": project_id})
    phn.project_id, phn.version_id = project_id, project["active_version"]["id"]
    result = LoadResult(project_id=project_id, version_id=phn.version_id)
    current = await phn.document()

    if current.get("source") == "draft":
        log("verify the reviewed draft")
        await verify_merge(phn, bundle, maps, before, body_of(current), result, out_dir, log)
        if not result.passed:
            raise LoadError("the draft no longer verifies; it is left unsaved for inspection")
        done = await phn.call("save_draft_as", {**phn.ids, "name": save_as})
        if not (new_id := (done.get("version") or {}).get("id")):
            raise LoadError("save_draft_as returned no version id")
        phn.version_id = result.saved_version_id = new_id
        log(f"saved version {save_as!r}: {phn.version_id}")
    else:
        log(f"no draft left: the merge was already saved into {phn.version_id}; verifying that version")
        result.saved_version_id = phn.version_id
    version = await phn.call("get_document", {"project_id": project_id, "version_id": result.saved_version_id})
    if version.get("source") != "version":
        raise LoadError(f"version {result.saved_version_id} read back as {version.get('source')!r}")
    await verify_merge(phn, bundle, maps, before, body_of(version), result, out_dir, log, source="version")
    if not result.passed:
        raise LoadError(f"saved version {result.saved_version_id} differs; inspect it before anything else")

    listed = (await phn.call("list_status_items", {"project_id": project_id}))["items"]
    if listed:
        log(f"status items: the project holds {len(listed)}; none created")
    else:
        result.status_mismatches = await load_status_items(phn, bundle, log)
    result.file_problems = await _weather(phn, bundle, put, log)
    result.project_mismatches = await _dropbox(phn, bundle, log)
    result.passed = not (result.status_mismatches or result.file_problems or result.project_mismatches)
    _write(out_dir / "load_calls.json", [c.__dict__ for c in phn.calls])
    _write(out_dir / "load_result.json", result.__dict__)
    return result


async def _weather(phn: Phn, bundle: Bundle, put: PutBytes, log: Log) -> list[str]:
    files = weather_files(bundle)
    if not files:
        return []
    sources = (await phn.call("list_project_climate_sources", {"project_id": phn.project_id})).get("items", [])
    if any(s.get("kind") == "weather" for s in sources):
        log("weather: the project has a weather source; left as it is")
        return []
    plan = [a for a in bundle.assets if a.symbolic_id in files]
    assets, _ = await upload_files(phn, plan, put)
    asset_id = assets[files[0]]
    await phn.call("attach_weather_source", {"project_id": phn.project_id, "epw_asset_id": asset_id})
    sources = (await phn.call("list_project_climate_sources", {"project_id": phn.project_id})).get("items", [])
    refs = [s.get("ref") for s in sources if s.get("kind") == "weather"]
    log("weather source attached")
    return [] if refs == [asset_id] else [f"weather source points at {refs}, expected [{asset_id}]"]


async def _dropbox(phn: Phn, bundle: Bundle, log: Log) -> int:
    link = bundle.project.get("phius_dropbox_url")
    project = (await phn.call("get_project", {"project_id": phn.project_id}))["project"]
    if not link or project.get("phius_dropbox_url"):
        return 0
    await phn.call("update_project", {"project_id": phn.project_id, "phius_dropbox_url": link})
    after = (await phn.call("get_project", {"project_id": phn.project_id}))["project"]
    log("Phius Dropbox link set")
    return int(after.get("phius_dropbox_url") != link)


async def verify_merge(
    phn: Phn,
    bundle: Bundle,
    maps: IdMaps,
    before: dict[str, Any],
    actual: dict[str, Any],
    result: LoadResult,
    out_dir: Path,
    log: Log,
    source: str = "draft",
) -> None:
    """Part A: written tables equal the bundle. Part B: everything else equals the pre-merge document."""
    paths = _written_paths(bundle)
    expected = {"tables": {}}  # only the written tables: the bundle's windows are never mapped in a merge
    for path in paths:
        parent: Any = expected["tables"]
        for part in path[:-1]:
            parent = parent.setdefault(part, {})
        parent[path[-1]] = remap(copy.deepcopy(_node(bundle.document, path)), maps)
    sent: dict[str, Any] = {}
    for t in merge_tables(bundle):
        sent.update(table_options(t, before["single_select_options"], bundle.document["single_select_options"]))
    owned = set(sent)
    part_a: list[Difference] = []
    for path in paths:
        part_a += deep_diff(_node(expected, path), _node(actual, path), "doc.tables." + ".".join(path))
    for key in sorted(owned):
        part_a += deep_diff(sent[key], actual["single_select_options"].get(key), f"doc.single_select_options.{key}")
    part_b = deep_diff(_strip(before, paths, owned), _strip(actual, paths, owned))
    leftover = leftover_symbolic(actual)
    r_by_name = []
    for assembly in expected["tables"].get("assemblies", []):  # assembly ids are the bundle's
        thermal = await phn.call(
            "get_envelope_assembly_thermal", {**phn.ids, "assembly_id": assembly["id"], "source": source}
        )
        r_by_name.append((assembly["name"], thermal.get("r_construction_m2k_w")))
    r_mismatches = check_assemblies(bundle.report, r_by_name)
    forbidden = sorted({c.tool for c in phn.calls} & FORBIDDEN)
    result.unexpected = len(part_a) + len(part_b)
    result.computed_mismatches = len(r_mismatches)
    result.passed = not (part_a or part_b or leftover or r_mismatches or forbidden)
    _write(
        out_dir / "load_diff.json",
        {
            "part_a_written_vs_bundle": [d.as_json() for d in part_a],
            "part_b_untouched_vs_before": [d.as_json() for d in part_b],
            "leftover_symbolic_ids": leftover,
            "written": [".".join(p) for p in paths],
            "forbidden_calls": forbidden,
        },
    )
    _write(out_dir / "load_checks.json", {"assemblies": {"n": len(r_by_name), "mismatches": r_mismatches}})
    _write(out_dir / "load_calls.json", [c.__dict__ for c in phn.calls])
    log(
        f"verify: part A {len(part_a)} difference(s), part B {len(part_b)}; leftover ids {len(leftover)}; "
        f"R mismatches {len(r_mismatches)}; forbidden calls {forbidden or 'none'}"
    )
    for d in (part_a + part_b)[:20]:
        log(f"  {d.path}: expected {short(d.expected)} got {short(d.actual)}")


__all__ = ["FORBIDDEN", "MERGE_TABLES", "finish_merge", "merge", "merge_asset_plan", "merge_tables"]
