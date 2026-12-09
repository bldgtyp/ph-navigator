"""The V0 loader's call sequence (migration Phase 3, spec section 3).

Preflight with no writes, create the project, upload files, envelope, row tables,
model file, weather source and status items, then read the draft back and diff it
against the bundle. A run against anything but a loopback API ends at the draft;
a local run saves a named version only when asked.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from scripts._v0_load_bundle import (
    Bundle,
    IdMaps,
    asset_plan,
    expected_document,
    leftover_symbolic,
    model_files,
    remap,
    row_tables,
    table_envelope,
    table_options,
    weather_files,
)
from scripts._v0_load_client import LoadError, Phn, ToolError, body_of, is_local_api
from scripts._v0_load_diff import (
    ABSENT,
    R_TOLERANCE,
    U_TOLERANCE,
    check_apertures,
    check_assemblies,
    deep_diff,
    short,
    split_allowed,
    table_counts,
)
from scripts._v0_load_envelope import load_apertures, load_assemblies, load_materials
from scripts._v0_load_files import PutBytes, upload_files
from scripts._v0_load_preflight import run_preflight

STATUS_FIELDS = ("title", "state", "completion_date", "description", "order_index")
STATUS_BATCH = 50  # create_status_items limit
EVIDENCE_FILES = ("load_result.json", "load_diff.json", "load_id_maps.json", "load_checks.json", "load_calls.json")


class PreflightFailed(LoadError):
    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__(f"preflight found {len(problems)} problem(s); nothing was written")


@dataclass
class LoadOptions:
    api: str
    bt_number: str
    out_dir: Path
    save_as: str | None = None


@dataclass
class LoadResult:
    project_id: str = ""
    version_id: str = ""
    saved_version_id: str | None = None
    unexpected: int = 0
    allowed: int = 0
    counts_equal: bool = False
    computed_mismatches: int = 0
    status_mismatches: int = 0
    file_problems: list[str] = field(default_factory=list)
    files_uploaded: int = 0
    files_reused: int = 0
    passed: bool = False
    notes: list[str] = field(default_factory=list)


class Log:
    """Timestamped progress lines to stdout and ``load.log``. Never given a token or a signed URL."""

    def __init__(self, stream: TextIO | None) -> None:
        self.stream = stream
        self.t0 = time.perf_counter()

    def __call__(self, message: str) -> None:
        line = f"[{time.perf_counter() - self.t0:7.1f}s] {message}"
        print(line, flush=True)
        if self.stream:
            self.stream.write(line + "\n")
            self.stream.flush()


def refuse_save_outside_local(options: LoadOptions) -> None:
    if options.save_as and not is_local_api(options.api):
        raise LoadError(f"refusing to save: {options.api} is not a loopback API. A production load ends at the draft.")


async def load(phn: Phn, bundle: Bundle, options: LoadOptions, put: PutBytes, log: Log) -> LoadResult:
    refuse_save_outside_local(options)
    options.bt_number = options.bt_number.strip()  # the server stores it trimmed; check and compare the same value
    if not options.bt_number:
        raise LoadError("the project number is empty")
    for name in EVIDENCE_FILES:  # a failed retry must not leave an earlier run's PASS evidence in place
        (options.out_dir / name).unlink(missing_ok=True)
    result = LoadResult()
    maps = IdMaps()

    log("preflight (no writes)")
    pre = await run_preflight(phn, bundle, options.bt_number)
    if pre.problems:
        raise PreflightFailed(pre.problems)
    maps.catalog = pre.catalog_map

    log(f"create project {options.bt_number}")
    meta = bundle.project
    created = await phn.call(
        "create_project",
        {
            "name": meta["name"],
            "bt_number": options.bt_number,
            "cert_programs": meta.get("cert_programs") or [],
            "client": meta.get("client"),
            "phius_number": meta.get("phius_number"),
            "phius_dropbox_url": meta.get("phius_dropbox_url"),
        },
    )
    phn.project_id = result.project_id = created["project"]["id"]
    phn.version_id = result.version_id = created["active_version"]["id"]
    log(f"  project {phn.project_id}, version {phn.version_id}")
    await phn.document()

    plan = asset_plan(bundle)
    log(f"upload {len(plan)} files")
    maps.assets, result.files_reused = await upload_files(phn, plan, put)
    result.files_uploaded = len(plan) - result.files_reused

    log("project materials and assemblies")
    await load_materials(phn, bundle, maps)
    batches = await load_assemblies(phn, bundle, maps)
    log(f"  {len(bundle.document['tables']['assemblies'])} assemblies in {batches} batch(es)")

    log("frames and glazings (picks), window types, cleanup, manufacturer filters")
    await load_apertures(phn, bundle, maps)

    await load_row_tables(phn, bundle, maps, log)
    result.file_problems = await load_model_and_weather(phn, bundle, maps, log)
    result.status_mismatches = await load_status_items(phn, bundle, log)

    await verify(phn, bundle, maps, options, result, log)
    if options.save_as:
        refuse_save_outside_local(options)
        if not result.passed:
            raise LoadError("verification failed; the draft is left unsaved for inspection")
        saved = await phn.call("save_draft_as", {**phn.ids, "name": options.save_as})
        result.saved_version_id = (saved.get("version") or {}).get("id")
        log(f"saved version {options.save_as!r}: {result.saved_version_id}")
    else:
        log("stopped at the draft (not saved)")
    _write(options.out_dir / "load_result.json", result.__dict__)
    return result


async def load_row_tables(phn: Phn, bundle: Bundle, maps: IdMaps, log: Log) -> None:
    doc_options = body_of(await phn.document())["single_select_options"]
    bundle_options = bundle.document["single_select_options"]
    payloads: list[tuple[str, dict[str, Any]]] = []
    for table in row_tables(bundle.document):
        env = table_envelope(bundle.document, table)
        payload = {
            "rows": remap(env["rows"], maps),
            "field_defs": env["field_defs"],
            "single_select_options": table_options(table, doc_options, bundle_options),
        }
        await phn.replace_table(table.name, payload)
        payloads.append((table.name, payload))
        log(f"  {table.name}: {len(env['rows'])} rows")
    # A replace fills defaults (a room's ceiling height, select defaults) only on rows it adds.
    # Sending each payload again, once every row id exists, keeps the bundle's blanks blank.
    for name, payload in payloads:
        await phn.replace_table(name, payload)
    log("  row tables replayed once their row ids exist")


async def load_model_and_weather(phn: Phn, bundle: Bundle, maps: IdMaps, log: Log) -> list[str]:
    """Link the model file and read it once (runs extraction); attach and check the weather file. Returns problems."""
    problems: list[str] = []
    for entry in model_files(bundle):
        for model in entry.get("hbjson", []):
            created = await phn.call(
                "create_hbjson_file",
                {
                    "project_id": phn.project_id,
                    "asset_id": maps.assets[model["symbolic_asset_id"]],
                    "display_name": entry["display_name"],
                },
            )
            try:
                await phn.call("list_hbjson_spaces", {"project_id": phn.project_id, "file_id": created["id"]})
            except ToolError as exc:
                problems.append(f"model file {entry['display_name']} cannot be read: {exc.code or exc.text[:200]}")
            files = (await phn.call("list_hbjson_files", {"project_id": phn.project_id})).get("items", [])
            status = next((f.get("extraction_status") for f in files if f.get("id") == created["id"]), None)
            if status != "success":
                problems.append(f"model file {entry['display_name']} extraction status {status!r}")
            log(f"model file {entry['display_name']}: extraction {status}")
    for weather in weather_files(bundle):  # preflight allows at most one
        asset_id = maps.assets[weather]
        await phn.call("attach_weather_source", {"project_id": phn.project_id, "epw_asset_id": asset_id})
        sources = (await phn.call("list_project_climate_sources", {"project_id": phn.project_id})).get("items", [])
        refs = [src.get("ref") for src in sources if src.get("kind") == "weather"]
        if refs != [asset_id]:
            problems.append(f"weather source points at {refs}, expected [{asset_id}]")
        log("weather source attached")
    return problems


def status_payload(item: dict[str, Any]) -> dict[str, Any]:
    """The tool's fields only. An explicit ``completion_date`` (null included) keeps a done item undated."""
    return {k: item.get(k) for k in STATUS_FIELDS}


async def load_status_items(phn: Phn, bundle: Bundle, log: Log) -> int:
    """Create the items, clear any date the server stamped where the source has none, return mismatches."""
    if not bundle.status_items:
        return 0
    items = [status_payload(i) for i in bundle.status_items]
    created_ids: list[str] = []
    for start in range(0, len(items), STATUS_BATCH):
        batch = items[start : start + STATUS_BATCH]
        res = await phn.call("create_status_items", {"project_id": phn.project_id, "items": batch})
        created_ids.extend(item["id"] for item in res["items"])
    if len(created_ids) != len(items):
        raise LoadError(f"created {len(created_ids)} status items for {len(items)} sent")
    pairs = dict(zip(created_ids, items, strict=True))  # by created id: tied order_index values stay distinct
    back = {b["id"]: b for b in (await phn.call("list_status_items", {"project_id": phn.project_id}))["items"]}
    for item_id, src in pairs.items():
        if src["completion_date"] is None and back.get(item_id, {}).get("completion_date") is not None:
            await phn.call(
                "update_status_item",
                {"project_id": phn.project_id, "item_id": item_id, "changes": {"completion_date": None}},
            )
    back = {b["id"]: b for b in (await phn.call("list_status_items", {"project_id": phn.project_id}))["items"]}
    mismatches = set(back) != set(pairs) or any(
        back[item_id].get(k) != src[k] for item_id, src in pairs.items() for k in STATUS_FIELDS
    )
    log(f"status items: {len(back)} created")
    return int(mismatches)


async def verify(phn: Phn, bundle: Bundle, maps: IdMaps, options: LoadOptions, result: LoadResult, log: Log) -> None:
    """Read the draft back, diff it against the bundle, compare counts and computed values; write the evidence."""
    log("read back and diff")
    actual = body_of(await phn.document())
    expected = expected_document(bundle, maps, options.bt_number)
    allowed, unexpected = split_allowed(deep_diff(expected, actual))
    if leftover := leftover_symbolic(actual):
        result.notes.append(f"symbolic ids left in the draft: {leftover}")
    counts_expected, counts_actual = table_counts(expected), table_counts(actual)
    result.counts_equal = counts_expected == counts_actual
    result.allowed, result.unexpected = len(allowed), len(unexpected)

    r_by_name: list[tuple[str, Any]] = []
    for assembly in expected["tables"]["assemblies"]:
        thermal = await phn.call(
            "get_envelope_assembly_thermal", {**phn.ids, "assembly_id": assembly["id"], "source": "draft"}
        )
        r_by_name.append((assembly["name"], thermal.get("r_construction_m2k_w", ABSENT)))
    u_res = await phn.call("calculate_aperture_u_values", {**phn.ids, "source": "draft"})
    names = {a["id"]: a["name"] for a in expected["tables"]["apertures"]}
    u_by_name = [
        (names.get(i.get("aperture_type_id", ""), i.get("aperture_type_id", "")), i.get("window_u_value_w_m2k", ABSENT))
        for i in _u_items(u_res)
    ]
    computed = {
        "tolerances": {"r_m2k_w": R_TOLERANCE, "u_w_m2k": U_TOLERANCE},
        "assemblies": {"n": len(r_by_name), "mismatches": check_assemblies(bundle.report, r_by_name)},
        "apertures": {"n": len(u_by_name), "mismatches": check_apertures(bundle.report, u_by_name)},
    }
    result.computed_mismatches = len(computed["assemblies"]["mismatches"]) + len(computed["apertures"]["mismatches"])
    result.passed = (
        not unexpected
        and not leftover
        and result.counts_equal
        and not result.computed_mismatches
        and not result.status_mismatches
        and not result.file_problems
    )
    out = options.out_dir
    _write(
        out / "load_diff.json",
        {
            "allowed_rule": "project_frames/project_glazings[*].catalog_origin.synced_at and .catalog_schema_version",
            "unexpected": [d.as_json() for d in unexpected],
            "allowed": [d.as_json() for d in allowed],
            "allowed_by_field": dict(Counter(d.path.rsplit(".", 1)[-1] for d in allowed)),
            "leftover_symbolic_ids": leftover,
            "counts": {"expected": counts_expected, "actual": counts_actual, "equal": result.counts_equal},
        },
    )
    _write(out / "load_id_maps.json", {"project_id": phn.project_id, "version_id": phn.version_id, **maps.as_json()})
    _write(out / "load_checks.json", {**computed, "model_and_weather": {"problems": result.file_problems}})
    _write(out / "load_calls.json", [c.__dict__ for c in phn.calls])
    log(
        f"diff: {len(unexpected)} unexpected, {len(allowed)} allowed; counts equal: {result.counts_equal}; "
        f"computed mismatches: {result.computed_mismatches}; status mismatches: {result.status_mismatches}; "
        f"model/weather problems: {len(result.file_problems)}"
    )
    for d in unexpected[:20]:
        log(f"  {d.path}: expected {short(d.expected)} got {short(d.actual)}")


def _u_items(res: Any) -> list[dict[str, Any]]:
    if isinstance(res, list):
        return res
    for key in ("results", "items", "apertures"):
        if isinstance(res.get(key), list):
            return res[key]
    raise LoadError(f"unrecognized calculate_aperture_u_values result keys {sorted(res)}")


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, default=str))


__all__ = ["LoadOptions", "LoadResult", "Log", "PreflightFailed", "ToolError", "load", "refuse_save_outside_local"]
