"""The V0 loader's call sequence (migration Phase 3, spec section 3).

Preflight with no writes, create the project, upload files, envelope, row tables,
model file, weather source and status items, then read the draft back and diff it
against the bundle. A run ends at the draft unless asked to save: ``save`` commits
the draft into the active version, ``save_as`` into a new named version, and
either happens only after the verify passes.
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
from scripts._v0_load_client import LoadError, Phn, ToolError, TransportError, body_of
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
PROJECT_FIELDS = ("name", "bt_number", "client", "cert_programs", "phius_number", "phius_dropbox_url")
ID_MAPS_FILE = "load_id_maps.json"
EVIDENCE_FILES = ("load_result.json", "load_diff.json", ID_MAPS_FILE, "load_checks.json", "load_calls.json")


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
    save: bool = False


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
    project_mismatches: int = 0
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


def clear_evidence(out_dir: Path, keep_id_maps: bool = False) -> None:
    for name in EVIDENCE_FILES:
        if not (keep_id_maps and name == ID_MAPS_FILE):
            (out_dir / name).unlink(missing_ok=True)


def save_id_maps(out_dir: Path, phn: Phn, maps: IdMaps, step: str | None = None) -> None:
    """Write the id maps now, so a run that stops later can be resumed (``--resume``) without rebuilding them."""
    if step and step not in maps.steps:
        maps.steps.append(step)
    data = {"project_id": phn.project_id, "version_id": phn.version_id, "steps": maps.steps, **maps.as_json()}
    partial = out_dir / (ID_MAPS_FILE + ".partial")
    _write(partial, data)
    partial.replace(out_dir / ID_MAPS_FILE)  # atomic: a run killed mid-write leaves the previous maps whole


def check_save_options(options: LoadOptions) -> None:
    if options.save_as is not None and not options.save_as.strip():
        raise LoadError("--save-as needs a version name")
    if options.save and options.save_as is not None:
        raise LoadError("use --save or --save-as, not both")


async def load(phn: Phn, bundle: Bundle, options: LoadOptions, put: PutBytes, log: Log) -> LoadResult:
    check_save_options(options)
    options.bt_number = options.bt_number.strip()  # the server stores it trimmed; check and compare the same value
    if not options.bt_number:
        raise LoadError("the project number is empty")
    clear_evidence(options.out_dir)  # a failed retry must not leave an earlier run's PASS evidence in place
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
    save_id_maps(options.out_dir, phn, maps, "catalog")
    await phn.document()

    plan = asset_plan(bundle)
    log(f"upload {len(plan)} files")
    maps.assets, result.files_reused = await upload_files(phn, plan, put)
    result.files_uploaded = len(plan) - result.files_reused
    save_id_maps(options.out_dir, phn, maps, "assets")

    log("project materials and assemblies")
    await load_materials(phn, bundle, maps)
    batches = await load_assemblies(phn, bundle, maps)
    log(f"  {len(bundle.document['tables']['assemblies'])} assemblies in {batches} batch(es)")

    log("frames and glazings (picks), window types, cleanup, manufacturer filters")
    await load_apertures(phn, bundle, maps, picked=lambda: save_id_maps(options.out_dir, phn, maps, "picks"))

    await load_row_tables(phn, bundle, maps, log)
    result.file_problems = await load_model_and_weather(phn, bundle, maps, log)
    result.status_mismatches = await load_status_items(phn, bundle, log)
    await finish(phn, bundle, maps, options, result, log)
    return result


async def finish(phn: Phn, bundle: Bundle, maps: IdMaps, options: LoadOptions, result: LoadResult, log: Log) -> None:
    """Verify the draft, save it when asked and the verify passed, and write the result."""
    await verify(phn, bundle, maps, options, result, log)
    if options.save or options.save_as:
        check_save_options(options)
        if not result.passed:
            raise LoadError("verification failed; the draft is left unsaved for inspection")
        if options.save_as:
            saved = await phn.call("save_draft_as", {**phn.ids, "name": options.save_as})
            result.saved_version_id = (saved.get("version") or {}).get("id")
            log(f"saved version {options.save_as!r}: {result.saved_version_id}")
        else:
            current = await phn.call("get_document", phn.ids)  # also refreshes the version etag save_draft needs
            if current.get("source") != "draft":
                log("no draft left: this load was already saved; diffing the saved version again")
            else:
                await phn.call("save_draft", {**phn.ids, "if_match": current.get("version_body_etag")})
                log(f"saved the draft into the active version {phn.version_id}")
            result.saved_version_id = phn.version_id
        # A save commits whatever draft exists at that moment: read the saved version back and diff it again.
        stored = await phn.call("get_document", {"project_id": phn.project_id, "version_id": result.saved_version_id})
        expected = expected_document(bundle, maps, options.bt_number)
        _, unexpected = split_allowed(deep_diff(expected, body_of(stored)))
        if stored.get("source") != "version" or unexpected:
            result.passed = False
            result.notes.append(f"saved version differs from the verified draft: {len(unexpected)} difference(s)")
            _write(options.out_dir / "load_result.json", result.__dict__)
            raise LoadError(
                f"version {result.saved_version_id} is already saved but differs from the verified draft; "
                "inspect it before any further load"
            )
    else:
        log("stopped at the draft (not saved)")
    _write(options.out_dir / "load_result.json", result.__dict__)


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
    linked: set[str] = set()
    for entry in model_files(bundle):
        for model in entry.get("hbjson", []):
            asset_id = maps.assets[model["symbolic_asset_id"]]
            if asset_id in linked:  # the same bytes attached twice: one link (the server refuses a second)
                continue
            linked.add(asset_id)
            name = entry["display_name"]
            created = await phn.call(
                "create_hbjson_file", {"project_id": phn.project_id, "asset_id": asset_id, "display_name": name}
            )
            try:
                await phn.call("list_hbjson_spaces", {"project_id": phn.project_id, "file_id": created["id"]})
            except ToolError as exc:
                problems.append(f"model file {name} cannot be read: {exc.code or exc.text[:200]}")
            files = (await phn.call("list_hbjson_files", {"project_id": phn.project_id})).get("items", [])
            row = next((f for f in files if f.get("id") == created["id"]), {})
            if row.get("extraction_status") != "success":
                problems.append(f"model file {name} extraction status {row.get('extraction_status')!r}")
            if row.get("asset_id") != asset_id or row.get("display_name") != name:
                problems.append(f"model file {name} is linked as {row.get('display_name')!r} to {row.get('asset_id')}")
            log(f"model file {name}: extraction {row.get('extraction_status')}")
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
        created_ids.extend(await _create_status_batch(phn, batch, created_ids))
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


async def _create_status_batch(phn: Phn, batch: list[dict[str, Any]], created_ids: list[str]) -> list[str]:
    """Create one batch; ids in batch order. Not idempotent: after a transport break, read before sending again."""
    args = {"project_id": phn.project_id, "items": batch}
    try:
        return [item["id"] for item in (await phn.call("create_status_items", args))["items"]]
    except TransportError as exc:
        listed = (await phn.call("list_status_items", {"project_id": phn.project_id}))["items"]
        landed = [row for row in listed if row["id"] not in created_ids]
        if not landed:
            return [item["id"] for item in (await phn.call("create_status_items", args))["items"]]
        if (ids := _match_landed(batch, landed)) is None:
            raise LoadError(f"{len(landed)} status item(s) of a batch of {len(batch)} landed before {exc}") from None
        return ids


def _match_landed(batch: list[dict[str, Any]], landed: list[dict[str, Any]]) -> list[str] | None:
    """Pair each sent item with a landed row holding the same fields (identical items are interchangeable).

    Exact matches pair first. Only then may a done item the source leaves undated take a row the server
    stamped with a date (``load_status_items`` clears that stamp), so a stamp never steals a dated row.
    """
    if len(landed) != len(batch):
        return None
    free = list(landed)
    ids: list[str | None] = [None] * len(batch)
    relaxed = [k for k in STATUS_FIELDS if k != "completion_date"]
    for exact in (True, False):
        for i, item in enumerate(batch):
            if ids[i] is not None:
                continue
            if not exact and not (item["state"] == "done" and item["completion_date"] is None):
                return None
            keys = STATUS_FIELDS if exact else relaxed
            if row := next((r for r in free if all(r.get(k) == item[k] for k in keys)), None):
                free.remove(row)
                ids[i] = row["id"]
    return [i for i in ids if i is not None] if all(ids) else None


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
    u_items = _u_items(u_res)
    returned = Counter(i.get("aperture_type_id") for i in u_items)
    # One result per window type in the document, and none for an id it does not hold.
    coverage = [
        {"aperture_type_id": aid, "results": returned.get(aid, 0)}
        for aid in sorted(set(names) | {str(k) for k in returned})
        if returned.get(aid, 0) != 1 or aid not in names
    ]
    u_by_name = [
        (names[i["aperture_type_id"]], i.get("window_u_value_w_m2k", ABSENT))
        for i in u_items
        if i.get("aperture_type_id") in names
    ]
    project = (await phn.call("get_project", {"project_id": phn.project_id}))["project"]
    meta = {
        **bundle.project,
        "bt_number": options.bt_number,
        "cert_programs": bundle.project.get("cert_programs") or [],
    }
    project_mismatches = [
        {"field": k, "expected": meta.get(k), "actual": project.get(k)}
        for k in PROJECT_FIELDS
        if project.get(k) != meta.get(k)
    ]
    computed = {
        "tolerances": {"r_m2k_w": R_TOLERANCE, "u_w_m2k": U_TOLERANCE},
        "assemblies": {"n": len(r_by_name), "mismatches": check_assemblies(bundle.report, r_by_name)},
        "apertures": {
            "n": len(u_by_name),
            "mismatches": check_apertures(bundle.report, u_by_name) + coverage,
        },
        "project": {"mismatches": project_mismatches},
    }
    result.computed_mismatches = len(computed["assemblies"]["mismatches"]) + len(computed["apertures"]["mismatches"])
    result.project_mismatches = len(project_mismatches)
    result.passed = (
        not unexpected
        and not leftover
        and result.counts_equal
        and not result.computed_mismatches
        and not result.status_mismatches
        and not result.file_problems
        and not result.project_mismatches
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
    save_id_maps(out, phn, maps)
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


__all__ = [
    "ID_MAPS_FILE",
    "clear_evidence",
    "finish",
    "load_status_items",
    "save_id_maps",
    "LoadOptions",
    "LoadResult",
    "Log",
    "PreflightFailed",
    "ToolError",
    "load",
    "check_save_options",
]
