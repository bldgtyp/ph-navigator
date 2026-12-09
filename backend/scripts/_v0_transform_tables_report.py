"""Report side of the Airtable table mapping: per-column dispositions, link cross-checks, id maps.

Split from ``_v0_transform_tables`` so row building and reporting stay reviewable
on their own.
"""

from __future__ import annotations

from typing import Any, cast

from features.project_document.document import ProjectDocumentV1
from scripts._v0_transform_columns import ColumnPlan, describe, is_empty, short, targets_of
from scripts._v0_transform_ids import custom_field_key
from scripts._v0_transform_models import ColumnReport, Exclusion, Report, TableTotal
from scripts._v0_transform_tables import TablePlan


def check_reverse_links(plans: list[TablePlan], report: Report) -> None:
    """Compare both sides of every stored link pair; report pairs present on one side only."""
    by_table = {p.source.id: p for p in plans}
    for plan in plans:
        for cp in plan.columns:
            if cp.kind != "reverse_link":
                continue
            other = by_table.get(cp.source.linked_table_id or "")
            inverse = other.source.field_by_id(cp.source.inverse_field_id or "") if other else None
            if other is None or inverse is None:
                continue
            here = {(r.id, str(t)) for r in plan.records for t in r.fields.get(cp.source.name) or []}
            there = {(str(t), r.id) for r in other.records for t in r.fields.get(inverse.name) or []}
            only = sorted(here ^ there)
            cp.disposition = f"reverse side of {other.label} «{inverse.name}»; stored there" + (
                f"; {len(only)} pairs appear on one side only" if only else "; both sides agree"
            )
            if only:
                report.warn(
                    f"{plan.label} «{cp.source.name}» and {other.label} «{inverse.name}» "
                    f"disagree on {len(only)} link pairs."
                )


def lookup_disposition(cp: ColumnPlan, plan: TablePlan, by_table: dict[str, TablePlan]) -> str | None:
    """A lookup whose link column is kept preserves its value on the linked row; ``None`` otherwise.

    Rollups and counts aggregate across linked rows, so they never qualify.
    """
    if cp.source.type not in ("multipleLookupValues", "lookup"):
        return None
    link_field_id = cp.source.options.get("recordLinkFieldId")
    link_column = next((c for c in plan.columns if c.source.id == link_field_id), None)
    if link_column is None or link_column.kind not in ("link", "reverse_link"):
        return None
    linked = by_table.get(link_column.source.linked_table_id or "")
    if linked is None:
        return None
    looked_up = linked.source.field_by_id(str(cp.source.options.get("fieldIdInLinkedTable")))
    name = looked_up.name if looked_up else "?"
    return f"lookup: kept on the linked {linked.label} row («{name}») through «{link_column.source.name}»"


def report_columns(plans: list[TablePlan], report: Report) -> None:
    by_table = {p.source.id: p for p in plans}
    all_lost: list[str] = []
    promoted: list[str] = []
    for plan in plans:
        lost: list[str] = []
        for cp in plan.columns:
            target = ", ".join(s.key for s in cp.slots)
            if cp.custom is not None:
                target = f"custom {cp.custom.field_type.value} «{cp.custom.display_name}» ({cp.custom.field_key})"
            disposition = cp.disposition
            if cp.kind == "computed":
                spec = cp.spec
                if cp.non_empty == 0:
                    disposition = "computed, empty in every record: nothing to keep"
                elif spec is not None and spec.equivalent:
                    disposition = f"computed: target equivalent: {spec.equivalent}"
                elif (via := lookup_disposition(cp, plan, by_table)) is not None and not (spec and spec.field):
                    disposition = via
                else:
                    wanted = ", ".join(targets_of(spec))
                    disposition = "computed: LOST unless promoted" + (f" (map target: {wanted})" if wanted else "")
                    if via is not None:
                        disposition += f"; the source value is also {via.removeprefix('lookup: ')}"
                    lost.append(f"«{cp.source.name}»" + (f" → {wanted}" if wanted else ""))
                    cp.samples = [
                        short(r.fields.get(cp.source.name))
                        for r in plan.records
                        if not is_empty(r.fields.get(cp.source.name))
                    ][:3]
            elif cp.kind in ("value", "link", "attachment") and not disposition:
                disposition = "custom field" if cp.custom is not None else "built-in" if cp.slots else ""
                if cp.spec is not None and cp.spec.promote and cp.source.is_computed:
                    disposition = "computed, promoted by map"
                    promoted.append(f"{plan.label} «{cp.source.name}» → {', '.join(s.key for s in cp.slots)}")
            conversions = "; ".join(filter(None, (describe(s.conversion) for s in cp.slots)))
            report.columns.append(
                ColumnReport(
                    table=plan.label,
                    column=cp.source.name,
                    airtable_type=cp.source.type + (f" ({cp.source.result_type})" if cp.source.result_type else ""),
                    disposition=disposition + (f"; {cp.note}" if cp.note else ""),
                    target=target,
                    conversion=conversions,
                    non_empty=cp.non_empty,
                    samples=cp.samples,
                )
            )
        if lost:
            all_lost.append(f"{plan.label}: {'; '.join(lost)}")
    if promoted:
        report.apply(
            "Computed columns",
            "Promote Airtable computed columns into stored fields?",
            "promoted; the stored value is Airtable's computed value, unit-converted like a stored column "
            '(map-override.json: columns → {"promote": true})',
            items=promoted,
        )
    if all_lost:
        report.decide(
            "Computed columns",
            "Promote any of these Airtable computed columns into stored fields? The target does not compute them, so "
            'their values are lost unless promoted (one line per column in map-override.json: {"promote": true}).',
            items=all_lost,
        )


def report_totals(plan: TablePlan, kept_ids: set[str], report: Report) -> None:
    excluded = [
        Exclusion(source_id=rid, reason=f"excluded by override: {why}") for rid, why in sorted(plan.excluded.items())
    ]
    report.totals.append(
        TableTotal(
            source=plan.label,
            target=plan.target.name,
            records_in=len(plan.records),
            rows_out=len(kept_ids),
            excluded=excluded,
        )
    )


def inherited_for(inherited_doc: dict[str, Any], bt: str, table_id: str) -> dict[str, dict[str, Any]]:
    return cast(dict[str, dict[str, Any]], inherited_doc.get("projects", {}).get(bt, {}).get(table_id, {}))


def custom_key_map(plans: list[TablePlan]) -> dict[str, str]:
    return {
        f"airtable.field:{cp.source.id}": custom_field_key(cp.source.id)
        for plan in plans
        for cp in plan.columns
        if cp.custom is not None
    }


def option_id_map(plans: list[TablePlan], doc: ProjectDocumentV1) -> dict[str, str]:
    known = {o.id for options in doc.single_select_options.values() for o in options}
    out: dict[str, str] = {}
    for plan in plans:
        for cp in plan.columns:
            for choice_id, _label in cp.source.choices:
                candidate = f"opt_{choice_id}"
                if candidate in known:
                    out[f"airtable.choice:{choice_id}"] = candidate
    return out
