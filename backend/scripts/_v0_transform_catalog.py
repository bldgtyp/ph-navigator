"""Catalog resolution: V0 catalog rows → PH-Navigator catalog rows, by exact name.

V0 keys materials, frames and glazings by Airtable record id; the target
catalog derives its ids from the row name and stores no legacy id, so the only
join is the name. Matching is exact against active rows. An explicit alias in
the per-project override is the only other way to match: nothing is ever
fuzzy-matched silently. Near names are offered for misses so the owner can
answer "alias to X" or "add to catalog".
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Literal, cast

from features.project_document.document import CatalogOrigin
from scripts._v0_transform_models import CatalogAliases, CatalogEntry, ValueDiff

Family = Literal["materials", "frame_types", "glazing_types"]
FAMILIES: tuple[Family, ...] = ("materials", "frame_types", "glazing_types")


def load_catalog(catalog_dir: Path, family: Family) -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], json.loads((catalog_dir / f"{family}.json").read_text()))


def _fmt(value: object) -> str:
    return "n/a" if value is None else str(value)


class CatalogResolver:
    def __init__(
        self,
        catalogs: Mapping[Family, list[dict[str, Any]]],
        aliases: CatalogAliases,
        synced_at: datetime,
    ) -> None:
        self._active: dict[Family, dict[str, list[dict[str, Any]]]] = {}
        for family, rows in catalogs.items():
            by_name: dict[str, list[dict[str, Any]]] = {}
            for row in rows:
                if row.get("deleted_at") is None:
                    by_name.setdefault(str(row["name"]), []).append(row)
            self._active[family] = by_name
        self._aliases = aliases
        self._synced_at = synced_at
        self.entries: list[CatalogEntry] = []

    def closest(self, family: Family, name: str, count: int = 3) -> list[str]:
        scored = sorted(
            (
                (SequenceMatcher(None, name.casefold(), other.casefold()).ratio(), other)
                for other in self._active[family]
            ),
            key=lambda pair: (-pair[0], pair[1]),
        )
        return [other for _, other in scored[:count]]

    def resolve(
        self,
        family: Family,
        v0_id: str,
        v0_name: str,
        v0_values: Mapping[str, object],
    ) -> tuple[dict[str, Any] | None, CatalogEntry]:
        """Return the matched target row (or ``None``) and the report entry for this V0 row."""
        alias = cast(dict[str, str], getattr(self._aliases, family)).get(v0_name)
        lookup = alias or v0_name
        candidates = self._active[family].get(lookup, [])
        if len(candidates) == 1:
            row = candidates[0]
            diffs = [
                ValueDiff(field=key, v0=_fmt(value), target=_fmt(row.get(key)))
                for key, value in sorted(v0_values.items())
                if value is not None and row.get(key) != value
            ]
            entry = CatalogEntry(
                family=family,
                v0_id=v0_id,
                v0_name=v0_name,
                status="alias" if alias else "match",
                target_name=str(row["name"]),
                target_id=str(row["id"]),
                differences=diffs,
            )
        else:
            row = None
            entry = CatalogEntry(family=family, v0_id=v0_id, v0_name=v0_name, status="miss")
            entry.closest = self.closest(family, lookup)
            if len(candidates) > 1:
                entry.closest = [f"ambiguous: {len(candidates)} active rows named {lookup!r}", *entry.closest]
        self.entries.append(entry)
        return row, entry

    def manufacturers(self, family: Family) -> set[str]:
        return {str(r["manufacturer"]) for rows in self._active[family].values() for r in rows if r.get("manufacturer")}

    def origin(self, family: Family, row: Mapping[str, Any]) -> CatalogOrigin:
        return CatalogOrigin(catalog_table=family, catalog_record_id=str(row["id"]), synced_at=self._synced_at)
