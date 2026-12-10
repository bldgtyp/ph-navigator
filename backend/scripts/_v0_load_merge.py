"""Merge a V0 bundle into a project that already exists in PH-Navigator (``v0_load --merge-into``).

Decision D-4, per project: when the production copy is newer for some data and
legacy alone holds the rest, the legacy rows go into the production project's
empty tables and nothing it already holds is touched.

Two runs, because there is no resume and no undo but ``discard_draft``:

1. ``--merge-into <id>``: preflight (reads only), upload the files the written
   rows reference, write project materials, assemblies and the allow-listed row
   tables into the token owner's draft, verify, stop at the draft. The project
   document read before any write is kept as ``merge_before.json``.
2. ``--merge-into <id> --finish --save-as <name>``: check the active version is
   still the one run 1 read, verify the draft again, Save As, read the saved
   version back, then the project-level steps no draft can undo: status items
   (only when the project has none) and the weather file (only when the project
   has neither a weather source nor a location EPW). If no draft is left (the
   owner saved it in the browser, or an earlier ``--finish`` stopped after its
   Save As), the active version is verified instead and Save As is skipped, so a
   stopped run 2 can be run again. No agent tool sets a Phius Dropbox link on an existing project, so a
   merge never does.

``MergePhn`` refuses, before sending, any tool outside the stage's allow-list and
any ``replace_table`` on a table a merge does not write. Verify has two parts:
part A diffs every written table and its option lists against the bundle; part B
diffs everything else against the pre-merge document with no allowed
differences, and checks that every option that existed before keeps its label.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts._v0_load_bundle import (
    AssetEntry,
    Bundle,
    BundleError,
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
from scripts._v0_load_resume import resume_status_items
from scripts._v0_load_run import ID_MAPS_FILE, LoadResult, Log, PreflightFailed, _write, save_id_maps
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
REPLACEABLE = MERGE_TABLES | {"project_materials", "assembly_segments"}
READS = frozenset(
    {
        "get_project",
        "get_document",
        "get_table",
        "list_projects",
        "search_catalog_materials",
        "get_envelope_assembly_thermal",
        "list_status_items",
        "list_project_climate_sources",
        "get_project_location",
        "list_assets",
    }
)
UPLOADS = frozenset({"create_asset_upload_intents", "complete_asset_uploads"})
STAGES = {
    "draft": READS | UPLOADS | {"replace_table", "apply_envelope_command"},
    "save": READS | {"save_draft_as"},
    "project": READS | UPLOADS | {"create_status_items", "update_status_item", "attach_weather_source"},
}
BEFORE_FILE = "merge_before.json"


@dataclass
class MergePhn(Phn):
    """``Phn`` that refuses, before sending, what the current merge stage may not call."""

    stage: str = "draft"

    async def call(self, tool: str, args: dict[str, Any]) -> Any:
        if tool not in STAGES[self.stage]:
            raise LoadError(f"a merge does not call {tool} in its {self.stage} stage")
        if tool == "replace_table" and args.get("table_name") not in REPLACEABLE:
            raise LoadError(f"a merge does not replace {args.get('table_name')}")
        return await super().call(tool, args)


def _node(doc: dict[str, Any], path: tuple[str, ...]) -> Any:
    node: Any = doc["tables"]
    for part in path:
        node = node[part]
    return node


def _active_version(project: dict[str, Any]) -> dict[str, Any]:
    if not (active := project.get("active_version")):
        raise LoadError("the project has no active version")
    return active


def merge_tables(bundle: Bundle) -> list[TargetTable]:
    """The allow-listed row tables the bundle has rows for, in the loader's link order."""
    return [t for t in row_tables(bundle.document) if t.name in MERGE_TABLES and _node(bundle.document, t.path)["rows"]]


def _written_paths(bundle: Bundle) -> list[tuple[str, ...]]:
    paths = [(name,) for name in ENVELOPE_TABLES if bundle.document["tables"].get(name)]
    return paths + [t.path for t in merge_tables(bundle)]


def _sent_options(bundle: Bundle, before: dict[str, Any]) -> dict[str, Any]:
    sent: dict[str, Any] = {}
    for table in merge_tables(bundle):
        sent.update(table_options(table, before["single_select_options"], bundle.document["single_select_options"]))
    return sent


def _strip(doc: dict[str, Any], paths: list[tuple[str, ...]], owned: set[str]) -> dict[str, Any]:
    """The document without the written tables and their option lists: what part B compares."""
    out = copy.deepcopy(doc)
    for path in paths:
        parent: Any = out["tables"]
        for part in path[:-1]:
            parent = parent[part]
        parent.pop(path[-1], None)
    for key in owned:
        out["single_select_options"].pop(key, None)
    return out


def _labels(options: Any) -> dict[str, Any]:
    return {o["id"]: o.get("label") for o in options or []}


def _is_builtin(field_def: dict[str, Any]) -> bool:
    if "origin" in field_def:
        return field_def["origin"] == "built_in"
    return not str(field_def.get("field_key", "")).startswith("cf_")  # custom field keys carry the cf_ prefix


def _builtin_defs(node: dict[str, Any]) -> dict[str, Any]:
    return {f["field_key"]: f for f in node.get("field_defs", []) if _is_builtin(f)}


def merge_asset_plan(bundle: Bundle) -> list[AssetEntry]:
    """Only the files the written rows reference: no model file, and the weather file waits for the save."""
    if missing := missing_references(bundle):
        raise LoadError(f"document references assets absent from the manifest: {missing}")
    parts = [_node(bundle.document, p) for p in _written_paths(bundle)]
    wanted = {s for s in symbolic_references(parts) if s.startswith("asset_sym_")}
    return [a for a in bundle.assets if a.symbolic_id in wanted]


def weather_plan(bundle: Bundle) -> list[AssetEntry]:
    files = set(weather_files(bundle))
    return [a for a in bundle.assets if a.symbolic_id in files]


def table_problems(bundle: Bundle, before: dict[str, Any]) -> list[str]:
    """Each written table empty in production, with production's built-in fields and no link out of the merge."""
    problems: list[str] = []
    paths = _written_paths(bundle)
    for path in paths:
        node, name = _node(before, path), ".".join(path)
        rows = node["rows"] if isinstance(node, dict) else node
        if rows:
            problems.append(f"{name} already holds {len(rows)} row(s): a merge fills empty tables only")
        if not isinstance(node, dict):
            continue
        if custom := [f["field_key"] for f in node.get("field_defs", []) if not _is_builtin(f)]:
            problems.append(f"{name} already has custom fields {custom}")
        ours = _node(bundle.document, path)
        if _builtin_defs(node) != _builtin_defs(ours):
            problems.append(f"{name}: production's built-in field definitions differ from the bundle's")
        for field_def in ours.get("field_defs", []):
            target = tuple((field_def.get("config") or {}).get("target_table_path") or ())
            if field_def.get("field_type") != "linked_record" or target in paths:
                continue
            key = field_def["field_key"]
            if any((row.get("custom_links") or {}).get(key) for row in ours["rows"]):
                problems.append(f"{name}.{key} links to {'.'.join(target)}, which a merge does not write")
    for key, sent in _sent_options(bundle, before).items():
        had, will = _labels(before["single_select_options"].get(key)), _labels(sent)
        if lost := [f"{i} {label!r}" for i, label in had.items() if will.get(i) != label]:
            problems.append(f"option list {key}: production options {lost} would be dropped or relabelled")
    return problems


async def merge_preflight(phn: Phn, bundle: Bundle, project_id: str, bt_number: str) -> tuple[dict[str, Any], IdMaps]:
    """Reads only. Returns the pre-merge document and the catalog map; raises with every problem found."""
    project = await phn.call("get_project", {"project_id": project_id})
    if (number := str(project["project"].get("bt_number"))) != bt_number:
        raise LoadError(f"project {project_id} holds number {number!r}, not {bt_number!r}; not merging")
    active = _active_version(project)
    phn.project_id, phn.version_id = project_id, active["id"]
    doc = await phn.document()
    problems: list[str] = []
    if active.get("locked"):
        problems.append("the active version is locked: a merge cannot write a draft on it")
    if doc.get("source") != "version":
        problems.append("the token owner already has a draft on this project: a merge needs a clean start")
    before = body_of(doc)
    problems += table_problems(bundle, before)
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
    plan = merge_asset_plan(bundle)
    dry = IdMaps(catalog=maps.catalog, assets={a.symbolic_id: "asset_preflight" for a in plan})
    for path in _written_paths(bundle):
        try:
            remap(copy.deepcopy(_node(bundle.document, path)), dry)
        except BundleError as exc:
            problems.append(f"{'.'.join(path)}: {exc}")
    problems += verify_files(plan + weather_plan(bundle), bundle.snapshot_root)
    membranes = membrane_materials(bundle.document["tables"].get("project_materials", []))
    problems += oversized_assemblies(bundle.document["tables"].get("assemblies", []), membranes)
    problems += split_membrane_layers(bundle.document["tables"].get("assemblies", []), membranes)
    if len(weather_files(bundle)) > 1:
        problems.append("more than one weather file on the loaded model entry; the project holds one")
    if problems:
        raise PreflightFailed(problems)
    return before, maps


async def merge(
    phn: MergePhn, bundle: Bundle, project_id: str, bt_number: str, out_dir: Path, put: PutBytes, log: Log
) -> LoadResult:
    """Run 1: write the legacy rows into the draft, verify, stop unsaved."""
    phn.stage = "draft"
    log(f"merge into project {project_id}: preflight (no writes)")
    before, maps = await merge_preflight(phn, bundle, project_id, bt_number)
    listed = (await phn.call("list_status_items", {"project_id": project_id}))["items"]
    _write(
        out_dir / BEFORE_FILE,
        {
            "project_id": project_id,
            "version_id": phn.version_id,
            "version_etag": phn.version_etag,
            "status_items": len(listed),
            "document": before,
        },
    )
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

    sent = _sent_options(bundle, before)
    payloads: list[tuple[str, dict[str, Any]]] = []
    for table in merge_tables(bundle):
        env = table_envelope(bundle.document, table)
        owned = table_options(table, before["single_select_options"], bundle.document["single_select_options"])
        payload = {
            "rows": remap(env["rows"], maps),
            "field_defs": env["field_defs"],
            "single_select_options": {k: sent[k] for k in owned},
        }
        await phn.replace_table(table.name, payload)
        payloads.append((table.name, payload))
        log(f"  {table.name}: {len(env['rows'])} rows")
    for name, payload in payloads:  # as a load does: a replace fills defaults only on the rows it adds
        await phn.replace_table(name, payload)
    save_id_maps(out_dir, phn, maps, "tables")

    await verify_merge(phn, bundle, maps, before, body_of(await phn.document()), result, out_dir, log)
    _write(out_dir / "load_result.json", result.__dict__)
    log("stopped at the draft (not saved): review it, then run again with --finish --save-as")
    return result


async def finish_merge(
    phn: MergePhn,
    bundle: Bundle,
    project_id: str,
    bt_number: str,
    out_dir: Path,
    save_as: str,
    put: PutBytes,
    log: Log,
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
    phn.stage = "draft"
    project = await phn.call("get_project", {"project_id": project_id})
    if (number := str(project["project"].get("bt_number"))) != bt_number:
        raise LoadError(f"project {project_id} holds number {number!r}, not {bt_number!r}")
    active_id = _active_version(project)["id"]
    phn.project_id, phn.version_id = project_id, saved["version_id"]
    if problems := verify_files(weather_plan(bundle), bundle.snapshot_root):
        raise PreflightFailed(problems)
    result = LoadResult(project_id=project_id, version_id=phn.version_id)
    current = await phn.document()

    if current.get("source") == "draft":
        if active_id != saved["version_id"] or phn.version_etag != saved["version_etag"]:
            raise LoadError(
                f"the project was saved since run 1 read version {saved['version_id']} (active: {active_id}): "
                "the draft would drop those edits; nothing was saved"
            )
        log("verify the reviewed draft")
        await verify_merge(phn, bundle, maps, before, body_of(current), result, out_dir, log)
        if not result.passed:
            raise LoadError("the draft no longer verifies; it is left unsaved for inspection")
        phn.stage = "save"
        done = await phn.call("save_draft_as", {**phn.ids, "name": save_as})
        if not (new_id := (done.get("version") or {}).get("id")):
            raise LoadError("save_draft_as returned no version id")
        phn.version_id = result.saved_version_id = new_id
        log(f"saved version {save_as!r}: {phn.version_id}")
    else:
        phn.version_id = result.version_id = result.saved_version_id = active_id
        log(f"no draft left: verifying that active version {active_id} holds the merge")
    phn.stage = "draft"  # reads only until the project stage
    version = await phn.call("get_document", {"project_id": project_id, "version_id": result.saved_version_id})
    if version.get("source") != "version":
        raise LoadError(f"version {result.saved_version_id} read back as {version.get('source')!r}")
    await verify_merge(phn, bundle, maps, before, body_of(version), result, out_dir, log, source="version")
    if not result.passed:
        raise LoadError(f"saved version {result.saved_version_id} differs; inspect it before anything else")

    phn.stage = "project"
    if saved["status_items"]:
        log(f"status items: the project held {saved['status_items']} before the merge; none created")
    else:  # creates them, or after a stopped run 2 compares what it created
        result.status_mismatches = await resume_status_items(phn, bundle, log)
    result.file_problems = await _weather(phn, bundle, put, log)
    result.passed = not (result.status_mismatches or result.file_problems)
    _write(out_dir / "load_calls.json", [c.__dict__ for c in phn.calls])
    _write(out_dir / "load_result.json", result.__dict__)
    return result


async def _weather(phn: Phn, bundle: Bundle, put: PutBytes, log: Log) -> list[str]:
    plan = weather_plan(bundle)
    if not plan:
        return []
    sources = (await phn.call("list_project_climate_sources", {"project_id": phn.project_id})).get("items", [])
    location = await phn.call("get_project_location", {"project_id": phn.project_id}) or {}
    if any(s.get("kind") == "weather" for s in sources) or location.get("epw_asset_id"):
        log("weather: the project already has a weather source or a location EPW; left as it is")
        return []
    assets, _ = await upload_files(phn, plan, put)
    asset_id = assets[plan[0].symbolic_id]
    await phn.call("attach_weather_source", {"project_id": phn.project_id, "epw_asset_id": asset_id})
    sources = (await phn.call("list_project_climate_sources", {"project_id": phn.project_id})).get("items", [])
    refs = [s.get("ref") for s in sources if s.get("kind") == "weather"]
    log("weather source attached")
    return [] if refs == [asset_id] else [f"weather source points at {refs}, expected [{asset_id}]"]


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
    expected: dict[str, Any] = {"tables": {}}  # only the written tables: a merge never maps the bundle's windows
    for path in paths:
        parent: Any = expected["tables"]
        for part in path[:-1]:
            parent = parent.setdefault(part, {})
        parent[path[-1]] = remap(copy.deepcopy(_node(bundle.document, path)), maps)
    sent = _sent_options(bundle, before)
    part_a: list[Difference] = []
    for path in paths:
        part_a += deep_diff(_node(expected, path), _node(actual, path), "doc.tables." + ".".join(path))
    for key in sorted(sent):
        part_a += deep_diff(sent[key], actual["single_select_options"].get(key), f"doc.single_select_options.{key}")
    part_b = deep_diff(_strip(before, paths, set(sent)), _strip(actual, paths, set(sent)))
    for key in sorted(sent):
        had, now = _labels(before["single_select_options"].get(key)), _labels(actual["single_select_options"].get(key))
        part_b += [
            Difference(f"doc.single_select_options.{key}[{i}].label", label, now.get(i, "<absent>"))
            for i, label in had.items()
            if now.get(i) != label
        ]
    leftover = leftover_symbolic(actual)
    r_by_name = []
    for assembly in expected["tables"].get("assemblies", []):  # assembly ids are the bundle's
        thermal = await phn.call(
            "get_envelope_assembly_thermal", {**phn.ids, "assembly_id": assembly["id"], "source": source}
        )
        r_by_name.append((assembly["name"], thermal.get("r_construction_m2k_w")))
    r_mismatches = check_assemblies(bundle.report, r_by_name)
    result.unexpected = len(part_a) + len(part_b)
    result.computed_mismatches = len(r_mismatches)
    result.passed = not (part_a or part_b or leftover or r_mismatches)
    _write(
        out_dir / "load_diff.json",
        {
            "part_a_written_vs_bundle": [d.as_json() for d in part_a],
            "part_b_untouched_vs_before": [d.as_json() for d in part_b],
            "leftover_symbolic_ids": leftover,
            "written": [".".join(p) for p in paths],
        },
    )
    _write(out_dir / "load_checks.json", {"assemblies": {"n": len(r_by_name), "mismatches": r_mismatches}})
    _write(out_dir / "load_calls.json", [c.__dict__ for c in phn.calls])
    log(
        f"verify ({source}): part A {len(part_a)} difference(s), part B {len(part_b)}; "
        f"leftover ids {len(leftover)}; R mismatches {len(r_mismatches)}"
    )
    for d in (part_a + part_b)[:20]:
        log(f"  {d.path}: expected {short(d.expected)} got {short(d.actual)}")


__all__ = ["MERGE_TABLES", "MergePhn", "finish_merge", "merge", "merge_asset_plan", "merge_tables", "table_problems"]
