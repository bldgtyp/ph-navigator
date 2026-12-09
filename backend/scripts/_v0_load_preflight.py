"""Preflight for the V0 loader: every check runs before the first write.

The project number must be free, every catalog row the bundle picks must
resolve by exact name in the target environment's catalog (catalog ids differ
between environments), and every file to upload must match its manifest. Any
failure stops the load with the full list.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from scripts._v0_load_bundle import Bundle, asset_plan, verify_files
from scripts._v0_load_client import Phn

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
    """(target id, problem). Exact name only; with several exact hits, the one carrying the bundle's id wins."""
    exact = [h for h in hits if h.get("name") == name]
    if len(exact) > 1:
        exact = [h for h in exact if h.get("id") == bundle_id] or exact
    if len(exact) == 1:
        return exact[0]["id"], None
    if not exact:
        more = " (search truncated)" if truncated else ""
        return None, f"{family}: no catalog row named {name!r}{more}"
    return None, f"{family}: {len(exact)} catalog rows named {name!r}, none with the bundle's id"


def number_problem(bt_number: str, listing: dict[str, Any]) -> str | None:
    """Best effort: the listing shows only projects the token can reach. ``create_project`` is the hard guard."""
    for project in listing.get("projects", []):
        if str(project.get("bt_number")) == bt_number:
            return f"project number {bt_number!r} is already in use (project {project.get('id')})"
    return None


async def run_preflight(phn: Phn, bundle: Bundle, bt_number: str) -> Preflight:
    result = Preflight()
    if problem := number_problem(bt_number, await phn.call("list_projects", {})):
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
    result.problems.extend(verify_files(asset_plan(bundle)))
    return result


__all__ = ["CATALOG_SOURCES", "Preflight", "number_problem", "resolve_by_name", "run_preflight"]
