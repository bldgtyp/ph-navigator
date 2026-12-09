// Converts the document's persisted table FieldDef stream into the
// renderer's FieldDef[] shape. One call per table.
import { useMemo } from "react";
import { generatedId } from "../../../lib/ids";
import { sha256Hex } from "../../../lib/sha256";
import { isNumberUnitsConfig } from "../../../../lib/units";
import { clampNumberPrecision } from "../lib/numberPrecision";
import type { CustomFieldType, FieldDef, FieldOption, FieldType } from "../types";

// Re-export so existing imports from this module keep working.
export type { CustomFieldType };

// Mirror of backend `TableFieldDef` (custom_fields.py:93). Phase 1b
// unified identity on `field_key` for both built-in and custom fields —
// writes, view state, and formula refs all key off `field_key`. `origin`
// records whether the entry was declared by the feature seed
// (`"built_in"`) or created by a user (`"custom"`).
export type TableFieldDef = {
  field_key: string;
  display_name: string;
  field_type: CustomFieldType;
  config: Record<string, unknown>;
  description: string | null;
  default?: unknown;
  origin: "built_in" | "custom";
  created_at: string;
  created_by: string | null;
};

// Back-compat alias for callers still importing `CustomFieldDef`.
// Remove once every callsite migrates to `TableFieldDef`.
export type CustomFieldDef = TableFieldDef;

export type TableSchema = {
  fieldDefs: FieldDef[];
  tableFields: TableFieldDef[];
  coreFieldKeys: Set<string>;
  customFields: TableFieldDef[];
  // Hex digest matching backend `compute_table_schema_fingerprint`.
  // Persisted view-state records carry this alongside their state so
  // opening a version with a different schema does not overwrite a
  // saved record under another fingerprint.
  schemaFingerprint: string;
  mintCustomFieldId: () => string;
};

export type TableFieldRenderOverlay = Partial<
  Pick<
    FieldDef,
    | "colorCodeOptions"
    | "defaultOptionId"
    | "description"
    | "display_name"
    | "locked"
    | "numberPrecision"
    | "numberUnits"
    | "options"
    | "read_only"
    | "required"
  >
>;

export type TableFieldRenderOverlays = Record<string, TableFieldRenderOverlay>;

export type UseTableSchemaArgs = {
  tableKey: string;
  fieldDefs?: TableFieldDef[] | null | undefined;
  coreFieldDefs?: TableFieldDef[] | null | undefined;
  customFields?: TableFieldDef[] | null | undefined;
  fieldOverlay?: TableFieldRenderOverlays | null;
  // Dot-joined backend table path (`equipment.ervs`) that custom option lists
  // are keyed under. Defaults to `tableKey`; nested tables must pass it.
  optionNamespace?: string;
  // Namespaced single_select option lists keyed by their
  // `<table_path>.<field_id>` namespace key (e.g. `rooms.cf_abc123`).
  // When supplied, attached to custom single_select FieldDef entries.
  singleSelectOptions?: Record<string, FieldOption[]> | null;
};

const EMPTY_OPTIONS: readonly FieldOption[] = [];

const CUSTOM_FIELD_TYPE_TO_FIELD_TYPE: Record<CustomFieldType, FieldType> = {
  short_text: "text",
  long_text: "text",
  number: "number",
  url: "text",
  single_select: "single_select",
  color: "color",
  formula: "computed",
  linked_record: "linked_record",
};

export function useTableSchema(args: UseTableSchemaArgs): TableSchema {
  const {
    fieldDefs,
    coreFieldDefs,
    customFields,
    fieldOverlay,
    singleSelectOptions,
    tableKey,
    optionNamespace,
  } = args;
  const persistedFieldDefs = useMemo(
    () =>
      (fieldDefs ?? [...(coreFieldDefs ?? []), ...(customFields ?? [])]).map(
        normalizeCompatTableFieldDef,
      ),
    [coreFieldDefs, customFields, fieldDefs],
  );

  return useMemo(
    () =>
      buildTableSchema({
        tableKey,
        optionNamespace,
        fieldDefs: persistedFieldDefs,
        fieldOverlay,
        singleSelectOptions,
      }),
    [fieldOverlay, optionNamespace, persistedFieldDefs, singleSelectOptions, tableKey],
  );
}

export function buildTableSchema(args: {
  tableKey: string;
  optionNamespace?: string;
  fieldDefs: TableFieldDef[];
  fieldOverlay?: TableFieldRenderOverlays | null;
  singleSelectOptions?: Record<string, FieldOption[]> | null;
}): TableSchema {
  const fieldDefs = args.fieldDefs.map(normalizeCompatTableFieldDef);
  return {
    fieldDefs: tableFieldDefsToFieldDefs({
      tableKey: args.tableKey,
      optionNamespace: args.optionNamespace,
      fieldDefs,
      fieldOverlay: args.fieldOverlay,
      singleSelectOptions: args.singleSelectOptions,
    }),
    tableFields: fieldDefs,
    coreFieldKeys: new Set(
      fieldDefs
        .filter((fieldDef) => fieldDef.origin === "built_in")
        .map((fieldDef) => fieldDef.field_key),
    ),
    customFields: fieldDefs.filter((fieldDef) => fieldDef.origin === "custom"),
    schemaFingerprint: computeTableSchemaFingerprint(fieldDefs),
    mintCustomFieldId,
  };
}

export function mintCustomFieldId(): string {
  return generatedId("cf");
}

function normalizeCompatTableFieldDef(fieldDef: TableFieldDef): TableFieldDef {
  const legacy = fieldDef as TableFieldDef & { id?: string; field_key?: string | null };
  return {
    ...fieldDef,
    field_key: legacy.field_key ?? legacy.id ?? "",
    origin: fieldDef.origin ?? "custom",
  };
}

export function tableFieldDefsToFieldDefs(args: {
  tableKey: string;
  optionNamespace?: string;
  fieldDefs: readonly TableFieldDef[] | null | undefined;
  fieldOverlay?: TableFieldRenderOverlays | null;
  singleSelectOptions?: Record<string, FieldOption[]> | null;
}): FieldDef[] {
  const persistedFieldDefs = args.fieldDefs ?? [];
  const optionsByFieldKey = buildOptionsByFieldKey(
    args.tableKey,
    args.optionNamespace ?? args.tableKey,
    persistedFieldDefs,
    args.singleSelectOptions,
  );
  return persistedFieldDefs.map((fieldDef) =>
    tableFieldToFieldDef(fieldDef, optionsByFieldKey, args.fieldOverlay?.[fieldDef.field_key]),
  );
}

// Built-in lists are keyed by table name (`ventilators.status`); custom lists
// by the backend table path (`equipment.ervs.cf_x`). The two only differ on
// nested tables, which pass `optionNamespace`.
function buildOptionsByFieldKey(
  tableKey: string,
  optionNamespace: string,
  persistedFieldDefs: readonly TableFieldDef[],
  singleSelectOptions: Record<string, FieldOption[]> | null | undefined,
): Record<string, readonly FieldOption[]> {
  if (!singleSelectOptions) return {};
  const out: Record<string, readonly FieldOption[]> = {};
  for (const fieldDef of persistedFieldDefs) {
    const prefix = fieldDef.origin === "custom" ? optionNamespace : tableKey;
    const namespacedKey = `${prefix}.${fieldDef.field_key}`;
    const options = singleSelectOptions[fieldDef.field_key] ?? singleSelectOptions[namespacedKey];
    if (options) out[fieldDef.field_key] = options;
  }
  return out;
}

function tableFieldToFieldDef(
  persisted: TableFieldDef,
  optionsByFieldKey: Record<string, readonly FieldOption[]>,
  overlay: TableFieldRenderOverlay | undefined,
): FieldDef {
  const overlayOptions = overlay?.options;
  const overlayRest = fieldOverlayWithoutOptions(overlay);
  const fieldDef: FieldDef = {
    field_key: persisted.field_key,
    field_type: CUSTOM_FIELD_TYPE_TO_FIELD_TYPE[persisted.field_type],
    custom_field_type: persisted.field_type,
    display_name: persisted.display_name,
    description: persisted.description ?? undefined,
    default: persisted.default,
    built_in: persisted.origin === "built_in" ? true : undefined,
  };
  if (persisted.field_type === "single_select") {
    fieldDef.options = [
      ...(overlayOptions ?? optionsByFieldKey[persisted.field_key] ?? EMPTY_OPTIONS),
    ];
    const defaultOptionId = persisted.config.default_option_id;
    fieldDef.defaultOptionId = typeof defaultOptionId === "string" ? defaultOptionId : null;
    fieldDef.colorCodeOptions = persisted.config.color_code_options !== false;
  }
  if (persisted.field_type === "number") {
    fieldDef.numberPrecision = clampNumberPrecision(persisted.config.precision);
    if (isNumberUnitsConfig(persisted.config.units)) {
      fieldDef.numberUnits = persisted.config.units;
    }
  }
  if (persisted.field_type === "linked_record") {
    // Mirror backend `validate_link_config`: `target_table_path` is a
    // non-empty list of strings; `max_links` is null (multi) or a positive
    // integer. The converter is defensive — a malformed config (which the
    // backend rejects) renders as an empty pill list with no candidates.
    const config = persisted.config ?? {};
    const rawTarget = config.target_table_path;
    const target =
      Array.isArray(rawTarget) &&
      (rawTarget as unknown[]).every((entry): entry is string => typeof entry === "string")
        ? (rawTarget as string[])
        : [];
    const rawMax = config.max_links;
    const max = typeof rawMax === "number" && Number.isFinite(rawMax) && rawMax > 0 ? rawMax : null;
    // §B6 — backend `validate_link_config` rejects an empty
    // `target_table_path`. If a corrupt / mid-migration config reaches
    // the frontend, surface it as a missing `linked_record_config`
    // rather than silently rendering an empty-candidate picker.
    if (target.length > 0) {
      fieldDef.linked_record_config = { target_table_path: target, max_links: max };
    }
  }
  if (persisted.field_type === "formula") {
    const config = persisted.config ?? {};
    const source = typeof config.source === "string" ? config.source : "";
    const deps = Array.isArray(config.deps)
      ? (config.deps as unknown[]).filter((entry): entry is string => typeof entry === "string")
      : [];
    const resultType = typeof config.result_type === "string" ? config.result_type : undefined;
    fieldDef.formula_config = {
      source,
      ast: config.ast ?? null,
      deps,
      result_type: resultType,
    };
    // Route filter / sort / aggregation through the existing computed
    // catalogue: number-typed formulas use the number operator set,
    // every other formula falls back to text.
    fieldDef.computed_type = resultType === "number" ? "number" : "text";
    // A numeric formula may carry a display unit (D4). Reuse the number
    // display config verbatim so the computed cell formats through the same
    // SI/IP path. The stored config always carries `units` (D12 only changes
    // the mutation wire shape, not the persisted document).
    if (resultType === "number" && isNumberUnitsConfig(config.units)) {
      fieldDef.numberUnits = config.units;
    }
  }
  return { ...fieldDef, ...overlayRest };
}

function fieldOverlayWithoutOptions(
  overlay: TableFieldRenderOverlay | undefined,
): Omit<TableFieldRenderOverlay, "options"> {
  if (!overlay) return {};
  const out: Omit<TableFieldRenderOverlay, "options"> = {};
  if (overlay.colorCodeOptions !== undefined) out.colorCodeOptions = overlay.colorCodeOptions;
  if (overlay.defaultOptionId !== undefined) out.defaultOptionId = overlay.defaultOptionId;
  if (overlay.display_name !== undefined) out.display_name = overlay.display_name;
  if (overlay.locked !== undefined) out.locked = overlay.locked;
  if (overlay.numberPrecision !== undefined) out.numberPrecision = overlay.numberPrecision;
  if (overlay.numberUnits !== undefined) out.numberUnits = overlay.numberUnits;
  if (overlay.read_only !== undefined) out.read_only = overlay.read_only;
  if (overlay.required !== undefined) out.required = overlay.required;
  return out;
}

// Must agree to the byte with backend `compute_table_schema_fingerprint`
// (backend/.../tables/_fingerprint.py). The digest is the matchkey for
// persisted view state across schema switches. Phase 1b bumped this to
// v2 — the payload now covers every persisted FieldDef (built-in +
// custom) keyed by `(field_key, field_type)`.
export const FINGERPRINT_ALGORITHM_VERSION = "v2";

export function computeTableSchemaFingerprint(fieldDefs: Iterable<TableFieldDef>): string {
  const payload = {
    version: FINGERPRINT_ALGORITHM_VERSION,
    fields: Array.from(fieldDefs).map((field) => ({
      field_key: field.field_key,
      field_type: field.field_type,
    })),
  };
  return sha256Hex(JSON.stringify(payload));
}
