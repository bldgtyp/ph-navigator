"""Select one V0 project's rows out of the parsed dump.

V0 keys everything off ``projects.id``: assemblies and apertures hang off the
project, layers/segments/elements hang off those, and the catalog rows
(materials, frame types, glazing types) are shared and only *referenced*.
The snapshot keeps the project's owned rows plus exactly the catalog rows it
references, because the later transform must resolve V0 catalog ids without
reading V0 again.

``OWNED_TABLES`` are the tables whose rows belong to exactly one project.
Summing their per-project counts over every project must equal the dump
total; any difference is an orphan or a shared row and is reported, which is
what makes the per-project count check non-circular.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from scripts._v0_dump import DumpTables, Row

OWNED_TABLES: tuple[str, ...] = (
    "projects",
    "project_users",
    "project_manufacturer_filters",
    "airtable_bases",
    "airtable_tables",
    "assemblies",
    "assembly_layers",
    "assembly_layer_segments",
    "material_datasheets",
    "material_photos",
    "apertures",
    "aperture_elements",
    "aperture_element_frame",
    "aperture_element_glazing",
)
REFERENCED_TABLES: tuple[str, ...] = ("users", "assembly_materials", "aperture_frame_types", "aperture_glazing_types")
SNAPSHOT_TABLES: tuple[str, ...] = OWNED_TABLES + REFERENCED_TABLES

_ELEMENT_FRAME_FKS = ("frame_top_id", "frame_right_id", "frame_bottom_id", "frame_left_id")


@dataclass(frozen=True)
class V0Project:
    id: int
    bt_number: str
    owner_id: int
    airtable_base_id: str | None


def list_projects(tables: DumpTables) -> list[V0Project]:
    projects: list[V0Project] = []
    for row in tables["projects"]:
        pid, bt, owner, base = row["id"], row["bt_number"], row["owner_id"], row["airtable_base_id"]
        assert isinstance(pid, int) and isinstance(bt, str) and isinstance(owner, int)
        projects.append(V0Project(pid, bt, owner, base if isinstance(base, str) else None))
    return sorted(projects, key=lambda p: p.bt_number)


def _where_in(rows: Iterable[Row], column: str, values: set[object]) -> list[Row]:
    return [row for row in rows if row.get(column) in values]


def _ids(rows: Iterable[Row], column: str = "id") -> set[object]:
    return {row[column] for row in rows if row.get(column) is not None}


def select_project_rows(tables: DumpTables, project: V0Project) -> dict[str, list[Row]]:
    """Return every snapshot table's rows for one project, keyed by V0 table name."""
    projects = _where_in(tables["projects"], "id", {project.id})
    base_ids: set[object] = {project.airtable_base_id} if project.airtable_base_id else set()
    assemblies = _where_in(tables["assemblies"], "project_id", {project.id})
    layers = _where_in(tables["assembly_layers"], "assembly_id", _ids(assemblies))
    segments = _where_in(tables["assembly_layer_segments"], "layer_id", _ids(layers))
    segment_ids = _ids(segments)
    apertures = _where_in(tables["apertures"], "project_id", {project.id})
    elements = _where_in(tables["aperture_elements"], "aperture_id", _ids(apertures))
    frame_ids: set[object] = set()
    for fk in _ELEMENT_FRAME_FKS:
        frame_ids |= _ids(elements, fk)
    element_frames = _where_in(tables["aperture_element_frame"], "id", frame_ids)
    element_glazings = _where_in(tables["aperture_element_glazing"], "id", _ids(elements, "glazing_id"))
    return {
        "projects": projects,
        "project_users": _where_in(tables["project_users"], "project_id", {project.id}),
        "project_manufacturer_filters": _where_in(tables["project_manufacturer_filters"], "project_id", {project.id}),
        "airtable_bases": _where_in(tables["airtable_bases"], "id", base_ids),
        "airtable_tables": _where_in(tables["airtable_tables"], "parent_base_id", base_ids),
        "assemblies": assemblies,
        "assembly_layers": layers,
        "assembly_layer_segments": segments,
        "material_datasheets": _where_in(tables["material_datasheets"], "segment_id", segment_ids),
        "material_photos": _where_in(tables["material_photos"], "segment_id", segment_ids),
        "apertures": apertures,
        "aperture_elements": elements,
        "aperture_element_frame": element_frames,
        "aperture_element_glazing": element_glazings,
        "users": _where_in(tables["users"], "id", {project.owner_id}),
        "assembly_materials": _where_in(tables["assembly_materials"], "id", _ids(segments, "material_id")),
        "aperture_frame_types": _where_in(tables["aperture_frame_types"], "id", _ids(element_frames, "frame_type_id")),
        "aperture_glazing_types": _where_in(
            tables["aperture_glazing_types"], "id", _ids(element_glazings, "glazing_type_id")
        ),
    }


@dataclass(frozen=True)
class OwnedTotalCheck:
    table: str
    dump_total: int
    sum_over_projects: int

    @property
    def matches(self) -> bool:
        return self.dump_total == self.sum_over_projects


def owned_total_checks(tables: DumpTables, per_project: Iterable[dict[str, list[Row]]]) -> list[OwnedTotalCheck]:
    """Compare per-project owned-row counts, summed over all projects, with the dump totals.

    A shortfall means orphan rows no project reaches; an excess means a row
    reached from two projects (for example a shared Airtable base).
    """
    sums = dict.fromkeys(OWNED_TABLES, 0)
    for rows in per_project:
        for table in OWNED_TABLES:
            sums[table] += len(rows[table])
    return [OwnedTotalCheck(table, len(tables[table]), sums[table]) for table in OWNED_TABLES]
