"""Parse the legacy V0 Postgres dump into typed rows without restoring it.

The V0 migration snapshot reads V0's relational rows only from a verified
``pg_dump`` custom-format file, never from the live database. No Postgres is
needed: ``pg_restore --data-only -f -`` turns the dump into plain ``COPY``
text, which this module decodes against a declared table spec.

The spec is declarative on purpose. A V0 schema change shows up as a header
mismatch and stops the run instead of silently shifting columns. Secret
columns (the stored Airtable token, password hashes) are dropped by index
before any decoding, so they never reach a Python object, a snapshot file, an
exception message or a log line.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from scripts._v0_snapshot_files import sha256_file

Row = dict[str, object]
DumpTables = dict[str, list[Row]]


class ColumnKind(Enum):
    TEXT = "text"
    INT = "int"
    FLOAT = "float"
    BOOL = "bool"
    JSON = "json"
    FLOAT_ARRAY = "float_array"
    SECRET = "secret"


class DumpSchemaError(Exception):
    """The dump does not match the declared V0 schema. Messages never carry row data."""


_K = ColumnKind

# Column order must equal the dump's COPY header exactly.
V0_TABLES: dict[str, tuple[tuple[str, ColumnKind], ...]] = {
    "airtable_bases": (("id", _K.TEXT), ("airtable_token", _K.SECRET)),
    "airtable_tables": (("id", _K.INT), ("name", _K.TEXT), ("at_ref", _K.TEXT), ("parent_base_id", _K.TEXT)),
    "alembic_version": (("version_num", _K.TEXT),),
    "aperture_element_frame": (
        ("id", _K.INT),
        ("name", _K.TEXT),
        ("frame_type_id", _K.TEXT),
        ("last_modified", _K.TEXT),
    ),
    "aperture_element_glazing": (
        ("id", _K.INT),
        ("name", _K.TEXT),
        ("glazing_type_id", _K.TEXT),
        ("last_modified", _K.TEXT),
    ),
    "aperture_elements": (
        ("id", _K.INT),
        ("name", _K.TEXT),
        ("row_number", _K.INT),
        ("column_number", _K.INT),
        ("row_span", _K.INT),
        ("col_span", _K.INT),
        ("aperture_id", _K.INT),
        ("glazing_id", _K.INT),
        ("frame_top_id", _K.INT),
        ("frame_right_id", _K.INT),
        ("frame_bottom_id", _K.INT),
        ("frame_left_id", _K.INT),
        ("operation", _K.JSON),
        ("last_modified", _K.TEXT),
    ),
    "aperture_frame_types": (
        ("id", _K.TEXT),
        ("name", _K.TEXT),
        ("width_mm", _K.FLOAT),
        ("u_value_w_m2k", _K.FLOAT),
        ("psi_g_w_mk", _K.FLOAT),
        ("manufacturer", _K.TEXT),
        ("brand", _K.TEXT),
        ("use", _K.TEXT),
        ("operation", _K.TEXT),
        ("location", _K.TEXT),
        ("mull_type", _K.TEXT),
        ("source", _K.TEXT),
        ("datasheet_url", _K.TEXT),
        ("link", _K.TEXT),
        ("comments", _K.TEXT),
        ("last_modified", _K.TEXT),
    ),
    "aperture_glazing_types": (
        ("id", _K.TEXT),
        ("name", _K.TEXT),
        ("u_value_w_m2k", _K.FLOAT),
        ("g_value", _K.FLOAT),
        ("manufacturer", _K.TEXT),
        ("brand", _K.TEXT),
        ("source", _K.TEXT),
        ("datasheet_url", _K.TEXT),
        ("link", _K.TEXT),
        ("comments", _K.TEXT),
        ("last_modified", _K.TEXT),
    ),
    "apertures": (
        ("id", _K.INT),
        ("name", _K.TEXT),
        ("row_heights_mm", _K.FLOAT_ARRAY),
        ("column_widths_mm", _K.FLOAT_ARRAY),
        ("project_id", _K.INT),
        ("last_modified", _K.TEXT),
    ),
    "assemblies": (("id", _K.INT), ("name", _K.TEXT), ("project_id", _K.INT), ("orientation", _K.TEXT)),
    "assembly_layer_segments": (
        ("id", _K.INT),
        ("layer_id", _K.INT),
        ("material_id", _K.TEXT),
        ("order", _K.INT),
        ("width_mm", _K.FLOAT),
        ("steel_stud_spacing_mm", _K.FLOAT),
        ("is_continuous_insulation", _K.BOOL),
        ("specification_status", _K.TEXT),
        ("notes", _K.TEXT),
    ),
    "assembly_layers": (("id", _K.INT), ("order", _K.INT), ("thickness_mm", _K.FLOAT), ("assembly_id", _K.INT)),
    "assembly_materials": (
        ("id", _K.TEXT),
        ("name", _K.TEXT),
        ("category", _K.TEXT),
        ("argb_color", _K.TEXT),
        ("conductivity_w_mk", _K.FLOAT),
        ("emissivity", _K.FLOAT),
        ("density_kg_m3", _K.FLOAT),
        ("specific_heat_j_kgk", _K.FLOAT),
    ),
    "material_datasheets": (
        ("id", _K.INT),
        ("segment_id", _K.INT),
        ("full_size_url", _K.TEXT),
        ("thumbnail_url", _K.TEXT),
        ("content_hash", _K.TEXT),
    ),
    "material_photos": (
        ("id", _K.INT),
        ("segment_id", _K.INT),
        ("full_size_url", _K.TEXT),
        ("thumbnail_url", _K.TEXT),
        ("content_hash", _K.TEXT),
    ),
    "project_manufacturer_filters": (
        ("id", _K.INT),
        ("project_id", _K.INT),
        ("manufacturer", _K.TEXT),
        ("filter_type", _K.TEXT),
        ("is_enabled", _K.BOOL),
    ),
    "project_users": (("project_id", _K.INT), ("user_id", _K.INT)),
    "projects": (
        ("id", _K.INT),
        ("name", _K.TEXT),
        ("bt_number", _K.TEXT),
        ("phius_number", _K.TEXT),
        ("phius_dropbox_url", _K.TEXT),
        ("owner_id", _K.INT),
        ("airtable_base_id", _K.TEXT),
    ),
    "users": (("id", _K.INT), ("username", _K.TEXT), ("email", _K.TEXT), ("hashed_password", _K.SECRET)),
}

SECRET_COLUMNS: frozenset[str] = frozenset(
    name for columns in V0_TABLES.values() for name, kind in columns if kind is ColumnKind.SECRET
)

_COPY_HEADER = re.compile(r"^COPY (?:public\.)?(\w+) \((.*)\) FROM stdin;$")
_SIMPLE_ESCAPES = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}


def decode_copy_field(raw: str) -> str | None:
    """Undo Postgres COPY text escaping; ``\\N`` is SQL NULL."""
    if raw == "\\N":
        return None
    if "\\" not in raw:
        return raw
    out: list[str] = []
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch != "\\" or i + 1 == len(raw):
            out.append(ch)
            i += 1
            continue
        nxt = raw[i + 1]
        if nxt in _SIMPLE_ESCAPES:
            out.append(_SIMPLE_ESCAPES[nxt])
            i += 2
        elif nxt == "x" and (m := re.match(r"[0-9a-fA-F]{1,2}", raw[i + 2 :])):
            out.append(chr(int(m.group(0), 16)))
            i += 2 + len(m.group(0))
        elif m := re.match(r"[0-7]{1,3}", raw[i + 1 :]):
            out.append(chr(int(m.group(0), 8)))
            i += 1 + len(m.group(0))
        else:
            out.append(nxt)
            i += 2
    return "".join(out)


def parse_float_array(text: str) -> list[float | None]:
    """Parse a one-dimensional ``double precision[]`` literal such as ``{914.5,914.5}``."""
    if not (text.startswith("{") and text.endswith("}")):
        raise DumpSchemaError("float array literal is not brace-delimited")
    body = text[1:-1].strip()
    if not body:
        return []
    return [None if item.strip() == "NULL" else float(item) for item in body.split(",")]


def convert_value(text: str | None, kind: ColumnKind) -> object:
    if text is None:
        return None
    if kind is ColumnKind.TEXT:
        return text
    if kind is ColumnKind.INT:
        return int(text)
    if kind is ColumnKind.FLOAT:
        return float(text)
    if kind is ColumnKind.BOOL:
        if text not in ("t", "f"):
            raise DumpSchemaError("boolean column holds a value other than t/f")
        return text == "t"
    if kind is ColumnKind.JSON:
        return json.loads(text)
    if kind is ColumnKind.FLOAT_ARRAY:
        return parse_float_array(text)
    raise DumpSchemaError(f"column kind {kind.value} is not decodable")


def _header_columns(spec: str) -> list[str]:
    return [name.strip().strip('"') for name in spec.split(",")]


def parse_copy_stream(lines: Iterable[str]) -> DumpTables:
    """Decode every ``COPY ... FROM stdin`` block in ``pg_restore`` output."""
    tables: DumpTables = {}
    current: str | None = None
    columns: tuple[tuple[str, ColumnKind], ...] = ()
    for raw_line in lines:
        line = raw_line.rstrip("\n")
        if current is None:
            if match := _COPY_HEADER.match(line):
                current = match.group(1)
                if current not in V0_TABLES:
                    raise DumpSchemaError(f"dump holds undeclared table {current!r}")
                columns = V0_TABLES[current]
                if _header_columns(match.group(2)) != [name for name, _ in columns]:
                    raise DumpSchemaError(f"COPY header for {current!r} does not match the declared columns")
                tables[current] = []
            continue
        if line == "\\.":
            current = None
            continue
        fields = line.split("\t")
        if len(fields) != len(columns):
            raise DumpSchemaError(f"row in {current!r} has {len(fields)} fields, expected {len(columns)}")
        row: Row = {}
        for (name, kind), raw in zip(columns, fields, strict=True):
            if kind is ColumnKind.SECRET:
                continue
            row[name] = convert_value(decode_copy_field(raw), kind)
        tables[current].append(row)
    if current is not None:
        raise DumpSchemaError(f"COPY block for {current!r} is not terminated")
    missing = sorted(set(V0_TABLES) - set(tables))
    if missing:
        raise DumpSchemaError(f"dump is missing declared tables: {', '.join(missing)}")
    return tables


def load_dump(pg_restore: Path, dump_path: Path) -> DumpTables:
    """Stream ``pg_restore`` COPY text through a pipe; nothing touches disk."""
    with subprocess.Popen(
        [str(pg_restore), "--data-only", "-f", "-", str(dump_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    ) as proc:
        assert proc.stdout is not None
        tables = parse_copy_stream(proc.stdout)
        stderr = proc.stderr.read() if proc.stderr else ""
    if proc.returncode != 0:
        raise DumpSchemaError(f"pg_restore exited {proc.returncode}: {stderr.strip()[:200]}")
    return tables


@dataclass(frozen=True)
class DumpIdentity:
    filename: str
    sha256: str
    alembic_version: str | None


def dump_identity(dump_path: Path, tables: DumpTables) -> DumpIdentity:
    versions = tables.get("alembic_version", [])
    version = versions[0].get("version_num") if versions else None
    return DumpIdentity(dump_path.name, sha256_file(dump_path), version if isinstance(version, str) else None)
