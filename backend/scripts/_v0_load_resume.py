"""Resume a stopped V0 load: finish an existing draft and verify it (``v0_load --resume``).

A load that stops after creating its project leaves a draft that is complete up
to the failed step. Resume never creates a project and never re-runs the
envelope, window or row-table writes. It takes the id maps from the run's
``load_id_maps.json`` when that file holds them (``steps``), otherwise rebuilds
them from the project: catalog ids by preflight, frame and glazing ids by
catalog record from the draft, asset ids by content hash from the uploaded
assets. It creates the status items only when the project has none, checks the
model file and weather source by reading them, then verifies the draft exactly
as a load does. Outside a loopback API it ends at the draft, like a load.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from scripts._v0_load_bundle import Bundle, IdMaps, asset_plan, model_files, weather_files
from scripts._v0_load_client import LoadError, Phn, body_of
from scripts._v0_load_envelope import minted_ids
from scripts._v0_load_preflight import run_preflight
from scripts._v0_load_run import (
    ID_MAPS_FILE,
    STATUS_FIELDS,
    LoadOptions,
    LoadResult,
    Log,
    PreflightFailed,
    clear_evidence,
    finish,
    load_status_items,
    refuse_save_outside_local,
    save_id_maps,
    status_payload,
)


async def resume(phn: Phn, bundle: Bundle, options: LoadOptions, project_id: str, log: Log) -> LoadResult:
    refuse_save_outside_local(options)
    if not (project_id := project_id.strip()):
        raise LoadError("--resume needs a project id")
    options.bt_number = options.bt_number.strip()
    persisted = read_id_maps(options.out_dir, project_id)
    clear_evidence(options.out_dir, keep_id_maps=True)  # no earlier PASS survives this run
    project = await phn.call("get_project", {"project_id": project_id})
    if (number := str(project["project"].get("bt_number"))) != options.bt_number:
        raise LoadError(f"project {project_id} holds number {number!r}, not {options.bt_number!r}; not resuming")
    phn.project_id = project_id
    phn.version_id = persisted.get("version_id") or project["active_version"]["id"]
    result = LoadResult(project_id=phn.project_id, version_id=phn.version_id)
    log(f"resume project {project_id}, version {phn.version_id}: preflight (no writes)")
    pre = await run_preflight(phn, bundle, options.bt_number, own_project=project_id)
    if pre.problems:
        raise PreflightFailed(pre.problems)

    maps = await rebuild_maps(phn, bundle, persisted, pre.catalog_map, log)
    save_id_maps(options.out_dir, phn, maps)
    result.status_mismatches = await resume_status_items(phn, bundle, log)
    result.file_problems = await check_model_and_weather(phn, bundle, maps)
    await finish(phn, bundle, maps, options, result, log)
    return result


def read_id_maps(out_dir: Path, project_id: str) -> dict[str, Any]:
    """The persisted maps of this project, or nothing. Another project's maps are refused, never mixed in."""
    path = out_dir / ID_MAPS_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        raise LoadError(f"{path} is not a JSON object; move it aside to rebuild the id maps")
    if data.get("project_id") != project_id:
        raise LoadError(
            f"{path} holds the id maps of project {data.get('project_id')!r}, not {project_id!r}; "
            "move it aside to rebuild them"
        )
    return data


async def rebuild_maps(
    phn: Phn, bundle: Bundle, persisted: dict[str, Any], catalog_map: dict[str, str], log: Log
) -> IdMaps:
    """Persisted maps for the steps that completed; every other map rebuilt from the project."""
    steps = set(persisted.get("steps") or [])
    maps = IdMaps(catalog=persisted["catalog"] if "catalog" in steps else catalog_map)
    tables = bundle.document["tables"]
    if "picks" in steps:
        maps.frames, maps.glazings = persisted["frames"], persisted["glazings"]
    else:
        draft = body_of(await phn.document())["tables"]
        maps.frames = minted_ids(tables["project_frames"], draft["project_frames"], maps)
        maps.glazings = minted_ids(tables["project_glazings"], draft["project_glazings"], maps)
    maps.assets = persisted["assets"] if "assets" in steps else await assets_by_hash(phn, bundle)
    maps.steps = ["catalog", "assets", "picks"]
    rebuilt = sorted({"catalog", "assets", "picks"} - steps)
    log(f"id maps: rebuilt {', '.join(rebuilt)} from the project" if rebuilt else f"id maps: from {ID_MAPS_FILE}")
    return maps


async def assets_by_hash(phn: Phn, bundle: Bundle) -> dict[str, str]:
    """Symbolic asset id -> the one uploaded project asset with its SHA-256. Missing or ambiguous hashes stop."""
    listed = (await phn.call("list_assets", {"project_id": phn.project_id}))["assets"]
    by_hash: dict[str, list[str]] = {}
    for row in listed:
        if row.get("upload_status") != "uploaded":
            continue
        # A HEIC photo is stored as JPEG after upload: its bundle hash is kept as the original's.
        original = (row.get("metadata") or {}).get("converted_from_content_hash_sha256")
        for sha in {str(h).lower() for h in (row["content_hash_sha256"], original) if h}:
            by_hash.setdefault(sha, []).append(row["id"])
    out: dict[str, str] = {}
    problems: list[str] = []
    for asset in asset_plan(bundle):
        ids = by_hash.get(asset.sha256.lower(), [])
        if len(ids) == 1:
            out[asset.symbolic_id] = ids[0]
        elif not ids:
            problems.append(f"{asset.symbolic_id}: no uploaded asset with its hash")
        else:
            problems.append(f"{asset.symbolic_id}: {len(ids)} uploaded assets share its hash {sorted(ids)}")
    if problems:
        raise LoadError("cannot rebuild the asset map (resume does not upload files):\n  " + "\n  ".join(problems))
    return out


async def resume_status_items(phn: Phn, bundle: Bundle, log: Log) -> int:
    """Create the status items when the project has none; otherwise compare them and never create."""
    existing = (await phn.call("list_status_items", {"project_id": phn.project_id}))["items"]
    if not existing:
        return await load_status_items(phn, bundle, log)
    want = Counter(tuple(status_payload(i)[k] for k in STATUS_FIELDS) for i in bundle.status_items)
    got = Counter(tuple(row.get(k) for k in STATUS_FIELDS) for row in existing)
    log(f"status items: {len(existing)} already in the project; compared, none created")
    return int(want != got)


async def check_model_and_weather(phn: Phn, bundle: Bundle, maps: IdMaps) -> list[str]:
    """Read-only: the model file is linked and extracted, and the weather source is attached. Returns problems."""
    problems: list[str] = []
    expected: dict[str, str] = {}
    for entry in model_files(bundle):
        for model in entry.get("hbjson", []):
            expected.setdefault(maps.assets[model["symbolic_asset_id"]], entry["display_name"])  # first link wins
    files = (await phn.call("list_hbjson_files", {"project_id": phn.project_id})).get("items", [])
    for asset_id, name in expected.items():
        row = next((f for f in files if f.get("asset_id") == asset_id), None)
        if row is None:
            problems.append(f"model file {name}: no model file is linked to asset {asset_id} (resume does not link it)")
        elif row.get("extraction_status") != "success" or row.get("display_name") != name:
            problems.append(
                f"model file {name} is {row.get('display_name')!r} with extraction {row.get('extraction_status')!r}"
            )
    for weather in weather_files(bundle):
        sources = (await phn.call("list_project_climate_sources", {"project_id": phn.project_id})).get("items", [])
        refs = [src.get("ref") for src in sources if src.get("kind") == "weather"]
        if refs != [maps.assets[weather]]:
            problems.append(f"weather source points at {refs}, expected [{maps.assets[weather]}]")
    return problems


__all__ = ["assets_by_hash", "check_model_and_weather", "read_id_maps", "rebuild_maps", "resume", "resume_status_items"]
