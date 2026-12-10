"""Read a migration bundle and plan what the loader sends (migration Phase 3).

Pure functions over the files ``v0_transform`` writes: no network, no writes.
The loader remaps only the ids the bundle marks symbolic (project frames and
glazings, which the server mints at pick time, and assets, minted at upload
intent) plus catalog record ids, which differ between environments.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from features.project_document.envelope_models import APERTURE_DEFAULT_FRAME_ID, APERTURE_DEFAULT_GLAZING_ID
from features.project_document.options import option_list_key
from features.project_document.tables.registry import get_table_contract, iter_table_contracts
from scripts._v0_transform_targets import TARGET_BY_PATH, TARGET_TABLES, TargetTable

SYMBOLIC = re.compile(
    r"(?<![A-Za-z0-9_-])(?:asset|pfrm|pglz)_sym_[A-Za-z0-9_-]+"
)  # the transform's safe_token alphabet
HASH_CHUNK = 1024 * 1024
LINKED_RECORD = "linked_record"


class BundleError(Exception):
    """The bundle cannot be loaded as written."""


@dataclass(frozen=True)
class AssetEntry:
    symbolic_id: str
    asset_kind: str
    mime_type: str
    original_filename: str
    sha256: str
    size: int
    path: Path


@dataclass
class Bundle:
    directory: Path
    snapshot_root: Path
    document: dict[str, Any]
    project: dict[str, Any]
    assets: list[AssetEntry]
    status_items: list[dict[str, Any]]
    hbjson_files: list[dict[str, Any]]
    report: dict[str, Any]


@dataclass
class IdMaps:
    """Bundle id -> target id. ``catalog`` maps catalog record ids across environments.

    ``steps`` names the maps that are complete (``catalog``, ``assets``, ``picks`` for frames and
    glazings), so a resumed load knows which persisted maps it can trust.
    """

    catalog: dict[str, str] = field(default_factory=dict)
    frames: dict[str, str] = field(default_factory=dict)
    glazings: dict[str, str] = field(default_factory=dict)
    assets: dict[str, str] = field(default_factory=dict)
    steps: list[str] = field(default_factory=list)

    def as_json(self) -> dict[str, dict[str, str]]:
        return {"catalog": self.catalog, "frames": self.frames, "glazings": self.glazings, "assets": self.assets}


def _read(directory: Path, name: str) -> Any:
    path = directory / name
    if not path.is_file():
        raise BundleError(f"bundle file missing: {path}")
    return json.loads(path.read_text())


def load_bundle(directory: Path, snapshot_root: Path | None = None) -> Bundle:
    """Read the bundle. ``assets.json``'s relative snapshot root resolves against the bundles folder's parent."""
    assets_file = _read(directory, "assets.json")
    root = snapshot_root or directory.resolve().parent.parent / assets_file["snapshot_root"]
    assets = [
        AssetEntry(
            symbolic_id=a["symbolic_id"],
            asset_kind=a["asset_kind"],
            mime_type=a["mime_type"],
            original_filename=a["original_filename"],
            sha256=a["sha256"],
            size=a["size"],
            path=root / a["snapshot_path"],
        )
        for a in assets_file["assets"]
    ]
    return Bundle(
        directory=directory,
        snapshot_root=root,
        document=_read(directory, "document.json"),
        project=_read(directory, "project.json"),
        assets=assets,
        status_items=_read(directory, "status_items.json"),
        hbjson_files=_read(directory, "hbjson_files.json"),
        report=_read(directory, "report.json"),
    )


def model_files(bundle: Bundle) -> list[dict[str, Any]]:
    """The model-file entries marked for load (the latest one, by the transform's choice)."""
    return [f for f in bundle.hbjson_files if f.get("load")]


def _wanted_assets(bundle: Bundle) -> set[str]:
    wanted = set(symbolic_references(bundle.document))
    for entry in model_files(bundle):
        wanted |= {h["symbolic_asset_id"] for h in entry.get("hbjson", [])}
        wanted |= {e["symbolic_asset_id"] for e in entry.get("epw", [])}
    return {w for w in wanted if w.startswith("asset_sym_")}


def missing_references(bundle: Bundle) -> list[str]:
    """Asset ids the document or the loaded model entry references that the manifest lacks."""
    return sorted(_wanted_assets(bundle) - {a.symbolic_id for a in bundle.assets})


def asset_plan(bundle: Bundle) -> list[AssetEntry]:
    """Files to upload (decision P3-3): those a row or the model slot references, the loaded model and weather file."""
    if missing := missing_references(bundle):
        raise BundleError(f"document references assets absent from the manifest: {missing}")
    wanted = _wanted_assets(bundle)
    return [a for a in bundle.assets if a.symbolic_id in wanted]


def file_matches(asset: AssetEntry, data: bytes) -> bool:
    return len(data) == asset.size and hashlib.sha256(data).hexdigest() == asset.sha256


def _file_matches_on_disk(asset: AssetEntry) -> bool:
    if asset.path.stat().st_size != asset.size:
        return False
    digest = hashlib.sha256()
    with asset.path.open("rb") as handle:
        while chunk := handle.read(HASH_CHUNK):
            digest.update(chunk)
    return digest.hexdigest() == asset.sha256


def verify_files(assets: list[AssetEntry], root: Path) -> list[str]:
    """Every manifest file sits inside the snapshot root and matches its size and hash. One problem per bad file."""
    problems: list[str] = []
    real_root = root.resolve()
    for a in assets:
        try:
            if not a.path.resolve().is_relative_to(real_root):
                problems.append(f"file path leaves the snapshot root: {a.symbolic_id} {a.path}")
            elif not a.path.is_file():
                problems.append(f"file missing: {a.symbolic_id} {a.path}")
            elif not _file_matches_on_disk(a):
                problems.append(f"file differs from manifest (size or sha256): {a.symbolic_id} {a.path}")
        except OSError as exc:
            problems.append(f"file unreadable: {a.symbolic_id} {a.path} ({type(exc).__name__})")
    return problems


def weather_files(bundle: Bundle) -> list[str]:
    """Distinct weather files on the loaded model entries (the project holds one weather source)."""
    return sorted({e["symbolic_asset_id"] for entry in model_files(bundle) for e in entry.get("epw", [])})


def row_tables(document: dict[str, Any]) -> list[TargetTable]:
    """FieldDef row tables in dependency order: every link target loads before the table linking to it.

    Edges come from the server's declared sibling links (``dependent_links``) and from
    each bundle field definition of type ``linked_record``. Ties keep the registry order.
    """
    order = list(TARGET_TABLES.values())
    deps: dict[str, set[str]] = {t.name: set() for t in order}
    for contract in iter_table_contracts():
        target = TARGET_BY_PATH.get(tuple(contract.table_path or ()))
        for link in contract.dependent_links:
            dependent = TARGET_BY_PATH.get(tuple(link.dependent_table_path))
            if target and dependent and dependent is not target:
                deps[dependent.name].add(target.name)
    for t in order:
        for fdef in table_envelope(document, t).get("field_defs", []):
            if fdef.get("field_type") != LINKED_RECORD:
                continue
            target = TARGET_BY_PATH.get(tuple((fdef.get("config") or {}).get("target_table_path") or ()))
            if target is None:
                raise BundleError(f"{t.name}.{fdef.get('field_key')} links to an unknown table")
            if target is not t:
                deps[t.name].add(target.name)
    done: list[TargetTable] = []
    pending = list(order)
    while pending:
        ready = [t for t in pending if deps[t.name] <= {d.name for d in done}]
        if not ready:
            raise BundleError(f"link cycle between tables: {sorted(t.name for t in pending)}")
        done.append(ready[0])
        pending.remove(ready[0])
    return done


def table_envelope(document: dict[str, Any], table: TargetTable) -> dict[str, Any]:
    node: Any = document["tables"]
    for part in table.path:
        node = node[part]
    return node


def custom_option_prefix(table: TargetTable) -> str:
    return option_list_key(table.path, "cf_")


def builtin_option_keys(table: TargetTable) -> list[str] | None:
    """The built-in option-list keys the table's replace payload accepts, read from the server's request model.

    ``None`` when the model types the lists as a plain mapping (no fixed key set).
    """
    model = get_table_contract(table.name).replace_request_model
    field_info = model.model_fields.get("single_select_options") if model else None
    options_model = field_info.annotation if field_info else None
    if not (isinstance(options_model, type) and issubclass(options_model, BaseModel)):
        return None
    return [info.alias or name for name, info in options_model.model_fields.items()]


def table_options(table: TargetTable, doc_options: dict[str, Any], bundle_options: dict[str, Any]) -> dict[str, Any]:
    """Every option list the table owns, bundle values over the target's: the slice replaces them wholesale.

    A partial set fails validation with no field names (spike Q7), and a heat-pump leaf
    refuses a shared list it does not own, so the key set comes from the server's model.
    """
    keys = builtin_option_keys(table)
    if keys is None:
        keys = sorted({k for k in (*doc_options, *bundle_options) if k.startswith(table.label + ".")})
    out = {
        k: bundle_options[k] if k in bundle_options else doc_options[k]
        for k in keys
        if k in bundle_options or k in doc_options
    }
    prefix = custom_option_prefix(table)
    out.update({k: v for k, v in bundle_options.items() if k.startswith(prefix)})
    return out


def _is_reference(key: str | None, parent: str | None) -> bool:
    """Id-bearing positions: ``id``, ``*_id``, ``*_ids`` and the per-side values of an element's ``frames``."""
    return key is not None and (key == "id" or key.endswith(("_id", "_ids")) or parent == "frames")


def _walk(node: Any, fn: Any, key: str | None = None, parent: str | None = None) -> Any:
    if isinstance(node, dict):
        return {k: _walk(v, fn, k, key) for k, v in node.items()}
    if isinstance(node, list):
        return [_walk(v, fn, key, parent) for v in node]
    return fn(node, key, parent)


def symbolic_references(value: Any) -> list[str]:
    """Symbolic ids in reference positions only; text that merely looks like one is left alone."""
    found: list[str] = []

    def visit(node: Any, key: str | None, parent: str | None) -> Any:
        if isinstance(node, str) and _is_reference(key, parent) and SYMBOLIC.fullmatch(node):
            found.append(node)
        return node

    _walk(value, visit)
    return found


def remap(value: Any, maps: IdMaps) -> Any:
    """Replace symbolic ids in reference positions and catalog record ids. An unmapped symbolic id is an error."""
    lookup = {**maps.frames, **maps.glazings, **maps.assets}

    def swap(node: Any, key: str | None, parent: str | None) -> Any:
        if not isinstance(node, str):
            return node
        if key == "catalog_record_id":
            return maps.catalog.get(node, node)
        if _is_reference(key, parent) and SYMBOLIC.fullmatch(node):
            if node not in lookup:
                raise BundleError(f"no target id for {node}")
            return lookup[node]
        return node

    return _walk(value, swap)


def ambiguous_symbolic_ids(bundle: Bundle) -> list[str]:
    """Symbolic ids the manifest gives to more than one file: their uploads would overwrite one mapping."""
    hashes: dict[str, set[str]] = {}
    for asset in bundle.assets:
        hashes.setdefault(asset.symbolic_id, set()).add(asset.sha256)
    return [
        f"symbolic id {sym} names {len(found)} different files"
        for sym, found in sorted(hashes.items())
        if len(found) > 1
    ]


def expected_document(bundle: Bundle, maps: IdMaps, bt_number: str) -> dict[str, Any]:
    """The bundle document as the target should hold it after a faithful load."""
    doc = remap(copy.deepcopy(bundle.document), maps)
    doc["project"]["bt_number"] = bt_number
    tables = doc["tables"]
    for table, default_id in (
        ("project_frames", APERTURE_DEFAULT_FRAME_ID),
        ("project_glazings", APERTURE_DEFAULT_GLAZING_ID),
    ):
        # The loader's temporary window type seeds the built-in default rows before any pick, and a
        # pick of the default reuses that row, so the server keeps it first.
        tables[table].sort(
            key=lambda row, d=default_id: (row.get("catalog_origin") or {}).get("catalog_record_id") != d
        )
    return doc


def leftover_symbolic(value: Any) -> list[str]:
    return sorted(set(symbolic_references(value)))


__all__ = [
    "AssetEntry",
    "ambiguous_symbolic_ids",
    "Bundle",
    "BundleError",
    "IdMaps",
    "asset_plan",
    "builtin_option_keys",
    "custom_option_prefix",
    "expected_document",
    "file_matches",
    "leftover_symbolic",
    "load_bundle",
    "missing_references",
    "model_files",
    "remap",
    "row_tables",
    "symbolic_references",
    "table_envelope",
    "table_options",
    "verify_files",
    "weather_files",
]
