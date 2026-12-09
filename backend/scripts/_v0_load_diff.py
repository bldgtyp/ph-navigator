"""Compare the loaded draft with the bundle, and the target's computed values with the report.

``deep_diff`` matches lists of ``{"id": ...}`` rows by id and reports order
separately. The only differences a faithful load may show are the two fields the
server stamps on a picked project frame or glazing.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

# Exact paths, so a difference on any other table's catalog_origin still fails.
ALLOWED = re.compile(
    r"^doc\.tables\.project_(?:frames|glazings)\[[^\]]+\]\.catalog_origin\.(?:synced_at|catalog_schema_version)$"
)
ABSENT = "<absent>"
R_TOLERANCE = 2e-6  # m2K/W; the report and the tool both give R to six places
U_TOLERANCE = 5e-4  # W/m2K; the report gives U to three places (the tool to four)


@dataclass(frozen=True)
class Difference:
    path: str
    expected: Any
    actual: Any

    def as_json(self) -> dict[str, Any]:
        return {"path": self.path, "expected": self.expected, "actual": self.actual}


def _equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
    return a == b


def _is_rows(items: list[Any]) -> bool:
    return bool(items) and all(isinstance(x, dict) and "id" in x for x in items)


def deep_diff(expected: Any, actual: Any, path: str = "doc") -> list[Difference]:
    out: list[Difference] = []
    _diff(expected, actual, path, out)
    return out


def _diff(a: Any, b: Any, path: str, out: list[Difference]) -> None:
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(set(a) | set(b)):
            sub = f"{path}.{key}"
            if key not in a:
                out.append(Difference(sub, ABSENT, b[key]))
            elif key not in b:
                out.append(Difference(sub, a[key], ABSENT))
            else:
                _diff(a[key], b[key], sub, out)
    elif isinstance(a, list) and isinstance(b, list) and (_is_rows(a) or _is_rows(b)) and _is_rows(a + b):
        by_a = {x["id"]: x for x in a}
        by_b = {x["id"]: x for x in b}
        for row_id, row in by_a.items():
            if row_id in by_b:
                _diff(row, by_b[row_id], f"{path}[{row_id}]", out)
            else:
                out.append(Difference(f"{path}[{row_id}]", "<row>", ABSENT))
        for row_id in by_b.keys() - by_a.keys():
            out.append(Difference(f"{path}[{row_id}]", ABSENT, "<row>"))
        if [x["id"] for x in a] != [x["id"] for x in b if x["id"] in by_a]:
            out.append(Difference(f"{path}<order>", [x["id"] for x in a], [x["id"] for x in b]))
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for i, (x, y) in enumerate(zip(a, b, strict=True)):
            _diff(x, y, f"{path}[{i}]", out)
    elif not _equal(a, b):
        out.append(Difference(path, a, b))


def split_allowed(diffs: list[Difference]) -> tuple[list[Difference], list[Difference]]:
    """(allowed, unexpected)."""
    allowed = [d for d in diffs if ALLOWED.match(d.path)]
    return allowed, [d for d in diffs if not ALLOWED.match(d.path)]


def _value_mismatch(want: Any, got: Any, tolerance: float) -> bool:
    """Null on both sides matches (an incomplete row has no value in either); anything non-finite fails."""
    if want is None and got is None:
        return False
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in (want, got)):
        return True
    return abs(got - want) > tolerance


def _check(
    report_rows: list[dict[str, Any]], key: str, actual: list[tuple[str, Any]], tolerance: float, label: str
) -> list[dict[str, Any]]:
    """Mismatches by name. Each name must appear exactly once on each side with its value key present;
    an omitted value is ``ABSENT``, never read as null."""
    expected = [(c["name"], c[key] if key in c else ABSENT) for c in report_rows]
    out: list[dict[str, Any]] = []
    want_by, got_by = dict(expected), dict(actual)
    for name, count in (Counter(n for n, _ in expected) + Counter(n for n, _ in actual)).items():
        if count != 2 or name not in want_by or name not in got_by:
            out.append({"name": name, f"report_{key}": want_by.get(name, ABSENT), label: got_by.get(name, ABSENT)})
        elif _value_mismatch(want_by[name], got_by[name], tolerance):
            out.append({"name": name, f"report_{key}": want_by[name], label: got_by[name]})
    return sorted(out, key=lambda m: str(m["name"]))


def check_assemblies(report: dict[str, Any], r_by_name: list[tuple[str, Any]]) -> list[dict[str, Any]]:
    """Mismatches between the target's R (construction, no films) and the report's ``new_r_si``."""
    return _check(report.get("assembly_checks", []), "new_r_si", r_by_name, R_TOLERANCE, "target_r")


def check_apertures(report: dict[str, Any], u_by_name: list[tuple[str, Any]]) -> list[dict[str, Any]]:
    """Mismatches between the target's window U-value and the report's ``new_u``."""
    return _check(report.get("aperture_checks", []), "new_u", u_by_name, U_TOLERANCE, "target_u")


def table_counts(document: dict[str, Any]) -> dict[str, int]:
    """Row count per table (row lists anywhere under ``tables``), for a count comparison."""
    counts: dict[str, int] = {}

    def walk(node: Any, path: str) -> None:
        if isinstance(node, list):
            counts[path] = len(node)
        elif isinstance(node, dict):
            for key, value in node.items():
                if key not in ("field_defs",):
                    walk(value, f"{path}.{key}" if path else key)

    walk(document.get("tables", {}), "")
    return {k: v for k, v in counts.items() if not k.endswith("_enabled")}


def short(value: Any, limit: int = 200) -> Any:
    text = json.dumps(value, default=str)
    return value if len(text) <= limit else text[:limit] + "..."


__all__ = [
    "ABSENT",
    "ALLOWED",
    "Difference",
    "R_TOLERANCE",
    "U_TOLERANCE",
    "check_apertures",
    "check_assemblies",
    "deep_diff",
    "short",
    "split_allowed",
    "table_counts",
]
