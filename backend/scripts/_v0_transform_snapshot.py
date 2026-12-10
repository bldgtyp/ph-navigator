"""Read-only access to one Phase 1 snapshot folder.

The snapshot has two Airtable sources: ``airtable/<TABLE_KEY>.json`` (tables V0
maps, fetched through V0) and ``airtable_direct/tables/<tableId>.json`` (tables
V0 does not map, fetched directly). ``Snapshot`` hides that split: tables are
addressed by Airtable table id and attachments by attachment id, wherever the
bytes landed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any, TypeVar, cast

from pydantic import BaseModel, ConfigDict, Field

COMPUTED_TYPES = frozenset(
    {
        "formula",
        "rollup",
        "multipleLookupValues",
        "lookup",
        "count",
        "autoNumber",
        "createdTime",
        "lastModifiedTime",
        "createdBy",
        "lastModifiedBy",
        "button",
    }
)


class _Loose(BaseModel):
    model_config = ConfigDict(extra="ignore")


class V0Project(_Loose):
    id: int
    name: str
    bt_number: str
    phius_number: str | None = None
    phius_dropbox_url: str | None = None
    owner_id: int | None = None


class V0User(_Loose):
    id: int
    username: str


class V0AirtableTable(_Loose):
    id: int
    name: str
    at_ref: str


class V0Assembly(_Loose):
    id: int
    name: str
    orientation: str


class V0Layer(_Loose):
    id: int
    order: int
    thickness_mm: float
    assembly_id: int


class V0Segment(_Loose):
    id: int
    layer_id: int
    material_id: str | None
    order: int
    width_mm: float
    steel_stud_spacing_mm: float | None = None
    is_continuous_insulation: bool = False
    specification_status: str | None = None
    notes: str | None = None


class V0Material(_Loose):
    id: str
    name: str
    category: str | None = None
    argb_color: str | None = None
    conductivity_w_mk: float | None = None
    emissivity: float | None = None
    density_kg_m3: float | None = None
    specific_heat_j_kgk: float | None = None


class V0Aperture(_Loose):
    id: int
    name: str
    row_heights_mm: list[float]
    column_widths_mm: list[float]


class V0Operation(_Loose):
    type: str
    directions: list[str] = Field(default_factory=list)


class V0Element(_Loose):
    id: int
    name: str
    row_number: int
    column_number: int
    row_span: int
    col_span: int
    aperture_id: int
    glazing_id: int | None = None
    frame_top_id: int | None = None
    frame_right_id: int | None = None
    frame_bottom_id: int | None = None
    frame_left_id: int | None = None
    operation: V0Operation | None = None


class V0ElementFrame(_Loose):
    id: int
    frame_type_id: str | None = None


class V0ElementGlazing(_Loose):
    id: int
    glazing_type_id: str | None = None


class V0FrameType(_Loose):
    id: str
    name: str
    width_mm: float | None = None
    u_value_w_m2k: float | None = None
    psi_g_w_mk: float | None = None
    manufacturer: str | None = None
    brand: str | None = None
    use: str | None = None
    operation: str | None = None
    location: str | None = None
    mull_type: str | None = None
    source: str | None = None
    comments: str | None = None


class V0GlazingType(_Loose):
    id: str
    name: str
    u_value_w_m2k: float | None = None
    g_value: float | None = None
    manufacturer: str | None = None
    brand: str | None = None
    source: str | None = None
    comments: str | None = None


class V0ManufacturerFilter(_Loose):
    id: int
    manufacturer: str
    filter_type: str
    is_enabled: bool


class V0Datasheet(_Loose):
    id: int
    segment_id: int


class V0AssemblyComputed(_Loose):
    r_effective_si: float | None = None
    u_effective_si: float | None = None
    is_valid: bool = True
    warnings: list[str] = Field(default_factory=list)


class V0ApertureComputed(_Loose):
    u_value_w_m2k: float | None = None
    is_valid: bool = True
    warnings: list[str] = Field(default_factory=list)


class AirtableField(_Loose):
    id: str
    name: str
    type: str
    options: dict[str, Any] = Field(default_factory=dict)

    @property
    def is_computed(self) -> bool:
        return self.type in COMPUTED_TYPES

    @property
    def choices(self) -> list[tuple[str, str]]:
        """``(choice_id, label)`` for select fields, in Airtable order."""
        raw = self.options.get("choices") or []
        return [(str(c["id"]), str(c["name"])) for c in raw if isinstance(c, dict)]

    @property
    def linked_table_id(self) -> str | None:
        value = self.options.get("linkedTableId")
        return value if isinstance(value, str) else None

    @property
    def inverse_field_id(self) -> str | None:
        value = self.options.get("inverseLinkFieldId")
        return value if isinstance(value, str) else None

    @property
    def result_type(self) -> str | None:
        result = self.options.get("result")
        return str(result.get("type")) if isinstance(result, dict) and result.get("type") else None


class AirtableTable(_Loose):
    id: str
    name: str
    fields: list[AirtableField]

    def field_by_id(self, field_id: str) -> AirtableField | None:
        return next((f for f in self.fields if f.id == field_id), None)


class AirtableRecord(_Loose):
    id: str
    createdTime: str = ""
    fields: dict[str, Any] = Field(default_factory=dict)


class SnapshotFile(BaseModel):
    """One file on disk inside the snapshot, already hashed by Phase 1."""

    model_config = ConfigDict(extra="forbid")

    source_key: str
    path: str
    original_filename: str
    mime_type: str | None
    size: int
    sha256: str


class BucketFile(SnapshotFile):
    kind: str
    v0_row_id: int
    segment_id: int


def _load(path: Path) -> Any:
    return json.loads(path.read_text())


_ModelT = TypeVar("_ModelT", bound=BaseModel)


def _rows(path: Path, model: type[_ModelT]) -> list[_ModelT]:
    if not path.is_file():
        return []
    return [model.model_validate(row) for row in cast(list[Any], _load(path))]


@dataclass
class Snapshot:
    """Everything the transform reads, loaded once from one snapshot folder."""

    root: Path
    manifest: dict[str, Any]
    project: V0Project
    users: list[V0User]
    v0_tables: list[V0AirtableTable]
    assemblies: list[V0Assembly]
    layers: list[V0Layer]
    segments: list[V0Segment]
    materials: list[V0Material]
    apertures: list[V0Aperture]
    elements: list[V0Element]
    element_frames: list[V0ElementFrame]
    element_glazings: list[V0ElementGlazing]
    frame_types: list[V0FrameType]
    glazing_types: list[V0GlazingType]
    manufacturer_filters: list[V0ManufacturerFilter]
    datasheets: list[V0Datasheet]
    schema: list[AirtableTable]
    attachments: dict[str, SnapshotFile]
    bucket: list[BucketFile]
    _records: dict[str, list[AirtableRecord] | None] = field(default_factory=dict)

    @cached_property
    def table_key_by_id(self) -> dict[str, str]:
        return {t.at_ref: t.name for t in self.v0_tables}

    def table(self, table_id: str) -> AirtableTable | None:
        return next((t for t in self.schema if t.id == table_id), None)

    def records(self, table_id: str) -> list[AirtableRecord] | None:
        """Records of one table from whichever Airtable folder holds it; ``None`` if neither does."""
        if table_id not in self._records:
            key = self.table_key_by_id.get(table_id)
            mapped = self.root / "airtable" / f"{key}.json" if key else None
            direct = self.root / "airtable_direct" / "tables" / f"{table_id}.json"
            source = mapped if mapped is not None and mapped.is_file() else direct if direct.is_file() else None
            self._records[table_id] = (
                None if source is None else [AirtableRecord.model_validate(r) for r in cast(list[Any], _load(source))]
            )
        return self._records[table_id]

    def assembly_computed(self, assembly_id: int) -> V0AssemblyComputed | None:
        path = self.root / "v0_computed" / f"assembly_thermal_resistance_{assembly_id}.json"
        return V0AssemblyComputed.model_validate(_load(path)) if path.is_file() else None

    def aperture_computed(self, aperture_id: int) -> V0ApertureComputed | None:
        path = self.root / "v0_computed" / f"aperture_u_value_{aperture_id}.json"
        return V0ApertureComputed.model_validate(_load(path)) if path.is_file() else None


def _attachment_files(root: Path) -> dict[str, SnapshotFile]:
    files: dict[str, SnapshotFile] = {}
    for folder in ("airtable/attachments", "airtable_direct/attachments"):
        index = root / folder / "index.json"
        if not index.is_file():
            continue
        for attachment_id, entry in sorted(cast(dict[str, dict[str, Any]], _load(index)).items()):
            if attachment_id in files:
                continue
            files[attachment_id] = SnapshotFile(
                source_key=attachment_id,
                path=f"{folder}/{entry['file']}",
                original_filename=str(entry.get("original_filename") or entry["file"]),
                mime_type=entry.get("mime_type"),
                size=int(entry["size"]),
                sha256=str(entry["sha256"]),
            )
    return files


def _bucket_files(root: Path) -> list[BucketFile]:
    index = root / "bucket" / "index.json"
    if not index.is_file():
        return []
    out: list[BucketFile] = []
    for key, entry in sorted(cast(dict[str, dict[str, Any]], _load(index)).items()):
        name = str(entry["file"])
        original = name.split("__", 1)[1] if "__" in name else name
        out.append(
            BucketFile(
                source_key=key,
                path=f"bucket/{name}",
                original_filename=original,
                mime_type="application/pdf" if name.lower().endswith(".pdf") else None,
                size=int(entry["size"]),
                sha256=str(entry["sha256"]),
                kind=str(entry["kind"]),
                v0_row_id=int(entry["v0_row_id"]),
                segment_id=int(entry["segment_id"]),
            )
        )
    return out


def load_snapshot(root: Path) -> Snapshot:
    """Load a snapshot folder. Raises if the folder is not a complete Phase 1 snapshot."""
    v0 = root / "v0"
    projects = _rows(v0 / "projects.json", V0Project)
    if len(projects) != 1:
        raise ValueError(f"{root}: expected exactly one V0 project row, found {len(projects)}")
    schema_path = root / "airtable_direct" / "schema.json"
    schema = (
        [AirtableTable.model_validate(t) for t in cast(dict[str, Any], _load(schema_path))["tables"]]
        if schema_path.is_file()
        else []
    )
    return Snapshot(
        root=root,
        manifest=cast(dict[str, Any], _load(root / "manifest.json")),
        project=projects[0],
        users=_rows(v0 / "users.json", V0User),
        v0_tables=_rows(v0 / "airtable_tables.json", V0AirtableTable),
        assemblies=_rows(v0 / "assemblies.json", V0Assembly),
        layers=_rows(v0 / "assembly_layers.json", V0Layer),
        segments=_rows(v0 / "assembly_layer_segments.json", V0Segment),
        materials=_rows(v0 / "assembly_materials.json", V0Material),
        apertures=_rows(v0 / "apertures.json", V0Aperture),
        elements=_rows(v0 / "aperture_elements.json", V0Element),
        element_frames=_rows(v0 / "aperture_element_frame.json", V0ElementFrame),
        element_glazings=_rows(v0 / "aperture_element_glazing.json", V0ElementGlazing),
        frame_types=_rows(v0 / "aperture_frame_types.json", V0FrameType),
        glazing_types=_rows(v0 / "aperture_glazing_types.json", V0GlazingType),
        manufacturer_filters=_rows(v0 / "project_manufacturer_filters.json", V0ManufacturerFilter),
        datasheets=_rows(v0 / "material_datasheets.json", V0Datasheet),
        schema=schema,
        attachments=_attachment_files(root),
        bucket=_bucket_files(root),
    )
