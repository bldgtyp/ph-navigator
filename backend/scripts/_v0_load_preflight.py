"""Preflight for the V0 loader: every check runs before the first write.

The project number must be free, every catalog row the bundle picks must
resolve by exact name in the target environment's catalog (catalog ids differ
between environments), and every file to upload must match its manifest. Any
failure stops the load with the full list.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from scripts._v0_load_bundle import (
    Bundle,
    BundleError,
    ambiguous_symbolic_ids,
    missing_references,
    row_tables,
    verify_files,
    weather_files,
)
from scripts._v0_load_client import Phn
from scripts._v0_load_envelope import membrane_materials, oversized_assemblies, split_membrane_layers

# Bundle table -> (catalog family label, MCP catalog read tool)
CATALOG_SOURCES: tuple[tuple[str, str, str], ...] = (
    ("project_materials", "materials", "search_catalog_materials"),
    ("project_frames", "frame types", "list_catalog_frame_types"),
    ("project_glazings", "glazing types", "list_catalog_glazing_types"),
)
CATALOG_LIMIT = 500


@dataclass
class Preflight:
    catalog_map: dict[str, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


def resolve_by_name(
    family: str, name: str, bundle_id: str, hits: list[dict[str, Any]], truncated: bool
) -> tuple[str | None, str | None]:
    """(target id, problem). Exact name only; with several exact hits, the one carrying the bundle's id wins.

    A truncated search is conclusive only when it shows the bundle's own id: a row past the cap
    could carry that id or make the name ambiguous.
    """
    exact = [h for h in hits if h.get("name") == name]
    own = [h for h in exact if h.get("id") == bundle_id]
    if own:
        return own[0]["id"], None
    if truncated:
        return None, f"{family}: search for {name!r} was truncated; cannot resolve it safely"
    if len(exact) == 1:
        return exact[0]["id"], None
    if not exact:
        return None, f"{family}: no catalog row named {name!r}"
    return None, f"{family}: {len(exact)} catalog rows named {name!r}, none with the bundle's id"


def shared_picks(rows: list[dict[str, Any]], catalog_map: dict[str, str], family: str) -> list[str]:
    """Distinct bundle rows that resolve to one target catalog row: the server would merge them into one pick."""
    by_target: dict[str, list[str]] = {}
    for row in rows:
        origin = row.get("catalog_origin") or {}
        target = catalog_map.get(origin.get("catalog_record_id", ""))
        if target:
            by_target.setdefault(target, []).append(row["id"])
    return [
        f"{family}: rows {sorted(ids)} resolve to one catalog row {target}; a pick would merge them"
        for target, ids in by_target.items()
        if len(ids) > 1
    ]


def number_problem(bt_number: str, listing: dict[str, Any], own_project: str | None = None) -> str | None:
    """Best effort: the listing shows only projects the token can reach. ``create_project`` is the hard guard.

    ``own_project`` is the project a resumed load is finishing: it holds the number by right.
    """
    for project in listing.get("projects", []):
        if str(project.get("bt_number")) == bt_number and project.get("id") != own_project:
            return f"project number {bt_number!r} is already in use (project {project.get('id')})"
    return None


async def run_preflight(phn: Phn, bundle: Bundle, bt_number: str, own_project: str | None = None) -> Preflight:
    result = Preflight()
    if problem := number_problem(bt_number, await phn.call("list_projects", {}), own_project):
        result.problems.append(problem)
    tables = bundle.document["tables"]
    for table, family, tool in CATALOG_SOURCES:
        seen: set[str] = set()
        for row in tables.get(table, []):
            origin = row.get("catalog_origin")
            if not origin:
                if table != "project_materials":  # a pick needs a catalog row (decision D-8)
                    result.problems.append(f"{family}: {row['name']!r} has no catalog origin; add a catalog row first")
                continue
            if origin["catalog_record_id"] in seen:
                continue
            seen.add(origin["catalog_record_id"])
            res = await phn.call(tool, {"query": row["name"], "limit": CATALOG_LIMIT})
            target, problem = resolve_by_name(
                family, row["name"], origin["catalog_record_id"], res.get("items", []), bool(res.get("truncated"))
            )
            if target:
                result.catalog_map[origin["catalog_record_id"]] = target
            if problem:
                result.problems.append(problem)
    for table, family, _ in CATALOG_SOURCES[1:]:
        result.problems.extend(shared_picks(tables.get(table, []), result.catalog_map, family))
    result.problems.extend(f"asset referenced but absent from the manifest: {m}" for m in missing_references(bundle))
    result.problems.extend(verify_files(bundle.assets, bundle.snapshot_root))
    result.problems.extend(ambiguous_symbolic_ids(bundle))
    membranes = membrane_materials(tables.get("project_materials", []))
    result.problems.extend(oversized_assemblies(tables.get("assemblies", []), membranes))
    result.problems.extend(split_membrane_layers(tables.get("assemblies", []), membranes))
    if len(weather := weather_files(bundle)) > 1:
        result.problems.append(
            f"{len(weather)} weather files on the loaded model entry {weather}; the project holds one"
        )
    try:
        row_tables(bundle.document)
    except BundleError as exc:
        result.problems.append(str(exc))
    return result


__all__ = ["CATALOG_SOURCES", "Preflight", "number_problem", "resolve_by_name", "run_preflight", "shared_picks"]
