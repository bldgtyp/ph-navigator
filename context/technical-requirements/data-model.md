---
DATE: 2026-05-12
STATUS: CANONICAL TECHNICAL REQUIREMENTS — extracted from context/PRD.md to keep startup context small.
RELATED: context/PRD.md §6–§7, context/TECH_STACK.md, context/GLOSSARY.md
---

# PH-Navigator V2 — Data Model Requirements

This file preserves implementation-level requirements that were formerly
embedded in `context/PRD.md`. Load it on demand when touching this surface;
do not make it part of default startup context.

## 6. Data model

### 6.1 Relational layer (thin)

```sql
users (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email              TEXT NOT NULL,
                       -- unique lower(email), enforced by
                       -- `uq_users_email_lower`
    display_name       TEXT NOT NULL,
    password_hash      TEXT NOT NULL,
                       -- Argon2id hash. TB-01 settings:
                       -- time_cost=3, memory_cost=65536,
                       -- parallelism=4.
    units_preference   TEXT NOT NULL DEFAULT 'SI',
                       -- 'SI' | 'IP'; per-user IP/SI display preference
                       -- (0012). CHECK users_units_preference_allowed.
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at         TIMESTAMPTZ
                       -- soft-delete; replaced is_active (0021). The
                       -- email-unique and single-active-session indexes
                       -- are intentionally NOT scoped to deleted_at
                       -- (resurrect-user pattern via upsert_user
                       -- ON CONFLICT DO UPDATE SET deleted_at = NULL).
)

-- Server-side sessions. Required for single-active-session-per-user
-- semantics (§13). HTTP-only cookie carries the session id; server
-- looks up the row on every authenticated request.
sessions (
    id              UUID PRIMARY KEY,
                    -- cryptographically random UUIDv4 referenced by
                    -- the session cookie
    user_id         UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                    -- updated on every authenticated request; expiry
                    -- is computed as last_seen_at + 60 min
    expires_at      TIMESTAMPTZ NOT NULL,
    invalidated_at  TIMESTAMPTZ,
                    -- NULL = active. Set when the session ends:
                    -- explicit sign-out, idle timeout, or
                    -- superseded_by_new_login.
    invalidation_reason  TEXT,
                    -- 'sign_out' | 'idle_timeout' |
                    -- 'superseded_by_new_login' | 'admin_revoked'
    ip_address      TEXT,
    user_agent      TEXT
)
CREATE UNIQUE INDEX uq_sessions_one_active_per_user
    ON sessions (user_id) WHERE invalidated_at IS NULL;

projects (
    id                 UUID PRIMARY KEY,
    name               TEXT NOT NULL,
    bt_number          TEXT NOT NULL UNIQUE,
                       -- 4-digit BLDGTYP project number (TEXT for forward
                       -- flexibility); UNIQUE without partial filter, so
                       -- soft-deleted projects retain their numbers and
                       -- numbers are never reused.
    client             TEXT,
    public_alias       TEXT,
                       -- user-settable public-facing title. `name` may carry
                       -- identifying info; the display rule is
                       -- `display_name = public_alias ?? name` (server-computed,
                       -- shown to everyone). Once set, `name` is also redacted
                       -- to the alias for `client` viewers (service layer), so
                       -- the real name never reaches an anonymous/API-client
                       -- principal. NULL ⇒ real name shows (opt-in privacy).
    cert_programs      TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],
                       -- zero or more target certification programs:
                       -- 'phi' and/or 'phius'. A building may pursue both.
                       -- Empty means no program selected yet or
                       -- design-analysis-only; cert-specific templates
                       -- remain deferred in v1.
    phius_number       TEXT,
    phius_dropbox_url  TEXT,
    owner_id           UUID NOT NULL REFERENCES users(id),
                       -- signed-in project-reach relationship and dashboard
                       -- filter; projects.access.all bypasses reach only.
                       -- Transferable post-MVP.
    active_version_id  UUID REFERENCES project_versions(id),
                       -- "the version the editor opens by default"
    last_saved_at      TIMESTAMPTZ,
                       -- denormalized: max(project_versions.updated_at)
                       -- across saved versions; updated only by the
                       -- version-save service on Save / Save As.
                       -- Draft patch does not update this field.
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at         TIMESTAMPTZ
)
ALTER TABLE projects ADD CONSTRAINT projects_cert_programs_allowed
    CHECK (cert_programs <@ ARRAY['phi','phius']::TEXT[]);

project_location (
    project_id          UUID PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    latitude            DOUBLE PRECISION,
    longitude           DOUBLE PRECISION,
    elevation_m         DOUBLE PRECISION,
    time_zone           TEXT,
    true_north_deg      DOUBLE PRECISION,
    street_address      TEXT,
                      -- editor-visible only; public/viewer API projection
                      -- returns NULL for this field. Renamed from
                      -- site_address (0036). Locality-only locations keep this
                      -- NULL and compose full_site_address from city/state/
                      -- postal_code at response time.
    postal_code         TEXT,
                      -- parsed out of the address string (0036).
    city                TEXT,
    state               TEXT,
    county              TEXT,
    county_fips         TEXT,
    country             TEXT,
    climate_zone        TEXT,
                      -- IECC zone derived from county FIPS via the bundled
                      -- PNNL 2021 county lookup table.
    geodata_provenance  JSONB NOT NULL DEFAULT '{}'::jsonb,
                      -- per-field source/status metadata for derived values
                      -- such as county, elevation, and climate_zone.
    epw_asset_id        TEXT,
                      -- points at project_assets.id (itself TEXT). UNENFORCED
                      -- id — there is NO foreign key, so a purged asset can
                      -- dangle here (2026-06-24 review REL-1).
    epw_source_url      TEXT,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
)

project_climate_source (
    id                  UUID PRIMARY KEY,
    project_id          UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind                TEXT NOT NULL,
                      -- 'phius' | 'phi' | 'weather' | 'custom'
    ref                 TEXT,
                      -- Phius/PHI climate_dataset_location id, or the weather
                      -- source's primary EPW project_assets.id, by kind.
    label               TEXT,
    data                JSONB,
                      -- custom ClimateRecord, proximity metadata, or the weather
                      -- bundle's STAT metrics + ASHRAE design conditions, by
                      -- kind. Weather cached values carry basis/source URL,
                      -- fetched_at, and missing-field flags.
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
)

ClimateRecord JSON contract (
    display_name        TEXT,
    provider            TEXT,
    version             TEXT,
    station_id          TEXT,
    phpp_codes          { country_code, region_code, dataset_name },
    location            { latitude, longitude, site_elevation_m,
                          climate_zone, hours_from_utc },
    climate             {
                            station_elevation_m,
                            summer_daily_temperature_swing_k,
                            average_wind_speed_ms,
                            monthly_temps: {
                              air_c[12], dewpoint_c[12],
                              sky_c[12], ground_c[12]
                            },
                            monthly_radiation: {
                              north[12], east[12], south[12],
                              west[12], glob[12]
                            },
                            peak_loads: {
                              heat_load_1, heat_load_2,
                              cooling_load_1, cooling_load_2
                            }
                          },
    aux                 { heating_degree_hours_12_20,
                          cooling_degree_hours_24, wind_speed_jan_ms,
                          wind_speed_jul_ms, temp_min_12h_c,
                          summer_night_fraction_dry_pct,
                          summer_night_fraction_humid_pct, albedo }
)

-- ClimateRecord is the standardized app climate payload used by imported
-- Phius/PHI reference rows and custom project climate sources. Numeric values
-- are stored in SI/source-native canonical units: temperatures in deg C,
-- monthly radiation in kWh/m2, peak radiation in W/m2, wind speed in m/s, and
-- elevations in m. UI renderers localize display units from the app-wide unit
-- preference; HDD65/CDD50 values cached from EPW STAT files remain fixed
-- deg F-days because that is the published convention.

-- MCP/API bearer tokens for LLM clients. Required in V2 v1 because
-- MCP is read/write capable from day 1. Tokens are issued by an
-- authenticated editor, shown once, stored only as a hash, and
-- revocable from account or Project Settings according to principal scope.
-- Public project readability does
-- NOT imply anonymous MCP access.
mcp_tokens (
    id              UUID PRIMARY KEY,
    issued_by_user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    -- editor who issued the token; actions performed
                    -- with the token are attributed to this user
    project_id      UUID REFERENCES projects(id) ON DELETE CASCADE,
                    -- non-null = project-scoped; null = user-scoped
                    -- agent token whose per-call reach follows the issuer
    label           TEXT NOT NULL,
                    -- user-facing label, e.g. "Ed's workstation (Claude Code)"
    token_prefix    TEXT NOT NULL,
                    -- first 16 chars for UI identification only
    token_hash      TEXT NOT NULL UNIQUE,
                    -- hash of the full token; plaintext is never
                    -- stored after initial issue
    scopes          TEXT[] NOT NULL DEFAULT ARRAY['project:read'],
                    -- allowed values in v1:
                    -- 'project:read' | 'project:write' | 'asset:read' |
                    -- 'asset:write' | 'catalog:read' | 'project:create'.
                    -- Catalog writes are not included. 'project:create'
                    -- is user-token-only: CHECK
                    -- ck_mcp_tokens_project_create_user_only rejects it
                    -- on a row with a project_id.
                    -- `project:write` extends `project:read`; write-only
                    -- project tokens are rejected.
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at    TIMESTAMPTZ,
    expires_at      TIMESTAMPTZ,
                    -- project-token expiry is optional; user-scoped agent
                    -- tokens default to 365 days
    revoked_at      TIMESTAMPTZ
)
CREATE INDEX ON mcp_tokens (project_id, created_at) WHERE revoked_at IS NULL;
CREATE INDEX ON mcp_tokens (issued_by_user_id, created_at DESC) WHERE project_id IS NULL;

-- Short-lived bridge from an unauthenticated agent process to an authenticated
-- browser decision. The device code is hashed; approval redemption creates a
-- normal user-scoped mcp_tokens row and returns its plaintext once.
mcp_device_authorizations (
    id                    UUID PRIMARY KEY,
    device_code_hash      TEXT NOT NULL UNIQUE,
    user_code             VARCHAR(9) NOT NULL UNIQUE,
    label                 TEXT NOT NULL,
    scopes                TEXT[] NOT NULL,
    status                TEXT NOT NULL,
                          -- pending | approved | denied | expired | redeemed
    approving_user_id     UUID REFERENCES users(id) ON DELETE CASCADE,
    token_id              UUID REFERENCES mcp_tokens(id) ON DELETE SET NULL,
    poll_interval_seconds INTEGER NOT NULL DEFAULT 5,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at            TIMESTAMPTZ NOT NULL,
    last_polled_at        TIMESTAMPTZ,
    decided_at            TIMESTAMPTZ,
    redeemed_at           TIMESTAMPTZ
)
CREATE INDEX ON mcp_device_authorizations (expires_at)
WHERE status IN ('pending', 'approved');

Active rows transition to `expired` when accessed or during the next start
request's indexed sweep. Start requests also purge terminal rows older than 30
days; this is coordination state, not the durable audit record.

-- Project-level lifecycle / certification milestone tracker.
-- Lives outside the project document body intentionally: status is
-- "where is this project in its lifecycle," not a versioned property
-- of the energy model. See US-Status for full spec.
project_status_items (
    id              UUID PRIMARY KEY,
    project_id      UUID NOT NULL REFERENCES projects(id),
    order_index     DOUBLE PRECISION NOT NULL,
                    -- fractional indexing for cheap reorder
    title           TEXT NOT NULL,
    state           TEXT NOT NULL,
                    -- 'todo' | 'done' | 'na'
                    -- ('in_progress' deferred per Q-STATUS-3 — the
                    -- "current step" is computed as the first
                    -- non-done item in order)
    completion_date DATE,
    description     TEXT,
                    -- markdown allowed; in-app anchor links v1.1+
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by      UUID REFERENCES users(id),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_by      UUID REFERENCES users(id),
    deleted_at      TIMESTAMPTZ
)
CREATE INDEX ON project_status_items (project_id, order_index)
    WHERE deleted_at IS NULL;

-- Per-user dashboard preferences. Pinning and ordering are personal,
-- so they live here rather than on `projects`.
user_project_preferences (
    user_id     UUID NOT NULL REFERENCES users(id),
    project_id  UUID NOT NULL REFERENCES projects(id),
    pinned      BOOLEAN NOT NULL DEFAULT FALSE,
    pin_order   INTEGER,
                -- ordinal within the user's pinned set; NULL when
                -- pinned = FALSE
    PRIMARY KEY (user_id, project_id)
)

-- Per-user audit / action log. Required for support troubleshooting
-- per US-C1. Append-only; queryable by SQL in v1 (no UI surface).
user_action_log (
    id           BIGSERIAL PRIMARY KEY,
    action       TEXT NOT NULL,
                 -- 'login', 'login_failed',
                 -- 'session_invalidated_by_new_login', 'sign_out'.
                 -- Project/version/catalog actions will extend this
                 -- table or its `details` JSONB as those slices land.
    user_id      UUID REFERENCES users(id) ON DELETE SET NULL,
                 -- nullable for failed logins before user lookup
    email        TEXT,
    session_id   UUID,
    ip_address   TEXT,
    user_agent   TEXT,
    details      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
)
CREATE INDEX ix_user_action_log_created_at
    ON user_action_log (created_at);

project_versions (
    id                UUID PRIMARY KEY,
    project_id        UUID NOT NULL REFERENCES projects(id),
    parent_version_id UUID REFERENCES project_versions(id),
                      -- linear history; NULL for the project's first version
    name              TEXT NOT NULL,
                      -- user-supplied label, e.g. "Working", "Round 1 Submit"
    kind              TEXT NOT NULL DEFAULT 'working',
                      -- 'working' | 'submitted' | 'closed' | 'snapshot'
    locked            BOOLEAN NOT NULL DEFAULT FALSE,
                      -- TRUE = saves cannot overwrite this version
    body              JSONB NOT NULL,
                      -- the project document; see §6.2
    schema_version    INTEGER NOT NULL,
    body_size_bytes   INTEGER NOT NULL,
                      -- denormalized for ops visibility; computed by
                      -- the version-save service when the body is
                      -- inserted or overwritten
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by        UUID REFERENCES users(id),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_by        UUID REFERENCES users(id),
    UNIQUE (project_id, name)
)
CREATE INDEX ON project_versions (project_id, created_at);

-- project_view_links table REMOVED 2026-05-10.
-- Per the updated §4 access model: project URLs are public-readable;
-- no per-share-token mechanism is needed. The frontend gates edit
-- affordances by auth state; the backend gates writes behind editor
-- session tokens. No per-share token table exists.
```

Catalog tables (full schema in §7):
```
catalog_materials                       -- flat (§7.2)
catalog_frame_types                     -- flat; *_versions table dropped 0017
catalog_glazing_types                   -- flat; *_versions table dropped 0016
catalog_field_options                   -- per-(catalog_table, field_key)
                                        -- single-select vocabularies (0037)
```
> The old `catalog_*_versions` tables were dropped in the flatten migrations
> (0015/0016/0017) — catalogs are now flat identity rows. There is no
> `catalog_audit_log` table; catalog audit writes go to `user_action_log`.

App-wide licensed dataset audit:
```text
applied_datasets (slug, version, sha256, applied_at, applied_by)
                 -- one row per successfully applied immutable db-seed version
                 -- UNIQUE (slug, version); runtime-read datasets create no row
```

Object-storage pointers:
```
project_assets (id, project_id, asset_kind, object_key, content_hash_sha256,
                content_type, size_bytes, original_filename, display_name,
                upload_status, uploaded_by, uploaded_at, deleted_at, ...)
                -- canonical row for every R2-backed upload.
                -- Referenced from the project document by id.
project_hbjson_files (id, project_id, asset_id, label, notes,
                      project_version_id?, extraction_status, ...)
                -- HBJSON viewer/extraction metadata only; the file lives
                -- in project_assets. Independent of project_versions.
```

### 6.2 Project document — JSONB shape

The body of a `project_versions` row is a single Pydantic-validated
JSON document. Illustrative sketch (the canonical model is the
`ProjectDocumentV1` Pydantic class in code; this is for orientation):

```jsonc
{
  "schema_version": 1,
  "project": {
    "name": "PROJECT FOO",
    "bt_number": "2024-013",
    "cert_programs": ["phi", "phius"],
    "phius_number": "PHIUS-2024-0445",
    "phius_dropbox_url": "..."
  },
  "tables": {
    "assemblies": [
      {
        "id": "asm_01HXYZ...",                   // stable ULID
        "name": "WALL-C3",
        "type": "wall",                           // 'wall' | 'floor' | 'roof' | 'other' (Q-ENV-15.1)
        "orientation": "first_layer_outside",     // 'first_layer_outside' | 'last_layer_outside' (Q-ENV-1)
        "exterior_condition": "outdoor_air",      // 'outdoor_air' | 'ventilated' | 'ground' | 'unconditioned_space'
        "layers": [
          {
            "id": "lyr_...",
            "order": 0,
            "thickness_mm": 50.0,                 // (Q-ENV-1) — was missing from earlier sketch
            "segments": [
              {
                "id": "seg_...",
                "order": 0,
                "width_mm": 812.8,
                "is_continuous_insulation": false,
                "steel_stud_spacing_mm": null,    // (Q-ENV-1) — was missing
                "project_material_id": "pmat_...", // reference into tables.project_materials (Q-ENV-2)
                "photo_asset_ids": []             // per-installation-slot site photos (Q-ENV-2)
              }
            ]
          }
        ]
      }
    ],
    "project_materials": [                        // V2 NEW — per-project material list (Q-ENV-2)
      {
        "id": "pmat_...",
        "name": "XPS",
        "category": "insulation",                 // one of thirteen fixed option ids (§7.2)
        "density_kg_m3": 35.0,
        "specific_heat_j_kgk": 1500.0,
        "conductivity_w_mk": 0.034,
        "emissivity": 0.9,
        "air_permeance_l_s_m2_at_75pa": 0.0015,   // ASTM E2178, the figure on WRB datasheets
        "color": "#dce6f0",
        "source": "Manufacturer datasheet 2024-Q2",
        "url": "https://example.com/xps.pdf",
        "comments": "Type IV per ASTM C578",
        "specification_status": "complete",       // 'complete' | 'needed' | 'question' | 'na' — moved from segment (Q-ENV-2)
        "datasheet_asset_ids": ["asset_..."],     // QA submittal — project-only, never in catalog (Q-ENV-2.1)
        "catalog_origin": {
          "catalog_table": "materials",
          "catalog_record_id": "rec123abc",
          "catalog_version_id": null,             // all catalogs are flat; always null on new origins (§7.2)
          "catalog_schema_version": null,
          "synced_at": "2026-05-09T14:00:00Z",
          "local_overrides": []                   // field keys intentionally kept different from catalog (§7.4)
        }
      }
    ],
    "project_glazings": [                         // v12 — per-project glazing products
      {
        "id": "pglz_...",
        "name": "Triple pane IGU",
        "manufacturer": "Glass Co",
        "brand": null,
        "suffix": null,
        "u_value_w_m2k": 0.7,
        "g_value": 0.5,
        "color": "#dbeafe",
        "source": "Manufacturer datasheet",
        "comments": null,
        "specification_status": "needed",
        "datasheet_asset_ids": [],
        "catalog_origin": { "catalog_table": "glazing_types", "catalog_record_id": "rec..." }
      }
    ],
    "project_frames": [                           // v12 — per-project frame products
      {
        "id": "pfrm_...",
        "name": "Wood frame",
        "manufacturer": "Frame Co",
        "brand": null,
        "use": null,
        "operation": null,
        "location": null,
        "mull_type": null,
        "prefix": null,
        "suffix": null,
        "material": "wood",
        "width_mm": 90.0,
        "u_value_w_m2k": 1.1,
        "psi_g_w_mk": 0.04,
        "psi_install_w_mk": 0.02,
        "color": "#aabbcc",
        "source": "Manufacturer datasheet",
        "comments": null,
        "specification_status": "needed",
        "datasheet_asset_ids": [],
        "catalog_origin": { "catalog_table": "frame_types", "catalog_record_id": "rec..." }
      }
    ],
    "apertures": [
      {
        "id": "apt_...",
        "name": "Type A",
        "row_heights_mm": [1000.0],
        "column_widths_mm": [1000.0],
        "elements": [
          {
            "id": "aptel_...",
            "name": "Aptel 1",
            "kind": "glazed",                       // "glazed" | "void"; absent legacy values hydrate as "glazed"
            "row_span": [0, 0],
            "column_span": [0, 0],
            "frames": {                          // each side: ProjectFrame id | null
              "top":    "pfrm_...",
              "right":  null,
              "bottom": null,
              "left":   null
            },
            "glazing_id": "pglz_...",            // ProjectGlazing id | null
            "operation": null,                   // null | { type: "swing"|"slide", directions: [...] }
            "installs": {                        // v10 — each side: aperture_install_types row id | null
              "top":    null,                    // null = inherit the seeded Default type
              "right":  null,
              "bottom": null,
              "left":   null
            }
          }
        ]
      }
    ],
    "aperture_install_types": {                   // v10 — window-install Ψ library (TB-style envelope)
      "field_defs": [],                           // seeded FieldDefs: name, psi_w_mk, source, status
      "rows": [
        {
          "id": "apit_default",                   // seeded per project; program-aware Ψ
          "pdf_report_asset_ids": [],             // Flixo/THERM justification PDFs
          "datasheet_asset_ids": [],
          "photo_asset_ids": [],
          "datasheet_status": "na",
          "photo_status": "na",
          "datasheet_not_required": true,
          "photo_not_required": true,
          "notes": null,
          "custom_values": { "name": "Default", "psi_w_mk": 0.052, "...": "..." }
        }
      ]
    },
    // aperture_install_types (schema v10, aperture-psi-install): the v9→v10
    // migration seeds the Default row and empty per-edge `installs` slots.
    // Deleting a row still assigned to an edge is blocked (409); the Default
    // row cannot be deleted. Validation self-heals the seeded option lists +
    // Default row. Per-edge resolution (mulled Ψ=0 → assigned → inherited
    // Default) is documented in `context/ui/pages/apertures-tab.md` §2.6.4.
    // kind:"void" elements preserve exact grid coverage but must carry no
    // frame, glazing, or operation assignments. Consumers exclude them from
    // U-value math, specification reports, and all exports.
    // ProjectFrame fields mirror catalog_frame_types and carry
    // specification_status + datasheet_asset_ids. Pick commands still accept
    // FrameRef DTOs, then upsert/dedup into project_frames by
    // catalog_origin.catalog_record_id. Hand-entered refs append one project
    // entity per occurrence.
    // FrameRef fields:
    //   name, manufacturer, brand, use, operation, location, mull_type,
    //   prefix, suffix, material, width_mm, u_value_w_m2k, psi_g_w_mk,
    //   psi_install_w_mk, color, source, comments,
    //   catalog_origin (nullable for historical/imported data; aperture
    //   builder pick commands require catalog-sourced refs)
    // ProjectGlazing fields mirror catalog_glazing_types and carry
    // specification_status + datasheet_asset_ids. Pick commands still accept
    // GlazingRef DTOs, then upsert/dedup into project_glazings.
    // GlazingRef fields:
    //   name, manufacturer, brand, suffix, u_value_w_m2k, g_value, color,
    //   source, comments, catalog_origin (nullable)
    // Authoritative schema: GET /api/v1/schemas/aperture-type/v1.json
    "rooms": [                               // see US-EQ-2
      {
        "id": "rm_...",
        "number": "101",
        "name": "LIVING ROOM",
        "floor_level": "opt_...",            // single-select option_id; nullable
        "building_zone": "opt_...",          // single-select option_id; nullable
        "num_people": 2,
        "num_bedrooms": 0,
        "icfa_factor": 1.0,                  // clamped [0.0, 1.0]
        "erv_unit_ids": ["erv_..."],         // N:M with tables.equipment.ervs
        "catalog_origin": null,
        "notes": null
      }
    ],
    "thermal_bridges": {                     // see US-EQ-3
      "field_defs": [ /* built-ins + custom FieldDef entries */ ],
      "rows": [
        {
          "id": "tb_...",
          "thermal_bridge_type": "opt_...",  // 15-Ambient / 16-Perimeter / 17-Below-Grade
          "pdf_report_asset_ids": [],
          "notes": null,
          "custom_values": {
            "record_id": "TB-1",
            "name": "Wall-to-Slab Junction",
            "sheet_name": "A-501",
            "drawing_number": "4/A-501",
            "psi_value_w_mk": 0.04,
            "frsi_value": 0.83
          }
        }
      ]
    },
    "equipment": {
      // Eight leaf tables total (see `EmptyEquipmentTables` in
      // `backend/features/project_document/rows.py`): appliances,
      // electric_heaters, fans, hot_water_heaters, hot_water_tanks,
      // pumps, ervs, heat_pumps. Only fans/pumps/ervs/heat_pumps are
      // sketched below for brevity; appliances, electric_heaters,
      // hot_water_heaters, and hot_water_tanks follow the same
      // `{ field_defs, rows }`-style envelope (§6.6.1) with row shapes
      // like the others (id, typed built-ins incl. `type`
      // single-select, datasheet/photo asset ids, notes).
      "fans":  [ /* see US-EQ-6 — id (fan_*), fan_type (single-select; option key "fans.type", NOT "fan_purpose"), phase, url, notes, datasheet_asset_ids, photo_asset_ids, datasheet_not_required, photo_not_required, custom_values/custom_links per RowWithCustomFields */ ],
      "pumps": [ /* see US-EQ-5 — name, manufacturer (single-select), model_number, pump_type (single-select), electrical_power_w, runtime_hours_per_year, datasheet_asset_ids, catalog_origin, notes */ ],
      "ervs":  [ /* see US-EQ-4 — name, manufacturer (single-select), model_number, unit_type (single-select), nominal_airflow_cfm, sensible_recovery_efficiency, electrical_power_w, datasheet_asset_ids, catalog_origin, notes */ ],
      "heat_pumps": {
        // Phase 0 backend foundation, 2026-06-09. See
        // planning/archive/dated/2026-06-09/heat-pumps/PRD.md for full field lists.
        "outdoor_equip":  [ /* hpoe_* rows: manufacturer, model_number, paired_indoor_equip_id, system_family, refrigerant, heating/cooling performance, datasheet_asset_ids, notes */ ],
        "indoor_equip":   [ /* hpie_* rows: manufacturer, model_type, model_number, install_type, nominal/fan/performance fields, datasheet_asset_ids, notes */ ],
        "outdoor_units":  [ /* hpou_* rows: tag, outdoor_equip_id, building_zone, datasheet_asset_ids, notes */ ],
        "indoor_units":   [ /* hpiu_* rows: tag, indoor_equip_id, outdoor_unit_id, linked_erv_unit_id, served_room_ids, floor_level, area_served, datasheet_asset_ids, notes */ ]
      }
    },
    "manufacturer_filters": [ ],
    // Versioned calculation assumptions — the conventions the numbers in
    // this version were computed under. Absent means "all defaults".
    "assumptions": { "thermal_standard": "iso_6946" }
  },
  "single_select_options": {                 // V2 NEW — user-defined options for single-select columns (US-Builder-Tables criteria 16–17)
    // Most V2 v1 single-select option lists are empty by default
    // (Ed 2026-05-10: user controls vocabulary per-project).
    // Pump, hot-water heater, hot-water tank, and appliance type lists are exceptions
    // because their labels mirror WUFI-coded categories; keep embedded
    // numbers as-is even when the sequence is not numerically sorted.
    "rooms.floor_level": [
      { "id": "opt_...", "label": "Basement", "color": "#6b7280", "order": 0 },
      { "id": "opt_...", "label": "Ground",   "color": "#3b82f6", "order": 1 },
      { "id": "opt_...", "label": "1st",      "color": "#10b981", "order": 2 }
      /* user-defined after first edit; empty on new-project create */
    ],
    "rooms.building_zone": [ /* user-defined; nullable cells allowed */ ],
    // Heat-pump unit rows reuse the Rooms vocabularies:
    // heat_pumps.outdoor_units[*].building_zone -> rooms.building_zone
    // heat_pumps.indoor_units[*].floor_level -> rooms.floor_level
    "pumps.device_type": [
      { "id": "opt_pump_heat_circulation", "label": "4-Heat Circulation Pump", "color": "#0ea5e9", "order": 0 },
      { "id": "opt_pump_dhw_circulation", "label": "6-DHW Circulation Pump", "color": "#14b8a6", "order": 1 },
      { "id": "opt_pump_dhw_storage", "label": "7-DHW Storage Pump", "color": "#f97316", "order": 2 },
      { "id": "opt_pump_other", "label": "10-Other", "color": "#64748b", "order": 3 }
    ],
    "hot_water_heaters.type": [
      { "id": "opt_hwh_electric", "label": "1-Electric", "color": "#ef4444", "order": 0 },
      { "id": "opt_hwh_boiler_gas_oil", "label": "2-Boiler (Gas/Oil)", "color": "#f97316", "order": 1 },
      { "id": "opt_hwh_boiler_wood", "label": "3-Boiler (Wood)", "color": "#92400e", "order": 2 },
      { "id": "opt_hwh_district", "label": "4-District", "color": "#6366f1", "order": 3 },
      { "id": "opt_hwh_heat_pump_annual_cop", "label": "5-Heat Pump (Annual COP)", "color": "#10b981", "order": 4 },
      { "id": "opt_hwh_heat_pump_monthly_cop", "label": "6-Heat Pump (Monthly COP)", "color": "#14b8a6", "order": 5 },
      { "id": "opt_hwh_heat_pump_inside", "label": "7-Heat Pump (Inside)", "color": "#0ea5e9", "order": 6 }
    ],
    "hot_water_tanks.type": [
      { "id": "opt_hwt_dhw_heating", "label": "1-DHW and Heating", "color": "#0ea5e9", "order": 0 },
      { "id": "opt_hwt_dhw_only", "label": "2-DHW only", "color": "#14b8a6", "order": 1 }
    ],
    "appliances.type": [
      { "id": "opt_appl_dishwasher", "label": "1-dishwasher", "color": "#0ea5e9", "order": 0 },
      { "id": "opt_appl_clothes_washer", "label": "2-clothes_washer", "color": "#14b8a6", "order": 1 },
      { "id": "opt_appl_clothes_dryer", "label": "3-clothes_dryer", "color": "#f97316", "order": 2 },
      { "id": "opt_appl_fridge", "label": "4-fridge", "color": "#3b82f6", "order": 3 },
      { "id": "opt_appl_freezer", "label": "5-freezer", "color": "#6366f1", "order": 4 },
      { "id": "opt_appl_fridge_freezer", "label": "6-fridge_freezer", "color": "#8b5cf6", "order": 5 },
      { "id": "opt_appl_cooking", "label": "7-cooking", "color": "#ef4444", "order": 6 },
      { "id": "opt_appl_phius_mel", "label": "13-PHIUS_MEL", "color": "#f59e0b", "order": 7 },
      { "id": "opt_appl_phius_lighting_int", "label": "14-PHIUS_Lighting_Int", "color": "#84cc16", "order": 8 },
      { "id": "opt_appl_phius_lighting_ext", "label": "15-PHIUS_Lighting_Ext", "color": "#22c55e", "order": 9 },
      { "id": "opt_appl_phius_lighting_garage", "label": "16-PHIUS_Lighting_Garage", "color": "#10b981", "order": 10 },
      { "id": "opt_appl_custom_electric_per_year", "label": "11-Custom_Electric_per_Year", "color": "#06b6d4", "order": 11 },
      { "id": "opt_appl_custom_electric_lighting_per_year", "label": "17-Custom_Electric_Lighting_per_Year", "color": "#6366f1", "order": 12 },
      { "id": "opt_appl_custom_electric_mel_per_use", "label": "18-Custom_Electric_MEL_per_Use", "color": "#8b5cf6", "order": 13 },
      { "id": "opt_appl_commercial_dishwasher", "label": "21-Commercial_Dishwasher", "color": "#a855f7", "order": 14 },
      { "id": "opt_appl_commercial_refrigerator", "label": "22-Commercial_Refrigerator", "color": "#d946ef", "order": 15 },
      { "id": "opt_appl_commercial_cooking", "label": "23-Commercial_Cooking", "color": "#ec4899", "order": 16 },
      { "id": "opt_appl_commercial_custom", "label": "24-Commercial_Custom", "color": "#64748b", "order": 17 }
    ],
    "equipment.ervs.unit_type": [ /* user-defined; typically [ERV, HRV] but user picks labels */ ],
    "equipment.ervs.manufacturer": [ /* user-defined */ ],
    "fans.type": [ /* user-defined; option key is "fans.type", not "equipment.fans.fan_purpose" or "fan_purpose" — see `FAN_TYPE_OPTION_KEY` in `document.py` */ ]
  }
}
```

Properties of the document shape:

- **Catalog values inlined; segments reference materials by ID.**
  - **Frames / glazings** (aperture side) are still inlined per
    aperture-element. Frame/glazing reuse within a project is rare
    (each aperture-type's frames are typically unique to that type).
  - **Materials** (envelope side) live in `tables.project_materials[]`
    once per unique product per project. Segments reference them by
    `project_material_id`. Picking the same catalog material into
    multiple segments de-duplicates onto a single
    `project_materials` row (Q-ENV-2). This separation lets the
    same product carry one datasheet (the QA submittal) and one
    spec-status across many uses. Site-photo refs remain stored on
    assembly segments, while the Materials UI groups them into one
    upload slot per material per assembly to avoid duplicate slots
    when one assembly repeats the same material across segments.
- **`catalog_origin` is informational metadata** — used by the
  refresh-from-catalog UX (§7.4), not for live resolution. A pick
  is a copy; the project's values do not change when the catalog
  changes upstream.
- **Datasheets are never in the catalog** (Q-ENV-2.1). Catalog rows
  carry product specs only (conductivity, density, etc.); the
  per-project datasheet is a QA artifact submitted by the design
  / construction team on each project. See auto-memory
  `qa_principle_per_project_datasheets.md`.
- **Stable IDs.** Every entity has a ULID-style id (`asm_…`,
  `lyr_…`, `seg_…`, `pmat_…`, `apt_…`, `aptel_…`, `rm_…`,
  `tb_…`, `fan_…`, `pmp_…`, `erv_…`, `opt_…`).
  Browser-created document rows generate final ids in the frontend
  before optimistic display; the server validates prefix, shape, and
  table-local uniqueness, then preserves them. Server/admin import
  scripts may also generate ids. There is no `tmp-` id remapping phase
  for v1 document rows. Stable IDs are the unit of reference for
  JSON-Patch operations (§8.3). They also matter for single-select
  option references — rows hold `option_id` strings, never labels, so
  user-driven option renames are non-destructive.
- **Asset URLs by reference.** Datasheets, site photos, and
  thermal-bridge simulation files stay in object storage; the
  document holds asset ids that the API resolves to signed URLs
  at read time through the `project_assets` backbone (§6.5).
  Asset endpoints are designed to be LLM-callable from day 1 (§10).
- **Tables, not entity tree.** The top level is `tables.{
  assemblies, project_materials, apertures, rooms,
  thermal_bridges, equipment, manufacturer_filters, assumptions, ... }`.
  New table types plug in by adding to `tables`. Per-table JSON
  download is a keyed slice of this shape, e.g. `{ "rooms": [...] }`.
- **Registered table contracts.** Generic saved/draft table routes are
  backed by `backend/features/project_document/tables/registry.py`.
  Each editable table adds one registered contract that owns payload
  validation, response serialization, document replacement, row
  extraction for downloads/MCP, diff extraction, and table-schema
  endpoint metadata. Unsupported table names fail through the registry
  with `document_table_not_found`; they are not handled by per-route
  branches.
- **User-defined column options live alongside data**
  (V2 NEW per US-Builder-Tables criteria 16–17). Single-select
  columns (e.g. `rooms.floor_level`, `rooms.building_zone`,
  `thermal_bridges.type`, `pumps.device_type`, `fans.type`) draw their
  option list from a top-level `single_select_options` keyed by
  `<table_path>.<column_key>`. Each option carries a stable
  `id`, `label`, `color`, and `order`. **Sort follows
  `order`, not label** — reordering options reorders table data
  (AirTable parity, POC §4.3). Option lifecycle is explicit:
  rename and reorder are non-destructive; duplicate labels are
  rejected after trim + case-insensitive comparison; delete of a
  referenced option either clears nullable cells after confirmation or
  is blocked for required cells until the user reassigns or merges;
  merge rewrites source `option_id` references to the target option in
  one semantic write op; missing option ids render as a warning and
  block Save until cleared or reassigned.
- **Pydantic-validated.** `ProjectDocumentV1` defines the canonical
  shape and validation rules; the server rejects malformed bodies
  on write. The sketch above is illustrative — fields may be
  added by additive amendments without bumping `schema_version`.

> **History note (2026-05-10).** An earlier draft of this sketch
> inlined the material directly inside each segment with
> `specification_status` and `datasheet_asset_ids` at the segment
> level. That model lost the "one datasheet per product per
> project" QA invariant: a wall using XPS in five segments would
> require five datasheet uploads. Q-ENV-2 (resolved 2026-05-10)
> introduced `tables.project_materials[]` to fix this. Earlier
> drafts of this PRD that show the inlined shape are superseded.

### 6.3 Project-scoped non-catalog tables

Space-Types, Rooms, fans, pumps, ERVs, and similar live entirely inside the document.
No relational shadow. Schema and route behavior for each table are
defined under `backend/features/project_document/tables/` as a
registered Pydantic-backed contract. Adding a new table type is a code
change (table contract + frontend column config), not a schema
migration or a new route/service branch.

Current Spaces contract:

- `tables.space_types` is a FieldDef-capable table envelope with
  project-local rows. Its built-ins are `name` displayed as
  **Display Name** (the pinned identifier) and `record_id` displayed as
  an ordinary **Tag** field. Space-Types are not pre-seeded; each
  project defines its own list. (The record-identity-model refactor,
  schema v8, flipped these roles: `name` was "Name", `record_id` was
  the pinned "Tag". See §6.6.10.)
- Neither the Display Name nor the Tag is unique-constrained, and no
  hard block remains: a duplicate Display Name or Tag surfaces only as
  the non-blocking warning chip, and a named row no longer requires a
  Tag. The Display Name is optional, so a Tag-only row renders a blank
  pinned cell without error. Only the hidden `row.id` is enforced
  unique (§6.6.10).
- The Rooms → Space-Type picker and reverse pills resolve a row's label
  as Display Name (`name`) → Tag (`record_id`) → hidden row id.
- Rooms include a built-in `linked_record` FieldDef named
  **Space Type** with field key `space_type_id`,
  `target_table_path: ["space_types"]`, and `max_links: 1`. Values
  live in the row's `custom_links` bag, not in a typed row column.
- Deleting Space-Type rows clears matching Rooms `space_type_id` links
  during the Space-Types replace mutation. There is no cross-table row
  delete cascade.

For tables with a corresponding global catalog (fans, pumps, ERVs), the
"add row" UI offers two paths: pick from catalog (copies values in) or
hand-enter (no catalog_origin). Identical to how Material works for
Assembly Segments.

### 6.4 Query / index / reporting posture for MVP

Decision confirmed 2026-05-11: defer document-side query/index/reporting
infrastructure for MVP.

V2 v1 does **not** add generated columns, GIN indexes, sidecar search
tables, relational shadows of project document tables, cross-project
reporting, or precomputed catalog-drift indexes. The saved
`project_versions.body` JSONB document remains the project data source of
truth, and MVP reads are scoped to one project/version at a time.

MVP query behavior:

- Dashboard metadata, status state, action logs, HBJSON files, assets,
  users, tokens, and catalog records are normal relational tables because
  they are platform metadata or global data, not project-document table
  shadows.
- Project table screens read from the saved document or the active draft,
  then slice/filter/sort through Pydantic/application code for the current
  project/version.
- Diff summaries, catalog drift checks, asset usage/orphan detection, and
  downloads are computed on demand for the current project/version. They
  are not pre-indexed in MVP.
- Cross-project questions such as "which projects use Walltite ECO?" stay
  out of scope until a real workflow needs them.

Revisit after MVP if one of these happens: typical project JSON exceeds
~5 MB, table-slice or draft-save latency becomes noticeable in manual
testing, catalog drift checks feel slow on real projects, or a recurring
cross-project reporting workflow appears. At that point, add measured
fixture budgets before choosing generated columns, GIN indexes, or a
sidecar search table.

### 6.5 Asset backbone

Decision confirmed 2026-05-11: use one generic project asset backbone
for every uploaded file. Feature-specific file surfaces attach metadata
to that backbone; they do not invent separate upload/download paths.

Canonical storage table:

```sql
project_assets (
    id                    TEXT PRIMARY KEY,
                          -- server-generated asset_<ULID>
    project_id            UUID NOT NULL REFERENCES projects(id),
    asset_kind            TEXT NOT NULL,
                          -- v1: 'datasheet' | 'site_photo' | 'hbjson' |
                          --     'simulation_file' | 'export_bundle' | 'epw' |
                          --     'stat' | 'ddy' | 'other'
                          -- `attachments.md` §A2 maps each kind to its
                          -- referencing core fields. No generic
                          -- `attachment` kind exists in v1 because there
                          -- is no user-extensible attachment surface.
    object_key            TEXT NOT NULL UNIQUE,
                          -- R2 key, e.g.
                          -- projects/{project_id}/assets/{asset_id}/file.pdf
    original_filename     TEXT NOT NULL,
    display_name          TEXT NOT NULL,
    content_type          TEXT NOT NULL,
    size_bytes            BIGINT NOT NULL,
    content_hash_sha256   TEXT NOT NULL,
    r2_etag               TEXT,
    upload_status         TEXT NOT NULL DEFAULT 'pending',
                          -- 'pending' | 'uploaded' | 'failed'
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by            UUID NOT NULL REFERENCES users(id),
    uploaded_at           TIMESTAMPTZ,
    deleted_at            TIMESTAMPTZ,
    deleted_by            UUID REFERENCES users(id),
    metadata              JSONB NOT NULL DEFAULT '{}'::jsonb
)
CREATE INDEX ON project_assets (project_id, asset_kind)
  WHERE deleted_at IS NULL AND upload_status = 'uploaded';
CREATE INDEX ON project_assets (project_id, content_hash_sha256)
  WHERE deleted_at IS NULL;
```

Rules:

- Uploaded file bytes are immutable. New file content means a new
  `project_assets` row and a new R2 object.
- Project documents store only asset ids, e.g.
  `project_materials[].datasheet_asset_ids[]`,
  `project_glazings[].datasheet_asset_ids[]`,
  `project_frames[].datasheet_asset_ids[]`,
  `assembly.segments[].photo_asset_ids[]`,
  `equipment.<table>.datasheet_asset_ids[]`, and
  `thermal_bridges.rows[].pdf_report_asset_ids[]`.
- HBJSON files use the same `project_assets` row with
  `asset_kind = 'hbjson'`; `project_hbjson_files` is a subtype
  metadata table keyed to `asset_id` for viewer labels, notes, optional
  `project_version_id`, and cached geometry/extraction fields (§11.4.2).
- Uploads are direct-to-R2 through short-lived signed PUT URLs. The API
  creates a pending asset row, returns the signed upload URL, and marks
  the asset `uploaded` after the client/agent completes the upload.
- Downloads are short-lived signed GET URLs. APIs never expose R2
  credentials or durable public object URLs.
- Viewers may resolve signed download/view URLs for assets that
  are referenced by public project surfaces. They cannot create, rename,
  attach, detach, or delete assets.
- MCP tokens require `asset:read` to resolve signed download URLs and
  `asset:write` to attach / detach already-uploaded assets through draft
  operations. Browser/REST currently owns direct upload intent and
  complete-upload routes.
- Content-hash dedup is advisory in MVP: if an uploaded file's
  `(project_id, asset_kind, content_hash_sha256)` already exists, the
  API returns the existing asset plus a `duplicate_of` warning instead
  of silently creating a second active asset.
- "Delete" in a material/photo UI first means **detach from the active
  draft** by removing the asset id from the relevant array. The asset
  row remains available to older saved versions and other references.
- Asset hard purge is a background GC concern. A file can be purged only
  when it is soft-deleted or failed/pending-expired **and** no saved
  version or active draft references its asset id. Default retention for
  purge candidates is 90 days.

#### 6.5.1 `metadata` JSONB shape

The `metadata` column is the kind-specific escape hatch. v1 keys used
by the attachment pipeline (`attachments.md`):

```jsonc
{
  "thumbnail_object_key": "projects/{pid}/assets/{aid}/thumb.png",
  "thumbnail_status": "ready" | "pending" | "failed" | "na",
  "thumbnail_failure_reason": null | "render_timeout" | "render_error" | ...,
  "page_count": 12,            // PDFs only
  "image_dimensions": [w, h]   // images only
}
```

Thumbnails are server-generated as a FastAPI background task on
`complete-upload` (`pypdfium2` for PDFs, `Pillow` for images). HBJSON
and unknown types render with a generic glyph and carry
`thumbnail_status = "na"`. Full pipeline contract:
`attachments.md` §A7.

#### 6.5.2 Cross-reference

The fixed v1 roster of attachment-capable core fields, the per-field
caps, the upload UX, and the save/version invariants live in
`attachments.md`. This section owns the row schema only.

### 6.6 Field-config registry on project-document tables

Project-document tables (Rooms, ERVs, Pumps, Fans, Thermal Bridges, ...)
carry a **unified field-config registry**: every field on the table —
whether feature-author-declared ("built-in") or user-created ("custom")
— is a persisted `TableFieldDef` entry. Editors may add their own
fields per project version and may also rename / retype / formula-edit
built-in fields whose locks permit it.

Catalog tables (`catalog_materials`, frame, glazing) are **not** field-
config-capable in v1 — catalog stability is foundational and revisited
post-v1. Implementation plan: `planning/archive/dated/2026-06-04/editable-fields/PRD.md`.

The contract gates below are the durable record of decisions
plan-31 §P3 made about identity, shape, validation timing, and export
shape. Phase-specific implementation lives under
`planning/archive/dated/2026-06-04/editable-fields/phases/`, with completed predecessor
plans under `planning/archive/dated/2026-06-04/editable-fields/archive/complete/`.

#### 6.6.1 Table envelope shape

Every field-config-capable table carries `{ field_defs, rows }`:

```jsonc
"tables": {
  "rooms": {
    "field_defs": [ /* TableFieldDef[] — built-in + custom */ ],
    "rows": [
      {
        "id": "rm_...",
        "floor_level": "opt_...",            // locked-type built-in single-select; nullable
        "building_zone": "opt_...",          // same
        "icfa_factor": 0.85,                 // locked-type built-in number
        "erv_unit_ids": [],
        "catalog_origin": null,
        "notes": null,
        "custom_values": {                   // mutable-type built-ins + custom values
          "number": "101",
          "name": "Master Bedroom",
          "num_people": 2,
          "num_bedrooms": 1,
          "cf_01HX...": "needs paint"
        },
        "custom_links": {
          "space_type_id": ["st_..."]         // built-in linked_record; max one Space-Type id
        }
      }
    ]
  },
  "space_types": {
    "field_defs": [ /* name = "Display Name" (pinned identifier), record_id = "Tag" (ordinary), plus custom fields */ ],
    "rows": [
      {
        "id": "st_...",
        "custom_values": {
          "name": "Apartment",            // Display Name — pinned identifier (§6.6.10)
          "record_id": "APT"              // Tag — ordinary, non-unique
        },
        "custom_links": {}
      }
    ]
  }
}
```

Rules (post-Phase 1b):

- **Mixed storage.** Locked-type built-ins (`field_type` cannot be
  user-changed) keep typed Pydantic columns so domain invariants
  (`ge=0`, `le=1.0`, `opt_*` pattern, `phase ∈ {1, 3}`) survive.
- **Mutable-type built-ins** (whose `field_type` lock is absent) and
  **all custom fields** store their values in the row's
  `custom_values` dict, keyed by `field_key`.
- The persisted `field_defs` list is the source of truth for
  `display_name`, `field_type`, `config`, `description`, and
  `formula_config`. The feature seed only contributes:
    - `locked` arrays — render-time overlay, NOT persisted (see §6.6.2);
    - the canonical ordered list of built-in `field_key`s — drives the
      schema fingerprint's built-in slice.
- **Current schema-version contract:** the project-document schema was
  squashed to a clean baseline once during pre-launch dev-only churn,
  and has bumped forward several times since
  (`CURRENT_PROJECT_DOCUMENT_SCHEMA_VERSION`, currently `8`, `Literal[8]`
  on `ProjectDocumentV1.schema_version` — `backend/features/project_document/document.py`).
  Each bump documented there (Space-Types promoted to a top-level table,
  the record-identity model, Heat Pumps' four-leaf-table consolidation,
  shared Datasheet fields on Electric Heaters/Ventilators, aperture
  glazing/frame flattening to `project_glazings`/`project_frames`,
  Documentation-tab site-photo/waiver fields, etc.) went through the beta
  schema-evolution lane: dict-to-dict read-time upgraders, committed
  fixture snapshots, the audit CLI, and the schema-bump checklist. This
  is a live, standing mechanism, not a one-time pre-deploy event — see
  `save-versioning.md` for the read-time upgrade call path. Invalid
  bodies still surface through the read-safe envelope. (Note: the
  in-code version-history comments in `document.py` are not fully
  chronological/monotonic — some describe pre-squash version numbers
  retained as historical notes — so treat the constant's current value
  as authoritative over the comment numbering.)
- **A purely additive nullable field does NOT bump `schema_version`, but
  it does trip two guards.** Adding an optional field with a `None`
  default to a document model (e.g. `ProjectMaterial`'s
  `air_permeance_l_s_m2_at_75pa`, 2026-07-26) needs no upgrade step:
  bodies written before it existed validate unchanged and pick up the
  default, so there is nothing for a dict-to-dict upgrader to do. Two
  things still fail and must be regenerated deliberately, not reflexively:
    1. `tests/project_document_schema/schema_fingerprint.json` — the
       fingerprint hashes `ProjectDocumentV1.model_json_schema()`, so any
       field changes it. It is a tripwire meaning "decide whether this
       needs a version bump", not an assertion that one is required.
    2. The committed corpus snapshots under
       `tests/project_document_schema/fixtures/v*/expected/` — the new key
       serializes into every affected row.

  Before accepting the regenerated snapshot, diff it and confirm the
  change is *only* the added key. If anything else moved, the change was
  not additive and does need a version bump.
- **Record links** store values in
  `custom_links: dict[str, list[str]]` on every FieldDef-capable row. The
  storage model admits `CustomFieldType.linked_record` and does not use typed
  row columns for links such as Rooms-to-Space-Types.
- **Record-linking read overlays** keep storage normalized on
  `custom_links` and adds a read-only inverse overlay to table slice
  responses/download envelopes. The overlay is not persisted on row
  models. Current Rooms/Pumps responses expose top-level
  `inverse_links`, `inverse_link_fields`, and
  `inverse_links_fingerprint`; JSON table envelopes attach per-row
  `inverse_links` for exports. Write concurrency still uses the
  document-level `version_etag` / `draft_etag`.
- **Space-Types** live in `tables.space_types` with Tag/Name FieldDefs. Rooms
  expose a built-in `space_type_id` linked-record FieldDef targeting
  `["space_types"]`; Space-Types table-slice responses/download envelopes expose
  inverse Rooms links.
- **Row identity** uses the descriptive `name` field as the pinned
  **Display Name** identifier on every FieldDef-capable table and treats
  `record_id` as an ordinary **Tag** field. Hidden `row.id` uniqueness is
  universal. See §6.6.10.

#### 6.6.2 `TableFieldDef` shape

```jsonc
{
  "field_key": "number",              // identity slot; "cf_*" for customs, stable slug for built-ins
  "display_name": "Number",
  "field_type": "short_text",         // see §6.6.3
  "config": { /* type-specific */ },
  "description": null,                // optional, plain text, ≤ 280 chars
  "default": "",                      // seed default; coerced into rows on first save
  "origin": "built_in",               // "built_in" | "custom"
  "created_at": "2026-05-26T...",
  "created_by": "user_..."            // null only for fixtures / built-in seeds; API/MCP path requires real user id
}
```

**Identity gate (Q-F10).** The stored `field_key` is the system of
record for every read/write surface: `CellWrite.fieldKey`,
`WriteOp.fieldKey`, formula dependency refs, persisted `ViewState`
column ids, and `custom_values` dict keys. Renames mutate
`display_name`; they never touch `field_key`. Built-ins use a stable
code-declared slug (`"number"`, `"name"`, `"floor_level"`, …); customs
use a `cf_*` ULID-style id minted at creation time. Display names must
never be used for cell writes, persisted view-state ids, or formula
references.

**Locks are not persisted (Q-F9).** Each `FieldDef.locked` array is a
render-time overlay layered on at load from the feature seed. Stored
attribute *values* survive lock-list code changes; the lock controls
only what the user can edit next.

#### 6.6.3 Field types — v1 closed set

| `field_type` | Notes |
|---|---|
| `short_text` | Single-line text. |
| `long_text` | Multi-line text; truncated in cell, expands in popover editor. |
| `number` | SI semantics; per-field `precision` in config. **Unit dimension deferred** — start unitless to avoid coupling to the IP/SI machinery in v1. |
| `url` | URL-validated; renders as a link. |
| `single_select` | Options live in the existing `single_select_options` map under `<table_path>.<cf_id>` (see §6.6.4). Same lifecycle as core single-select option lists. |
| `color` | Hex color value normalized by the backend; used for row color fields and color-cell UI. |
| `formula` | Read-only computed value. AirTable-style `{Display Name}` syntax parsed to a typed AST with ids resolved at commit. The grammar supports the `&` binary text-concatenation operator at the same precedence as `+` / `-`, left-associative; scalar operands coerce to text (`null` → `""`, text unchanged, finite numbers formatted through the shared number-to-text formatter, booleans as `true` / `false`). `&` formulas infer `result_type: "text"` and round-trip through the same frontend/backend parser, resolver, evaluator, and corpus parity tests as `concat(...)`. Record-linking Phase 3 adds backend row-set primitives `linked("field_key")` and `linked_from(table.path, "field_key")` with `count` / `sum` / `avg` rollups into the same `rows_computed` / `computed` overlay; backend document-level cross-table cycle validation is in place, while frontend authoring remains tracked in `planning/archive/dated/2026-06-09/record-linking/phases/phase-03-rollups.md`. See plan-13 §4.4 for base grammar, parity, and resource limits. |
| `linked_record` | Stores target row ids in `custom_links[field_key]`; config declares the target table path and link cardinality. Display uses linked-record chips plus inverse-link overlays on read paths. |

Future types (date, attachment, cross-table lookup beyond linked records, and
additional cross-row aggregations) are out of scope for v1; see plan-13 §6.

#### 6.6.4 Option lists for single-select fields

Single-select options (built-in and custom) live under the top-level
`single_select_options` map (§6.2) keyed by
`single_select_options["<table_path>.<field_key>"]`. Built-in single-
selects use the built-in slug (e.g. `"rooms.floor_level"`); custom
single-selects use the `cf_*` id (e.g. `"rooms.cf_01HX..."`). The
option shape, rename / reorder / delete / merge lifecycle, and
`option_id`-by-reference rule are identical across built-in and
custom. Renaming a field never touches the option-list key because the
key is the `field_key`, not the display name.

> **Catalogs use a parallel store, not this map.** The shared *catalog* tables
> (materials / frame-types / glazing — `DATA_STORAGE.md` §1, class ①) are global
> app data, not project documents, so their single-select vocabularies live in a
> relational `catalog_field_options` table keyed `(catalog_table, field_key)`,
> **storing the label string** (the catalog row stores the label too). Same
> `{id,label,color,order}` option shape and the same rename/merge lifecycle —
> just a relational store instead of the document JSON map. See
> `planning/archive/dated/2026-06-23/window-frames-catalog-enums/`.

#### 6.6.5 Validation timing

Custom-field validation is **immediate at draft mutation acceptance,
not deferred to Save** (D16). The backend rejects malformed schema
mutations and malformed custom-cell writes before they reach the
draft buffer; Save re-validates the full document as a final gate.
See `save-versioning.md` §8.3 for the full draft-validation rule.

#### 6.6.6 Export / download shape

Source values and computed formula outputs are kept **distinct** on
read surfaces (D3). Stored rows carry source values in typed columns
(locked-type built-ins) plus the `custom_values` bag (mutable-type
built-ins + customs):

```jsonc
{
  "id": "rm_...",
  "floor_level": "opt_...",                  // nullable
  "icfa_factor": 0.85,
  "custom_values": { "number": "101", "name": "Master Bedroom", "cf_01HX_notes": "needs paint" }
}
```

Project-JSON downloads and MCP reads may inline computed formula
values, but they live in a separate `computed` overlay keyed by
`field_key` so consumers can ignore or strip them on round-trip:

```jsonc
{
  "rooms": {
    "field_defs": [ /* TableFieldDef[] */ ],
    "rows": [
      {
        "id": "rm_...",
        "floor_level": "opt_...",            // nullable
        "custom_values": { "number": "101", "name": "Master Bedroom" },
        "computed": { "cf_01HX_label": "101 - MASTER BEDROOM" }
      }
    ]
  }
}
```

Inbound writes that include `computed` are rejected or stripped —
formula fields remain write-protected even though their values are
visible in read surfaces.

#### 6.6.7 Registered table contract extension

Every field-config-capable table registers a single contract in
`backend/features/project_document/tables/registry.py` rather than
introducing table-specific branches in routes or services. Each opt-in
table declares:

- `table_key` and JSON document path (including nested paths like
  `equipment.pumps`);
- row model and table-envelope model (`{ field_defs, rows }`);
- accessors for reading and replacing `field_defs`;
- accessors for reading and setting a row's `custom_values` dict;
- the canonical built-in `field_key` order (for the fingerprint's
  built-in slice and the field-key registry);
- the `single_select_options` namespace for option lists (§6.6.4);
- JSON Schema slug and per-table schema endpoint metadata;
- download / diff / MCP / table-query field discovery;
- schema-mutation apply and validate functions.

Rooms wires the full schema-mutation pipeline. Pumps is storage-only
in Phase 1b; its full capability lands with the record_id /
catalog-rollout phases.

#### 6.6.8 JSON Schema regression on mutable-type built-ins

The published JSON Schema (`/api/v1/schemas/...`) advertises
mutable-type built-in fields (e.g. Rooms' `number`, `num_people`) under
the `custom_values` union shape (`str | int | float | bool | null`)
rather than the older tight types (`integer >= 0`, etc.). This is an
**accepted trade-off** in exchange for AirTable-parity field-config
editing (plan-31 §P0.1 / §P2.3). LLM / MCP agents querying the schema
get an accurate view of mutable-type fields' wire shape; per-field
domain invariants only survive on fields whose `field_type` lock is
declared in the feature seed.

#### 6.6.9 `field_type` conversion policy matrix

`changeType` and the `editFieldBundle` field-type change branch
consult a closed `(from_type, to_type) -> policy` matrix to decide
how per-row values are migrated. Pairs absent from the matrix are
forbidden. The matrix lives in
`backend/features/project_document/mutations/models.py::CONVERSION_MATRIX`
and is mirrored byte-for-byte by the frontend.

| Source ↘ Target → | `short_text` | `long_text` | `number` | `url` | `single_select` | `formula` |
|---|---|---|---|---|---|---|
| `short_text` | n/a | lossless | lossy | lossy | create_options | **discard_then_author** |
| `long_text` | lossy | n/a | lossy | lossy | create_options | **discard_then_author** |
| `number` | lossless | lossless | n/a | — | — | **discard_then_author** |
| `url` | lossless | lossless | — | n/a | — | **discard_then_author** |
| `single_select` | substitute_labels | substitute_labels | substitute_labels | — | n/a | **discard_then_author** |
| `formula` | **lossless** (snapshot) | **lossless** (snapshot) | **lossy** (snapshot + parse) | **lossy** (snapshot + URL check) | **create_options** (materialize from snapshot) | n/a |

Policy semantics:

- **lossless** — every non-empty source row coerces without loss.
- **lossy** — coercion may fail per row; failed rows fall into the
  preflight `incompatible` set and require `acknowledge_destructive`
  to clear.
- **create_options** — `text → single_select`: enumerate distinct
  trimmed source values into a new option list (capped at 50, overflow
  rows surface as incompatibles).
- **substitute_labels** — `single_select → text/number`: substitute the
  option label for the option id, then run the standard coercion.
- **discard_then_author** — `primitive → formula` (Phase 3 addition):
  the conversion drops every stored cell value; the user authors a
  fresh formula source in the same gesture via
  `EditFieldBundleMutation.formula_source`. Non-empty rows surface as
  destructive incompatibles for ack tracking.
- **formula → primitive** (Phase 3 addition) — re-evaluate the live
  document one last time, snapshot each row's computed value into
  `custom_values[field_key]` coerced to the target type, drop the
  `formula_config` from the FieldDef. Error overlays
  (`{"error": "missing_ref"}`) snapshot as `None` and fall into the
  incompatible set so the user acks the clear.

`field_type`-locked built-ins (PRD §P5; e.g. Rooms `floor_level`,
`building_zone`, `icfa_factor`) reject every `changeType` regardless
of matrix coverage with the `custom_field_field_type_locked` error
code — the lock list lives on `TableFieldRegistry.field_type_locked_keys`
and enforces the frontend lock defense-in-depth against MCP / hand-
crafted writes.

The `changeType` audit payload includes `row_changes: list[{row_id,
before, after}]` for every row whose value changed (capped at 100
entries with a `row_changes_truncated: True` flag past the cap), so
discards and lossy conversions are recoverable from the action log
within the audit retention window.

#### 6.6.10 Row identity model

Every FieldDef-capable table separates three concerns, mirroring the
Honeybee model (HB `identifier` ↔ hidden `row.id`; HB `display_name` ↔
the Display Name column):

| Layer | Backing field | Unique? | User-visible? | Owns |
|---|---|---|---|---|
| Hidden key | `row.id` (`rm_`, `pmp_`, `st_`, `tb_`, `fan_`, …) | **Yes** — enforced on every table | No | Identity, linked-record targets, `custom_links`, formula deps |
| **Display Name** | the descriptive `name` field (the `{Number} — {Name}` formula on Rooms) | **No** — never constrained | Yes — the pinned identifier column | The readable human handle; carries the duplicate-warning chip |
| **Tag** | the former identifier (`record_id` field key) | No | Yes — ordinary column | Nothing structural; a normal code field |

Rules:

- **The hidden `row.id` is the only enforced-unique identity**, and that
  guard is now **universal**: `validate_table_row_ids` runs over every
  table listed in `generic_table_row_ids`
  (`backend/features/project_document/_validators.py`) — Rooms, the
  equipment tables, Thermal Bridges, and Space-Types — not just the
  subset that previously had it.
- **No table hard-blocks a duplicate user-facing label.** Both the Heat
  Pumps "Duplicate tag within table" enforcement and the Space-Types
  duplicate-Tag + "named row requires a Tag" enforcement were removed.
  Duplicate Display Names (and Tags) surface only as the non-blocking
  warning chip; empty / whitespace values never warn.
- **The pinned identifier is a render concern, not a persisted field.**
  It is declared per-table on the frontend column
  (`DataTableColumnDef.isIdentifier`), not as a backend `TableFieldDef`
  attribute. Pinning to slot 0 and the duplicate chip are pure render
  behavior the backend never performs, so the persisted schema
  fingerprint and migration surface stay unchanged. See
  `context/technical-requirements/data-table.md` § *Identifier Column*.
- **Stable field keys are unchanged.** `name` and `record_id` keep their
  field keys; only the labels (`display_name`), the identifier *role*,
  and the universal `row.id` guard changed. `RECORD_ID_FIELD_KEY` lives
  on as the key for reading the demoted Tag value, not as a pin target.
- **Forward compatibility.** Display Name gives a clean 1:1 mapping for
  the eventual honeybee-ph round-trip (`row.id` → HB `identifier`;
  Display Name → HB `display_name`). This is naming-only; no export
  wiring ships here.

Full contract and rationale:
`planning/archive/dated/2026-06-17/record-identity-model/PRD.md`.

## 7. Catalog (bookshelf model)

### 7.0 Catalog roster

V2 v1 ships **three catalogs**, all global and shared across projects:

- **Materials** (assembly layer materials)
- **Window-Frame Elements**
- **Window-Glazing**

Future catalogs (post-v1, code-and-deploy events; see US-2 for the
full roster):

| Catalog | Sub-types stored as `sub_category` column |
|---|---|
| ERV units | — |
| Pumps | — |
| Fans | extract-for-trash, kitchen, laundry, other |
| Appliances | fridge, dishwasher, etc. |
| Hot-Water Heaters | heat-pump, direct-elec, gas |
| Heat-Pumps (heating/cooling) | — |
| Direct-Elec Heaters | backup unit-heaters |
| Boilers | gas, oil, elec |

All catalogs follow the same data-model pattern (§7.2), the same
bookshelf semantics (§7.1), and the same per-project refresh UX
(§7.4). One UI component family covers them all.

### 7.1 Mental model

The catalog is a **curated starting library**. When a user picks a
catalog entry into a project, the values are **copied** into the project
document. The project from then on owns its copy. Catalog edits do not
propagate to projects automatically.

A `catalog_origin` block on each copied entry records where it came from
(table, record id, version id, synced_at, local_overrides) so the
**refresh-from-catalog** UX can show catalog drift, preserve intentional
project-specific edits, and offer per-entry refresh.

### 7.2 All three catalogs are flat — no versioning

**Superseded design note.** Earlier drafts of this section described an
identity-plus-versions shape (a `catalog_*` identity row referencing a
`catalog_*_versions` row via `current_version_id`, so e.g. "Skyline
Ridge frame, 2024 spec" and "Skyline Ridge frame, 2026 spec" could
coexist as two versions of one identity row). That shape was dropped in
the flatten migrations — materials in `20260603_0015`, glazing types in
`20260604_0016`, frame types in `20260604_0017` — before any of the
three catalogs shipped with the versioned shape in production. **All
three catalogs (`catalog_materials`, `catalog_frame_types`,
`catalog_glazing_types`) are flat single-table rows today**, matching
§6.1. There is no `catalog_*_versions` table, no `current_version_id`,
and no "new version" flow anywhere in the catalog UX.

```sql
catalog_frame_types (
    id              TEXT PRIMARY KEY,   -- AirTable-shaped rec id; see §7.2.1
    name            TEXT NOT NULL,
    manufacturer, brand, use, operation, location, mull_type,
    prefix, suffix, material, width_mm, u_value_w_m2k, psi_g_w_mk,
    psi_install_w_mk, color, source, comments, datasheet_url,
    deleted_at      TIMESTAMPTZ,
    created_at, created_by, updated_at, updated_by
)

catalog_glazing_types (
    id              TEXT PRIMARY KEY,   -- AirTable-shaped rec id; see §7.2.1
    name            TEXT NOT NULL,
    manufacturer, brand, suffix, u_value_w_m2k, g_value, color,
    source, comments, datasheet_url,
    deleted_at      TIMESTAMPTZ,
    created_at, created_by, updated_at, updated_by
)

-- catalog_materials: see the nine-field list already given in §6.1 /
-- the callout that used to live here; identical flat shape.
```

(Full column lists: `backend/alembic/versions/20260624_0001_baseline.py`.)
There is no `catalog_audit_log` table; catalog audit writes go to
`user_action_log` (§6.1).

#### 7.2.1 Catalog id format (TB-08.a)

Catalog **record** ids use the AirTable shape: literal prefix `rec`
followed by 14 base62 (`[A-Za-z0-9]`) characters. The format is uniform
across all three v1 catalogs (`catalog_materials`,
`catalog_frame_types`, `catalog_glazing_types`) and is used for both
imported V1/AirTable rows and net-new V2-created rows. Choosing the
same shape lets V1/AirTable imports drop in as a literal
`INSERT … id = airtable_record_id` with no remapping table, and lets
legacy cross-references (e.g. V1 `aperture_element_frame.material_id`
→ catalog material) resolve unchanged after import.

There is no catalog **version** id format — the `matv_` / `framev_` /
`glazingv_` prefixes described in earlier drafts belonged to the
version-row shape dropped per §7.2 and were never used in a shipped
schema.

Document-level entity ids (`asm_<ULID>`, `pmat_<ULID>`, `win_<ULID>`,
`winel_<ULID>`, `rm_<ULID>`, etc.) keep their existing per-entity-type
prefixes; they are project-document internal and are not imported from
AirTable. The catalog id format applies only to the catalog identity
rows.

The shared id generator lives in `backend/features/catalogs/_shared.py`
(`new_catalog_record_id`). New catalogs added in future slices must
reuse it rather than inventing per-catalog id schemes.

### 7.3 Catalog UX

- **List / detail / edit views** for each catalog table.
- **In-place edit** directly on the flat row for any field, including
  what earlier drafts called "new version" changes (manufacturer
  reformulation, new datasheet) — there is no separate version row to
  create. Audit-logged to `user_action_log`.
- **Soft delete** (`deleted_at`) with a reactivate action
  (`POST /{id}/reactivate`, §9.8). Rows are never hard-deleted.

### 7.4 Refresh from catalog

A project version's editor offers, per copied entry, a "refresh from
catalog" gesture:

- UI surfaces "the catalog now says X, your project says Y" diff.
- User chooses: keep mine, take catalog's, edit a third value.
- Refresh is per-entry; no bulk auto-refresh in v1.
- Field-level local overrides are tracked in
  `catalog_origin.local_overrides` as field keys. Inline edits to a
  copied catalog field add that field key to `local_overrides`.
- In the refresh dialog, fields in `local_overrides` are tagged
  "You edited this" and default to **Keep mine**. Other changed fields
  default to **Take catalog**.
- Saving the refresh dialog requires an explicit choice for every
  changed field. It writes chosen values into the draft, updates
  `catalog_origin.catalog_version_id` to the current catalog version,
  sets `synced_at = now()`, and in the V2 v1 MVP preserves
  `local_overrides` verbatim. Recomputing `local_overrides` from the
  post-refresh field values is deferred until full field-level override
  management ships beyond the `u_value_w_m2k` tracer.
- **Drift is field-only for all three catalogs.** Because all three
  catalogs are flat (§7.2 — there is no version row to compare
  against), `catalog_origin.catalog_version_id` is `null` on new
  origins (the field is kept only so older documents that still carry
  a stamped version id round-trip cleanly — see `CatalogOrigin` in
  `envelope_models.py`). A copied entry is **drifted** iff any compared
  catalog field on the live catalog row differs from the
  bookshelf-copied value on the entry — there is no separate
  version-id branch. A copied entry with `local_overrides.length > 0`
  is **customized** on those specific fields — they default to **Keep
  mine** in the refresh dialog — but the entry as a whole is still
  drifted if anything else differs.

A "show me everything that's drifted or customized from catalog" report
lives in the catalog manager view of a project. In v1, **Review all**
opens this report with per-entry actions; it does not auto-apply
multiple entries.

### 7.5 Catalog-schema migration — post-MVP goal

Decision revised 2026-05-11: defer catalog-schema migration tooling
from MVP. Keep it as a post-MVP architectural goal.

The intended future guarantee is still valid: when a catalog's row
schema evolves after launch (field added, removed, renamed, split,
merged, or re-typed), old project snapshots should continue to
refresh-from-catalog cleanly. That future subsystem will likely mirror
the project-document migration discipline in §10.5: forward-only shims,
golden fixtures, renamed-field metadata, and a corpus drill before a
catalog schema bump.

MVP does **not** ship:

- catalog-row shim chains;
- catalog-schema golden-file corpora;
- production-corpus refresh drills;
- renamed-field diff metadata;
- added/removed/re-typed-field migration UI.

MVP does preserve a cheap future hook:

- Catalog row APIs and copied `catalog_origin` payloads include
  `catalog_schema_version: 1`.
- Refresh-from-catalog compares only current MVP field names.
- Catalog schema changes before post-MVP migration tooling exists are
  treated as code/data migration events that require manual planning.

This keeps the MVP catalog scope proportional to three v1 catalogs
(Materials, Window-Frame Elements, Window-Glazing) while avoiding a
future backfill if catalog schemas later need formal migration support.
