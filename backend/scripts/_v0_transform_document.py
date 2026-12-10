"""Whole-document validation with per-row exclusion.

``ProjectDocumentV1.model_validate`` is all-or-nothing and stops at the first
cross-table problem. Row models are validated one by one before this point;
anything that only fails at document level (an option id, a missing link
target, a duplicate) is pinned to the row id the error names, that row is
removed and every link to it cleared, and validation runs again. The run only
fails when an error names no row, which means the engine or the map is wrong.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterator
from typing import Any, cast

from pydantic import ValidationError

from features.project_document.document import ProjectDocumentV1
from scripts._v0_transform_models import Exclusion, Report

MAX_ROUNDS = 500
_ID_TOKEN = re.compile(r"\b[a-z]+_[A-Za-z0-9_-]+")


class DocumentBuildError(Exception):
    """A document-level validation error that names no row: an engine or map problem."""


def _row_lists(doc: dict[str, Any]) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    tables = doc["tables"]
    for name in ("assemblies", "project_materials", "project_glazings", "project_frames", "apertures"):
        yield name, tables[name]
    for name in ("aperture_install_types", "rooms", "space_types", "thermal_bridges"):
        yield name, tables[name]["rows"]
    equipment = tables["equipment"]
    for name in ("appliances", "electric_heaters", "fans", "hot_water_heaters", "hot_water_tanks", "pumps"):
        yield name, equipment[name]["rows"]
    yield "ventilators", equipment["ervs"]["rows"]
    for name in ("outdoor_equip", "indoor_equip", "outdoor_units", "indoor_units"):
        yield f"heat_pumps_{name}", equipment["heat_pumps"][name]["rows"]


def _strip_references(doc: dict[str, Any], removed: str) -> None:
    for _, rows in _row_lists(doc):
        for row in rows:
            for key, links in list(cast(dict[str, list[str]], row.get("custom_links", {})).items()):
                if removed in links:
                    row["custom_links"][key] = [link for link in links if link != removed]
            for key, value in list(row.items()):
                if value == removed and key != "id":
                    row[key] = None
                elif isinstance(value, list) and removed in value and key.endswith("_ids"):
                    row[key] = [v for v in value if v != removed]


def _link_count(doc: dict[str, Any]) -> int:
    return sum(
        len(links) for _, rows in _row_lists(doc) for row in rows for links in row.get("custom_links", {}).values()
    )


def validate_document(raw: dict[str, Any], labels: dict[str, str], report: Report) -> ProjectDocumentV1:
    """Validate, excluding offending rows until the document passes.

    ``labels`` maps every target row id to a human label for the report.
    """
    doc = copy.deepcopy(raw)
    for _ in range(MAX_ROUNDS):
        try:
            validated = ProjectDocumentV1.model_validate(copy.deepcopy(doc))
        except ValidationError as exc:
            message = str(exc)
            known = {row["id"]: name for name, rows in _row_lists(doc) for row in rows}
            hit = next((token for token in _ID_TOKEN.findall(message) if token in known), None)
            if hit is None:
                raise DocumentBuildError(message) from exc
            table = known[hit]
            for name, rows in _row_lists(doc):
                if name == table:
                    rows[:] = [row for row in rows if row["id"] != hit]
            _strip_references(doc, hit)
            reason = " ".join(message.split("\n")[1:3]).strip()[:300]
            report.totals_exclusion(table, Exclusion(source_id=labels.get(hit, hit), reason=reason))
            continue
        stripped = _link_count(doc) - _link_count(validated.model_dump(mode="json"))
        if stripped:
            report.warn(f"Document validation silently dropped {stripped} custom links whose target row is missing.")
        return validated
    raise DocumentBuildError(f"gave up after {MAX_ROUNDS} exclusion rounds")
