"""Config, map-file and report models for the V0 migration transform.

The engine holds no column names: every Airtable column → target field
decision, unit factor and option mapping comes from a map file (private, under
``working/legacy-v0-migration/maps/``) plus an optional per-project override.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TransformConfig(_Strict):
    snapshot_root: Path
    catalog_dir: Path
    inherited_rows: Path
    maps_dir: Path
    bundles_dir: Path


# ---------------------------------------------------------------- map file


class Conversion(_Strict):
    """``si = (value + offset_before) * factor``."""

    factor: float = 1.0
    offset_before: float = 0.0
    note: str | None = None


class CustomUnits(_Strict):
    """Units config for a custom number field created from a unit-tagged column (stored SI)."""

    unit_type: str
    si_unit: str
    ip_unit: str
    precision_si: int = 2
    precision_ip: int = 2


class UnitToken(_Strict):
    """Conversions out of one Airtable unit token (``[FT2]``), keyed by target SI unit."""

    to: dict[str, Conversion]
    custom: CustomUnits | None = None


class ColumnSpec(_Strict):
    """How one Airtable column maps. ``unit`` names the unit token when the column name has none."""

    field: str | list[str] | None = None
    unit: str | None = None
    ask: str | None = None
    options: dict[str, str | None] | Literal["from_source"] | None = None
    conversion: Conversion | None = None
    promote: bool = False
    equivalent: str | None = None
    custom_type: str | None = None
    drop: str | None = None


class SourceMatch(_Strict):
    table_key: str | None = None
    table_name: str | None = None

    def matches(self, table_name: str, table_key: str | None) -> bool:
        """A snapshot table matches by its V0 table key or by its Airtable name."""
        by_key = self.table_key is not None and self.table_key == table_key
        return by_key or (self.table_name is not None and self.table_name == table_name)


class DeriveLink(_Strict):
    """Fill ``field`` by walking reverse foreign keys, then reading ``take`` on the rows reached.

    ``hops`` is a list of ``[target_table, fk_field]``: each hop keeps the rows of
    ``target_table`` whose ``fk_field`` points at a row reached so far. The field
    is set only when the rows reached carry exactly one distinct ``take`` value.
    """

    field: str
    hops: list[tuple[str, str]]
    take: str


class SetField(_Strict):
    """Set ``field`` to ``value`` on rows where any of ``if_any`` holds a value and ``field`` is still empty."""

    field: str
    value: str
    if_any: list[str]


class TableOptions(_Strict):
    """Row rules. Each fills only empty fields, so the first rule listed wins; a project's
    override rules run before the default map's, and cannot switch a default rule off
    (replace the whole table map through ``MapOverride.tables`` for that)."""

    derive_links: list[DeriveLink] = Field(default_factory=list)
    set_fields: list[SetField] = Field(default_factory=list)


class TableMap(_Strict):
    source: SourceMatch
    target: str
    columns: dict[str, ColumnSpec] = Field(default_factory=dict)
    options: TableOptions = Field(default_factory=TableOptions)


class SupersededRule(_Strict):
    source: SourceMatch
    when_v0_has: Literal["apertures", "assemblies"]


class NotMigratedRule(_Strict):
    source: SourceMatch
    reason: str


class ConfigTableMap(_Strict):
    source: SourceMatch
    key_column: str
    value_column: str
    section_column: str
    notes_column: str | None = None
    status_section: str
    project_section: str
    step_prefix: str
    current_step_key: str | None = None
    completion_date_prefix: str | None = None
    project_fields: dict[str, str] = Field(default_factory=dict)
    link_fields: dict[str, str] = Field(default_factory=dict)


class HbjsonTableMap(_Strict):
    source: SourceMatch
    display_name_column: str
    model_column: str
    epw_column: str | None = None
    date_column: str | None = None


class ValueColumn(_Strict):
    """One source column for a value and its factor to the target unit (``target = value * factor``)."""

    column: str
    factor: float = 1.0


class OperationSpec(_Strict):
    """A target window operation for one Airtable operation label (``null`` in the map means fixed)."""

    type: Literal["swing", "slide"]
    directions: list[Literal["left", "right", "up", "down"]] = Field(default_factory=list)


class WindowUnitsMap(_Strict):
    """Columns of the Airtable window tables, for projects whose V0 holds no window types.

    Lists of columns are alternates across bases: the first one holding a value wins.
    ``group_pattern`` is a regular expression on the unit name with a ``type``
    group (the window type a unit belongs to) and optional ``column`` and ``row``
    groups (1-based grid position; empty means 1). ``first_row`` says whether row
    1 is the top or the bottom row of a window.
    """

    units: SourceMatch
    frames: SourceMatch
    glazings: SourceMatch
    unit_name: str
    group_pattern: str = r"^(?P<type>.+)$"
    first_row: Literal["top", "bottom"] = "bottom"
    width_mm: list[ValueColumn] = Field(default_factory=list)
    height_mm: list[ValueColumn] = Field(default_factory=list)
    sides: dict[Literal["top", "right", "bottom", "left"], list[str]] = Field(default_factory=dict)
    glazing: list[str] = Field(default_factory=list)
    operation: list[str] = Field(default_factory=list)
    operations: dict[str, OperationSpec | None] = Field(default_factory=dict)
    install_columns: list[str] = Field(default_factory=list)
    frame_name: str
    frame_manufacturer: list[str] = Field(default_factory=list)
    frame_width_mm: list[ValueColumn] = Field(default_factory=list)
    frame_u_value: list[ValueColumn] = Field(default_factory=list)
    frame_psi_g: list[ValueColumn] = Field(default_factory=list)
    glazing_name: str
    glazing_manufacturer: list[str] = Field(default_factory=list)
    glazing_u_value: list[ValueColumn] = Field(default_factory=list)
    glazing_g_value: list[ValueColumn] = Field(default_factory=list)


class AssemblyRules(_Strict):
    type_by_name_prefix: dict[str, str] = Field(default_factory=dict)
    default_type: str = "other"
    exterior_condition: str = "outdoor_air"
    specification_status: dict[str, str] = Field(default_factory=dict)
    status_precedence: list[str] = Field(default_factory=lambda: ["needed", "question", "complete", "na"])
    # A material whose specification status is one of these, and which has no
    # datasheet file, gets datasheet_status "na" + datasheet_not_required (the
    # target's own "not required" combination, as on the seeded apit_default row).
    datasheet_not_required_for: list[str] = Field(default_factory=lambda: ["na"])


class MapFile(_Strict):
    map_version: int = 1
    units: dict[str, UnitToken] = Field(default_factory=dict)
    checkbox_labels: dict[str, str] = Field(default_factory=lambda: {"true": "Yes"})
    assemblies: AssemblyRules = Field(default_factory=AssemblyRules)
    tables: list[TableMap] = Field(default_factory=list)
    superseded: list[SupersededRule] = Field(default_factory=list)
    not_migrated: list[NotMigratedRule] = Field(default_factory=list)
    config_table: ConfigTableMap | None = None
    hbjson_table: HbjsonTableMap | None = None
    window_units: WindowUnitsMap | None = None
    # Standing answers: decision key → the answer every project gets unless its
    # override answers the same key (MapOverride.confirmed wins).
    confirmed: dict[str, str] = Field(default_factory=dict)


class CatalogAliases(_Strict):
    materials: dict[str, str] = Field(default_factory=dict)
    frame_types: dict[str, str] = Field(default_factory=dict)
    glazing_types: dict[str, str] = Field(default_factory=dict)


class ProjectOverride(_Strict):
    name: str | None = None
    client: str | None = None
    phius_number: str | None = None
    phius_dropbox_url: str | None = None


class AssemblyOverride(_Strict):
    type: str | None = None
    exterior_condition: str | None = None


class MapOverride(_Strict):
    """Per-project additions: extra columns, record exclusions, catalog aliases, metadata picks."""

    exclude_records: dict[str, str] = Field(default_factory=dict)
    catalog_aliases: CatalogAliases = Field(default_factory=CatalogAliases)
    columns: dict[str, dict[str, ColumnSpec]] = Field(default_factory=dict)
    tables: list[TableMap] = Field(default_factory=list)
    project: ProjectOverride = Field(default_factory=ProjectOverride)
    assemblies: dict[str, AssemblyOverride] = Field(default_factory=dict)
    # Decision key → what the owner answered. A decision whose key is here moves
    # from "Decisions needed" to "Decisions applied" with this text.
    confirmed: dict[str, str] = Field(default_factory=dict)
    table_options: dict[str, TableOptions] = Field(default_factory=dict)
    # Row 1 of an Airtable window type is its top or bottom row (overrides MapFile.window_units.first_row).
    window_units_first_row: Literal["top", "bottom"] | None = None


# ---------------------------------------------------------------- report


class AppliedDecision(_Strict):
    topic: str
    question: str
    applied: str
    items: list[str] = Field(default_factory=list)


class Decision(_Strict):
    key: str = ""
    topic: str
    question: str
    detail: str = ""
    items: list[str] = Field(default_factory=list)


class Exclusion(_Strict):
    source_id: str
    reason: str


class TableTotal(_Strict):
    source: str
    target: str
    records_in: int
    rows_out: int
    excluded: list[Exclusion] = Field(default_factory=list)


class AssemblyCheck(_Strict):
    name: str
    v0_r_si: float | None
    new_r_si: float | None
    abs_diff: float | None
    pct_diff: float | None
    flagged: bool
    new_r_with_films_si: float | None
    new_r_with_v0_conductivity_si: float | None
    steel_stud: bool
    outside_v0: str
    outside_new: str
    inside_v0: str
    inside_new: str
    note: str = ""


class ApertureCheck(_Strict):
    name: str
    v0_u: float | None
    new_u: float | None
    abs_diff: float | None
    pct_diff: float | None
    flagged: bool
    note: str = ""


class ValueDiff(_Strict):
    field: str
    v0: str
    target: str


class CatalogEntry(_Strict):
    family: str
    v0_id: str
    v0_name: str
    status: Literal["match", "alias", "miss"]
    target_name: str | None = None
    target_id: str | None = None
    differences: list[ValueDiff] = Field(default_factory=list)
    closest: list[str] = Field(default_factory=list)
    used_by: int = 0


class ColumnReport(_Strict):
    table: str
    column: str
    airtable_type: str
    disposition: str
    target: str = ""
    conversion: str = ""
    non_empty: int = 0
    samples: list[str] = Field(default_factory=list)


class UnresolvedLink(_Strict):
    record_id: str
    linked_id: str
    reason: str


class LinkReport(_Strict):
    table: str
    column: str
    target_field: str
    resolved: int = 0
    unresolved: list[UnresolvedLink] = Field(default_factory=list)
    note: str = ""


class FileIssue(_Strict):
    file: str
    sha256: str
    reason: str
    links: list[str]


class FileSummary(_Strict):
    distinct_files: int = 0
    total_bytes: int = 0
    references: int = 0
    duplicates_collapsed: int = 0
    attached: int = 0
    issues: list[FileIssue] = Field(default_factory=list)


class InheritedRow(_Strict):
    record_id: str
    label: str
    identical_in: list[str]
    excluded: bool


class InheritedTable(_Strict):
    table: str
    rows: list[InheritedRow] = Field(default_factory=list)


class NotMigrated(_Strict):
    source: str
    records: int
    reason: str


class Report(_Strict):
    bt_number: str
    snapshot_extracted_at: str
    document_valid: bool = False
    document_bytes: int = 0
    decisions: list[Decision] = Field(default_factory=list)
    applied: list[AppliedDecision] = Field(default_factory=list)
    confirmed: dict[str, str] = Field(default_factory=dict, exclude=True)
    standing: dict[str, str] = Field(default_factory=dict, exclude=True)
    totals: list[TableTotal] = Field(default_factory=list)
    assembly_checks: list[AssemblyCheck] = Field(default_factory=list)
    aperture_checks: list[ApertureCheck] = Field(default_factory=list)
    check_notes: list[str] = Field(default_factory=list)
    catalog: list[CatalogEntry] = Field(default_factory=list)
    columns: list[ColumnReport] = Field(default_factory=list)
    links: list[LinkReport] = Field(default_factory=list)
    files: FileSummary = Field(default_factory=FileSummary)
    inherited: list[InheritedTable] = Field(default_factory=list)
    not_migrated: list[NotMigrated] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    def decide(
        self, topic: str, question: str, detail: str = "", items: list[str] | None = None, key: str = ""
    ) -> None:
        """Raise a decision, or record it as applied when the override or the default map answers its key."""
        key = key or topic
        for answers, source in ((self.confirmed, "map-override.json"), (self.standing, "default-map.json")):
            if key in answers:
                self.apply(topic, question, f"{answers[key]} ({source}: confirmed[{key!r}])", items)
                return
        self.decisions.append(Decision(key=key, topic=topic, question=question, detail=detail, items=items or []))

    def apply(self, topic: str, question: str, applied: str, items: list[str] | None = None) -> None:
        self.applied.append(AppliedDecision(topic=topic, question=question, applied=applied, items=items or []))

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def totals_exclusion(self, target: str, exclusion: Exclusion) -> None:
        """Record a row dropped by document validation against its table's totals line."""
        for total in self.totals:
            if total.target == target or total.target.startswith(f"{target} "):
                total.excluded.append(exclusion)
                total.rows_out -= 1
                return
        self.totals.append(
            TableTotal(source="document validation", target=target, records_in=0, rows_out=0, excluded=[exclusion])
        )
