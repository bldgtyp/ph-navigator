"""Render the mapping report (``report.md``) from the same ``Report`` model as ``report.json``."""

from __future__ import annotations

from collections import defaultdict

from scripts._v0_transform_models import Report

_DECISION_ORDER = (
    "Catalog: frames and glazings",
    "Catalog: materials",
    "Manufacturer filters",
    "Assemblies",
    "Evidence status",
    "Status items",
    "Project metadata",
    "Competing sources",
    "Computed columns",
    "Table fit",
    "Inherited rows",
    "Model files",
    "No home",
)


def _cell(value: object) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.4g}" if abs(value) < 1e5 else f"{value:.0f}"
    return str(value).replace("|", "\\|").replace("\n", " ")


def _table(headers: list[str], rows: list[list[object]]) -> list[str]:
    out = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return out + [""]


def render(report: Report) -> str:
    lines: list[str] = [
        f"# V0 migration mapping report: {report.bt_number}",
        "",
        f"Snapshot taken {report.snapshot_extracted_at}. Document validates: "
        f"{'yes' if report.document_valid else 'NO'}; size {report.document_bytes:,} bytes "
        f"({report.document_bytes / (8 * 1024 * 1024):.1%} of the 8 MiB cap).",
        "",
        "## 1. Decisions needed",
        "",
    ]
    rank = {topic: i for i, topic in enumerate(_DECISION_ORDER)}
    decisions = sorted(report.decisions, key=lambda d: rank.get(d.topic, len(rank)))
    for n, decision in enumerate(decisions, 1):
        lines.append(
            f"{n}. **{decision.topic}.** {decision.question}" + (f" {decision.detail}" if decision.detail else "")
        )
        lines += [f"    - {item}" for item in decision.items]
    lines += ["", "## Decisions applied", ""]
    for decision in report.applied:
        lines.append(f"- **{decision.topic}.** {decision.question} Applied: {decision.applied}.")
        lines += [f"    - {item}" for item in decision.items]
    if not report.applied:
        lines.append("None.")
    lines += ["", "## 2. Totals", ""]
    lines += _table(
        ["Source", "Target", "In", "Out", "Excluded"],
        [
            [t.source, t.target, t.records_in, t.rows_out, "; ".join(f"{e.source_id}: {e.reason}" for e in t.excluded)]
            for t in report.totals
        ],
    )
    lines += ["## 3. Computed-value check", ""]
    within = sum(1 for c in report.assembly_checks if not c.flagged)
    lines.append(
        f"Assemblies within 0.5%: {within} of {len(report.assembly_checks)}. R in m²K/W; V0 is film-free, so "
        "'New R' is the target's film-free construction R. 'New R, V0 k' is the target's calculation with V0's own "
        "material conductivities, which isolates catalog rounding."
    )
    lines.append("")
    lines += _table(
        [
            "Assembly",
            "V0 R",
            "New R",
            "Δ",
            "Δ%",
            "Flag",
            "New R + films",
            "New R, V0 k",
            "Outside V0 / new",
            "Inside V0 / new",
            "Note",
        ],
        [
            [
                c.name,
                c.v0_r_si,
                c.new_r_si,
                c.abs_diff,
                c.pct_diff,
                "⚠" if c.flagged else "",
                c.new_r_with_films_si,
                c.new_r_with_v0_conductivity_si,
                f"{c.outside_v0} / {c.outside_new}",
                f"{c.inside_v0} / {c.inside_new}",
                c.note,
            ]
            for c in report.assembly_checks
        ],
    )
    compared = [c for c in report.aperture_checks if c.v0_u is not None or "built from Airtable" not in c.note]
    within = sum(1 for c in compared if not c.flagged)
    uncompared = len(report.aperture_checks) - len(compared)
    extra = f" {uncompared} built from Airtable have no V0 value to compare." if uncompared else ""
    lines.append(f"Window types within 0.5%: {within} of {len(compared)}.{extra} U in W/m²K, ISO 10077-1.")
    lines.append("")
    lines += _table(
        ["Window type", "V0 U", "New U", "Δ", "Δ%", "Flag", "Note"],
        [
            [
                c.name,
                c.v0_u,
                c.new_u,
                c.abs_diff,
                c.pct_diff,
                "⚠" if c.flagged else "",
                c.note,
            ]
            for c in report.aperture_checks
        ],
    )
    lines += [f"- {note}" for note in report.check_notes] + [""]
    lines += ["## 4. Catalog resolution", ""]
    lines += _table(
        ["Family", "V0 name", "Result", "Target name", "Used by", "V0 vs target values", "Closest names (misses)"],
        [
            [
                c.family,
                c.v0_name,
                c.status,
                c.target_name,
                c.used_by,
                "; ".join(f"{d.field}: {d.v0} → {d.target}" for d in c.differences),
                "; ".join(c.closest),
            ]
            for c in report.catalog
        ],
    )
    lines += ["## 5. Columns", ""]
    by_table: dict[str, list[list[object]]] = defaultdict(list)
    for c in report.columns:
        by_table[c.table].append(
            [c.column, c.airtable_type, c.disposition, c.target, c.conversion, c.non_empty, " · ".join(c.samples)]
        )
    for table, rows in by_table.items():
        lines += [f"### {table}", ""]
        lines += _table(
            ["Column", "Airtable type", "Disposition", "Target", "Conversion", "Non-empty", "Samples"], rows
        )
    lines += ["## 6. Links", ""]
    lines += _table(
        ["Table", "Column", "Target field", "Resolved", "Unresolved", "Note"],
        [[lr.table, lr.column, lr.target_field, lr.resolved, len(lr.unresolved), lr.note] for lr in report.links],
    )
    for lr in report.links:
        for u in lr.unresolved:
            lines.append(f"- {lr.table} «{lr.column}»: {u.record_id} → {u.linked_id}: {u.reason}")
    f = report.files
    lines += [
        "",
        "## 7. Files",
        "",
        f"{f.distinct_files} distinct files, {f.total_bytes:,} bytes, {f.references} references; "
        f"{f.duplicates_collapsed} duplicate references collapsed by SHA-256; {f.attached} attached to a target slot.",
        "",
    ]
    lines += _table(
        ["File", "SHA-256", "Why not attached", "Links"],
        [[i.file, i.sha256[:12], i.reason, "; ".join(i.links)] for i in f.issues],
    )
    lines += ["## 8. Inherited rows", ""]
    for table in report.inherited:
        lines += [f"### {table.table}", ""]
        lines += _table(
            ["Record", "Label", "Identical in", "Excluded"],
            [[r.record_id, r.label, ", ".join(r.identical_in), "yes" if r.excluded else "no"] for r in table.rows],
        )
    if not report.inherited:
        lines += ["None.", ""]
    lines += ["## 9. Not migrated", ""]
    lines += _table(["Source", "Records", "Reason"], [[n.source, n.records, n.reason] for n in report.not_migrated])
    lines += ["## 10. Warnings", ""]
    lines += [f"- {w}" for w in report.warnings] or ["None."]
    return "\n".join(lines).rstrip() + "\n"
