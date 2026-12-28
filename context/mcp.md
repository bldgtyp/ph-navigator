---
DATE: 2026-08-01
TIME: 12:12 EDT
STATUS: ACTIVE MCP CONTRACT
RELATED: context/technical-requirements/llm-mcp-schema.md, context/technical-requirements/save-versioning.md, backend/features/mcp/
---

# PH-Navigator MCP Contract

This is the live MCP reference for PH-Navigator agents. Historical MCP intent
still lives in `context/technical-requirements/llm-mcp-schema.md`; when the two
disagree, this file describes the shipped surface.

## Operating Model

PH-Navigator accepts two MCP bearer-token principals:

- **Project-scoped tokens** remain the least-privilege option for one project.
- **User-scoped agent tokens** apply the same scope strings across every
  project their issuing user can currently access.

Project/asset grants must include `project:read`; tokens that write project data also
include `project:write`. Every project-scoped tool re-checks the current token record at
call time, so revoked or expired tokens fail closed before a write or commit
runs. Both principal types act as their issuing user: read/data tools intersect
token scope with the issuer's current owner-or-`projects.access.all` reach. A
project token adds its fixed project boundary to that intersection. If ownership
is transferred or the issuer loses elevated reach, the next call returns
structured `project_not_found` with `recoverability: "refresh"`.
Delete, restore, and hard-delete are stricter: they re-check the issuer and
remain owner-only even when the issuer holds all-project reach.

`catalog:read` permits user-scoped tokens to read the shared active material,
frame, and glazing catalogs and session metadata through `/api/v1/desktop` (see
[`technical-requirements/api.md`](technical-requirements/api.md#desktop-catalog-reads)).
A device request may use only `["catalog:read"]`; this grants no project or
asset access and does not change the project `READ_ONLY_SCOPES` default.
Project/asset scopes still require `project:read`, including when combined
with `catalog:read`.

`project:create` permits a user-scoped token to call `create_project`; the new
project is owned by the token's issuer. It is opt-in and user-token-only:

- It is not part of the default full grant (`ALL_MCP_SCOPES`, used by
  `phn_login` and the local-dev token script). A caller must request it by
  name, e.g. `phn_login --scope project:read --scope project:create ...
  --credentials <separate file>` (so the everyday credential is not replaced), and
  the approving human sees it in the requested scopes. Tokens issued before it
  existed do not gain it.
- Project-scoped token issuance refuses it (`422 mcp_scope_user_token_only`),
  and a database CHECK (`ck_mcp_tokens_project_create_user_only`, migration
  `20261202_0015`) rejects any `mcp_tokens` row that pairs it with a
  `project_id`.
- It needs `project:read` like every project grant, and grants nothing else:
  writing into the new project still needs `project:write` / `asset:write`.

`catalog:write` permits a user-scoped token to add rows to the shared frame,
glazing and material catalogs through `preview_catalog_import` and
`commit_catalog_import`. It is opt-in and user-token-only on the same terms as
`project:create`: outside `ALL_MCP_SCOPES`, requested by name, shown to the
approving human, refused on project tokens by the service and by a database
CHECK (`ck_mcp_tokens_catalog_write_user_only`, migration `20261227_0017`), and
granted together with `project:read`. Both tools also check that the issuer
still holds the `catalog.edit` capability on every call. No MCP tool edits or
removes a catalog row: every project shares them, so that stays a human action
in the UI.

Project-document writes land in the issuing editor's draft, not directly in the
saved version. The normal write loop is:

1. Read the current version or draft with `get_document` or `get_table`.
2. Apply a write tool using the latest `version_body_etag` or `draft_etag`.
3. Read back if another write depends on the new draft etag.
4. Call `save_draft` to persist, or `discard_draft` to drop the draft.

`save_draft` expects `if_match` to be the saved version body etag seen when the
draft was opened. A locked version returns `version_locked`; use
`save_draft_as` to create an unlocked copy from the draft or saved body.

## Error Envelope

MCP write helpers translate backend `HTTPException` details into a JSON
`ToolError` message:

```json
{"code":"version_etag_mismatch","message":"...","request_id":"","recoverability":"refresh","details":{}}
```

The MCP SDK exposes that JSON as the error message text, not as a separately
typed object. Clients should parse the message string when `isError` is true.

Recoverability values:

| Value | Meaning |
|---|---|
| `refresh` | Re-read project/version/draft state and retry only if still intended. |
| `reauthenticate` | Issue or select a valid token. |
| `forbidden` | The token lacks scope, or a project-scoped token targets another project. |
| `fatal` | Caller input or unsupported operation; do not retry unchanged. |
| `retry` | Transient failure; retry may succeed. |

A `project_deleted` error carries a second hint in `details.recoverability`:
`restore` while `restore_project` would still accept the project, `fatal` once it
can no longer be restored. If the token's issuer can no longer reach the project,
the error is `project_not_found`, deleted or not.

### Request size limit

`/mcp` accepts request bodies up to twice `PROJECT_DOCUMENT_MAX_BODY_BYTES`
(16 MiB at the default). That fits a `replace_table` payload as large as the
biggest document, sent as compact JSON; indented JSON can be too large near that
size. The limit follows that setting and has none of its own. The server stops
reading at the first chunk that passes the limit, answers HTTP `413`, and runs no
tool. Because the body was never parsed, this error comes from the transport as a JSON-RPC error, not as a
`ToolError`; its `data` holds `code: "mcp_request_too_large"`,
`recoverability: "fatal"` and `details.limit_bytes`.

## Scope Matrix

The listed scopes apply to one project for a project token and to every
currently accessible project for a user token. A user token aimed at an
inaccessible project returns `project_not_found` / `refresh`, not `forbidden`;
the caller must re-resolve through `list_projects` rather than infer whether a
project id exists.

| Tool | Scope |
|---|---|
| `list_projects`, `get_project`, `list_versions`, `list_status_items`, `diff_versions` | `project:read` |
| `get_document`, `get_table` | `project:read` |
| `list_envelope_assemblies`, `get_envelope_assembly_thermal`, `list_project_materials`, `query_unfinished_envelope_work`, `report_material_catalog_drift`, `report_missing_envelope_evidence` | `project:read` |
| `list_aperture_types`, `get_aperture_type`, `calculate_aperture_u_values`, `get_aperture_u_value_report`, `get_aperture_window_constructions`, `report_aperture_catalog_drift` | `project:read` |
| `list_project_climate_sources`, `get_project_location`, `get_project_sun_path` | `project:read` |
| `list_climate_datasets`, `search_climate_locations`, `get_climate_location`, `search_catalog_materials`, `list_catalog_frame_types`, `list_catalog_glazing_types` | valid MCP token (HTTP transport / production stdio bridge also requires `project:read`) |
| `list_assets`, `resolve_asset_urls`, `get_asset_url`, `start_bulk_download`, `get_job` | `asset:read` plus project access |
| `create_asset_upload_intents`, `complete_asset_uploads` | `asset:write` plus project access |
| `bulk_attach`, `bulk_detach` | `project:write` and `asset:write` |
| `attach_weather_source` | `project:write` and `asset:write` |
| `apply_envelope_command`, `apply_aperture_command`, custom-field mutation tools | `project:write` |
| `replace_table`, `preview_replace_table`, `save_draft`, `save_draft_as`, `discard_draft`, `update_project` | `project:write` |
| `create_status_items`, `update_status_item` | `project:write` |
| `delete_project`, `restore_project`, `hard_delete_project` | `project:write` |
| `create_project` | `project:create` on a user-scoped token (project tokens are refused with `mcp_project_scope_mismatch`) |
| `preview_catalog_import`, `commit_catalog_import` | `catalog:write` on a user-scoped token whose issuer holds `catalog.edit` (project tokens are refused with `mcp_project_scope_mismatch`) |
| HBJSON model/file tools | project access; write tools require write scope |

## Registered Tool Names

This block is CI-guarded. Every registered MCP tool must appear here exactly
once, and every name here must be registered by `build_mcp_server`.

<!-- mcp-tool-inventory:start -->
- `add_custom_field`
- `apply_aperture_command`
- `apply_envelope_command`
- `attach_weather_source`
- `bulk_attach`
- `bulk_detach`
- `calculate_aperture_u_values`
- `change_custom_field_type`
- `commit_catalog_import`
- `complete_asset_uploads`
- `create_asset_upload_intents`
- `create_hbjson_file`
- `create_project`
- `create_status_items`
- `delete_custom_field`
- `delete_hbjson_file`
- `delete_project`
- `diff_versions`
- `discard_draft`
- `duplicate_custom_field`
- `edit_custom_field_options`
- `get_aperture_type`
- `get_aperture_u_value_report`
- `get_aperture_window_constructions`
- `get_asset_url`
- `get_climate_location`
- `get_document`
- `get_envelope_assembly_thermal`
- `get_hbjson_file_download_url`
- `get_hbjson_model_data`
- `get_job`
- `get_project`
- `get_project_location`
- `get_project_sun_path`
- `get_table`
- `hard_delete_project`
- `list_aperture_types`
- `list_assets`
- `list_catalog_frame_types`
- `list_catalog_glazing_types`
- `list_climate_datasets`
- `list_envelope_assemblies`
- `list_hbjson_faces`
- `list_hbjson_files`
- `list_hbjson_hot_water_systems`
- `list_hbjson_shading_elements`
- `list_hbjson_spaces`
- `list_hbjson_ventilation_systems`
- `list_project_climate_sources`
- `list_project_materials`
- `list_projects`
- `list_status_items`
- `list_versions`
- `preview_catalog_import`
- `preview_replace_table`
- `query_unfinished_envelope_work`
- `rename_custom_field`
- `rename_hbjson_file`
- `replace_table`
- `report_aperture_catalog_drift`
- `report_material_catalog_drift`
- `report_missing_envelope_evidence`
- `resolve_asset_urls`
- `restore_project`
- `save_draft`
- `save_draft_as`
- `search_catalog_materials`
- `search_climate_locations`
- `set_custom_field_description`
- `set_custom_field_formula`
- `start_bulk_download`
- `update_project`
- `update_status_item`
<!-- mcp-tool-inventory:end -->

## Tool Inventory

### Project And Version Reads

- `list_projects()` returns the one bound project for a project-scoped token,
  or every currently accessible project for a user token. This is the fallback
  for resolving a project-folder marker.
- `get_project(project_id)` returns project metadata plus version list.
- `list_versions(project_id)` returns version metadata.
- `list_status_items(project_id)` returns the relational status tracker.
- `diff_versions(project_id, from_version_id, to)` returns version-vs-version
  diffs, or version-vs-draft when `to="draft"`. Existing per-table
  `changed_paths` remain available; additive structured changes include
  operations, human labels, before/after values, and diagnostic raw paths.
- `get_project_location(project_id)` and `get_project_sun_path(project_id)`
  return SI-canonical location and sun-path data.

### Project Documents And Tables

- `get_document(project_id, version_id)` returns the saved document or the
  token owner's current draft when one exists.
- `get_table(project_id, version_id, table_name)` returns one registered table.
  Custom-field-capable tables return a `{field_defs, rows}` envelope under the
  `rows` field.
- `replace_table(project_id, version_id, table_name, rows, draft_etag?,
  base_version_etag?)` replaces one registered table in the token owner's draft
  through the same `replace_table_slice` service as browser
  `PUT /draft/tables/{name}`. This is a whole-table write: read first, submit
  the full intended row set or full table replace payload, then call
  `save_draft`.
- `preview_replace_table(project_id, version_id, table_name, rows, draft_etag?,
  base_version_etag?)` validates the same payload and etags as `replace_table`
  but does not persist; it reports the optional dependent-link cascade that a
  destructive replace would trigger.

For `replace_table`, use `draft_etag` after a draft exists. On the first draft
write, use `base_version_etag` from `get_document.version_body_etag` or
`get_table.version_body_etag`. A stale draft/version etag returns a structured
`refresh` error.

The `rows` argument accepts:

- a full table replace payload matching the browser PUT body, such as
  `{field_defs, rooms, single_select_options}`;
- the current `get_table(...).rows` envelope with its `rows` array edited; or
- a bare row array when the table has no required side payload, or when the
  existing draft/version already carries the option lists needed by those rows.

**Strip the read-only blocks before writing them back.** `get_table` rows carry derived
`computed` and `inverse_links` objects, and the write schema forbids extra keys — resubmitting
rows verbatim fails with `validation_error` / "Extra inputs are not permitted", one pair of
errors per row. Remove `computed` and `inverse_links` from every row and keep everything else
(`id`, `custom_values`, `custom_links`, `catalog_origin`, `notes`, and the table's own fields).
Also: table names are the lowercase registered keys (`rooms`, not `Rooms`). Verified end to end
on a production draft-only round trip, 2026-08-02.

For envelope/aperture structural edits, prefer the semantic command tools
(`apply_envelope_command`, `apply_aperture_command`). `replace_table` remains
available for browser-parity table replacement on all registered tables,
including semantic-command tables, but it is the lower-level primitive.

### Draft Lifecycle

- `save_draft(project_id, version_id, if_match?)` commits the token owner's
  draft to the active version and clears the draft. Recoverable conflict codes
  include `version_locked`, `version_etag_mismatch`, `draft_etag_mismatch`,
  `project_version_not_found`, and `draft_not_found`.
- `save_draft_as(project_id, version_id, name, kind?, locked?)` creates a new
  active version from the token owner's draft, or from the saved source version
  when no draft exists, and clears the source draft. This is the locked-version
  escape hatch after `version_locked`; `kind="submitted"` and `kind="closed"`
  are auto-locked by the service.
- `discard_draft(project_id, version_id)` deletes the token owner's draft.
  Calling it when no draft exists returns `discarded=false`.
- `update_project(project_id, version_id, locked?, make_active?)` patches the
  MCP-safe subset of Version metadata and returns `ProjectDetail`. The REST
  surface also supports Version rename and confirmed deletion, but those
  mutations are intentionally not exposed as MCP tools.

### Semantic Project-Document Writes

- `apply_envelope_command(project_id, version_id, command?, commands?, if_match?,
  if_match_version?, response="full")` applies one Assembly Builder command or an
  ordered batch of up to 200 commands in a single draft write through the same
  service boundary as the browser. `create_assembly`, `add_layer`, and
  `add_segment` accept optional client-supplied `assembly_id` (`asm_...`),
  `layer_id` (`lyr_...`), and `segment_id` (`seg_...`) values so subsequent
  commands in the same batch (such as `pick_catalog_material`) can target newly
  created rows. Set `response="summary"` to return only changed assemblies,
  `deleted_assembly_ids`, counts, and ETags without the full `project_materials`
  and `use_sites` payload. Example batch:

  ```json
  {
    "commands": [
      {"kind": "add_layer", "assembly_id": "asm_wall1", "thickness_mm": 140, "layer_id": "lyr_ins", "segment_id": "seg_ins"},
      {"kind": "pick_catalog_material", "assembly_id": "asm_wall1", "layer_id": "lyr_ins", "segment_id": "seg_ins", "catalog_material_id": "rec..."}
    ],
    "response": "summary"
  }
  ```
- `apply_aperture_command(project_id, version_id, command, if_match?,
  if_match_version?)` applies aperture commands.
- Custom-field mutation tools add, rename, duplicate, delete, type-convert,
  edit options, set descriptions, and set formulas on table field schemas.

### Project Creation, Uploads, Status Items, And Weather

These tools let an agent build a project end to end without browser-session
routes. Each wraps the service its REST route calls, with the same validation,
access checks and audit; none writes the project document, so there is no
draft or etag.

- `create_project(name, bt_number, cert_programs?, client?, phius_number?,
  phius_dropbox_url?)` wraps `POST /api/v1/projects`: same fields and defaults
  (`cert_programs` defaults to `[]`), same seeded initial working version, same
  `project_create` audit row, owned by the token's issuer. Returns the
  `get_project` envelope (`project`, `active_version`, `versions`). A BT number
  already in use returns `bt_number_taken` / `fatal`; nothing is overwritten.
  `details` names the holding project only when the issuer can reach it, and
  is empty otherwise.
- `create_asset_upload_intents(project_id, items[])` takes the REST bulk
  upload-intent items (`asset_kind`, `original_filename`, `content_type`,
  `size_bytes`, `content_hash_sha256`, `display_name?`; at most 50) and returns
  per-item `{index, ok, asset, upload_url, expires_at, duplicate_of, error}`;
  as in REST bulk intent, one item's failure of any kind does not abort the rest.
  The client PUTs the bytes to `upload_url` itself; no tool carries bytes. A
  file whose hash already exists in the project returns `duplicate_of` and the
  existing `asset` with no URL: `asset.upload_status` tells a finished
  duplicate (`uploaded`) from a `pending` or `failed` one. (A failed or pending
  duplicate cannot currently be re-uploaded; that is a known server defect.)
- `complete_asset_uploads(project_id, asset_ids[])` (at most 50) runs the REST
  completion check per asset and returns per-item `{index, asset_id, ok,
  asset, error}` plus `partial_failure`; one failure never fails the others.
  Thumbnails, which REST renders after the response, are rendered inline after
  the batch, best-effort. This tool, `create_asset_upload_intents` and
  `attach_weather_source` run in a worker thread, off the server event loop.
- `create_status_items(project_id, items[])` (at most 50; one transaction,
  all-or-nothing) and `update_status_item(project_id, item_id,
  changes)` use the REST create and patch fields (`title`, `state`,
  `completion_date`, `description`, `order_index`). Presence matters: a `done`
  item that omits `completion_date` gets today's date as in REST, while an
  explicit `"completion_date": null` keeps it undated. `changes` is a PATCH:
  only keys present are written, so `{"completion_date": null}` clears a date;
  `title`, `state` and `order_index` may be omitted but not null
  (`validation_error`). An item id from another project returns `status_item_not_found` / `refresh`.
- `attach_weather_source(project_id, epw_asset_id, stat_asset_id?,
  ddy_asset_id?)` wraps `POST .../climate/sources/weather/from-upload`: it
  validates the uploaded `epw`/`stat`/`ddy` assets, replaces the project's
  single weather source, and sets the project location's `epw_asset_id`. A
  missing asset returns `asset_not_found`, a wrong kind
  `asset_kind_mismatch`, and an unfinished upload `asset_upload_incomplete` /
  `refresh`.

Validation failures on these tools return `validation_error` / `fatal` with
`details.errors` entries prefixed by their field path (`items.1.title: ...`,
`changes.state: ...`). The structured arguments (`cert_programs`, `items`,
`asset_ids`, `changes`) publish their list or object type in the tool's input
schema, but the server accepts any JSON value for them, so a wrong container
type returns this envelope rather than a plain-text argument error. The one
exception: `cert_programs` omitted or `null` means an empty list (the published
default is `[]`). Scope is checked before these structured arguments are
validated; project and item ids are parsed first.

### Catalog Reads

`search_catalog_materials`, `list_catalog_frame_types` and `list_catalog_glazing_types` read the
shared catalogs. All three take these arguments and return the same page fields.

- `limit` is 1 to 500 (default 50 for materials, 100 for the other two). `offset` is the number of
  matching rows to skip (default 0).
- `include_inactive` (default `false`) adds deactivated rows. Each row's `is_active` tells them
  apart. A deactivated row cannot be newly added to a project; a material the project already holds
  a copy of can still be assigned by its catalog id.
- The response has `items`, `total_matched` (all matching rows, not only this page), `truncated`
  (rows remain after this page), `offset` and `next_offset` (`null` on the last page). An `offset`
  past the end returns no items.

To read a whole catalog, use `limit=500` and repeat the call with `offset` set to `next_offset` until
it is `null`, keeping the filters unchanged. Rows come in `name, id` order. Each page reads the
catalog as it is at that moment, so an edit between calls can repeat or skip a row. Check that the
number of distinct ids equals `total_matched` and that `total_matched` stayed the same; if not, read
again.

To copy rows to another PH-Navigator catalog, pass them to `preview_catalog_import`; no export file is
needed. It ignores `is_active`, `created_at` and `updated_at` with an `unknown_field:<key>` warning,
so every row it inserts is active, even one deactivated in the source. A row whose `id` the target
already holds is skipped and keeps its state there.

### Catalog Import

These two tools add rows to a shared catalog through the services behind the
browser's **Import JSON…**, with the same row rules, option handling and audit
rows. They write the catalog directly; there is no draft.

- `preview_catalog_import(catalog, rows)` is a dry run. `catalog` is
  `frame_types`, `glazing_types` or `materials`. `rows` is a list of 1 to 500
  row objects; the tool supplies the import file's `kind` and current
  `schema_version`. It returns `catalog`, `preview_token`, `schema_version`,
  `counts`, `warnings`, `errors` and `rows_preview` (the first 50 rows).
  `warnings` and `errors` are grouped by reason with `row_indices`.
- `commit_catalog_import(catalog, preview_token)` inserts the previewed rows in
  one transaction and returns `catalog`, `inserted`, `inserted_ids` and
  `skipped_conflict_ids` (ids another write took since the preview). Created
  rows carry the token's issuer as `created_by`.

Read the preview before committing:

- Errored rows are left out of the commit; the rest still land.
- A value that cannot be used is blanked with a warning, and its row still
  imports unless the field is required. The reasons include `bad_number`
  (unreadable, negative or too large), `g_value_range` and `emissivity_range`
  (above 1), `bad_text:<field>` (not text or a number, or holding characters
  PostgreSQL cannot store) and `field_too_long:<field>`. Single-select fields
  hold at most 120 characters.
- A number in a text field is kept as text and flagged `number_as_text:<field>`.
- `new_option:<field>` marks a single-select value the commit will add as an
  option. Check it for misspellings first. A value that matches an existing
  option apart from case takes that option's spelling and is not flagged.
- `duplicate_id` is the error for a row that repeats an earlier row's new `id`.
- Frame and glazing names are composed from the other fields; a `name` you send
  is ignored. Materials need a `name` and a known `category`.
- Rows match existing ones by `id` only. A row without an `id` is always new,
  even when an identical row exists, so list the catalog before importing.

A preview token works once, for the issuer who made it and the same catalog, for
10 minutes, and is lost if the server restarts. A used, expired or unknown token
returns `catalog_import_token_missing` / `refresh`: preview again. If a commit's
response was lost, list the catalog first, because the rows may already be there.
Another user's token returns `catalog_import_token_forbidden` / `forbidden`, and
an issuer without `catalog.edit` gets `forbidden` / `forbidden`.

Frame and glazing commits share the option editor's lock, so overlapping imports
wait for each other. If an option the rows use was renamed, removed or added with
other capitals since the preview, the commit saves nothing and returns
`catalog_import_preview_stale` / `refresh`, with the fields and values in
`details.stale`. While an option rename is unfinished it returns
`catalog_option_cascade_running` and keeps the preview. `details.status` says
which case it is: `pending` or `running` (`retry`), try again shortly; `failed`
(`fatal`), a catalog editor must retry the rename in the UI first. A rename that
was cut off by a server restart reads as `failed` after 5 minutes without progress.

### Envelope, Aperture, Assets, Climate, And HBJSON

The MCP server also exposes read/report tools for envelope assemblies, project
materials, unfinished envelope work, material/catalog drift, aperture types,
aperture U-value calculations, project climate sources, climate reference
datasets, uploaded assets, bulk download jobs, and HBJSON model-file inspection.
Those tools are read or asset-specific surfaces; mutating document tools still
follow the draft lifecycle above.

## Token Issuance

Signed-in users issue, list, and revoke account-level agent tokens through:

- `GET /api/v1/agent-tokens`
- `POST /api/v1/agent-tokens`
- `POST /api/v1/agent-tokens/{token_id}/revoke`

Agent tokens default to a 365-day expiry. They have no fixed `project_id` and
are re-checked against the issuing user's current project reach on every call.
Only these user-scoped tokens (issued directly or through the device flow) may
carry `project:create` or `catalog:write`, and only when requested by name.
The account menu's **My agent tokens** page lists and revokes them. Interactive
device authorization avoids exposing the plaintext token to the approving
human:

1. An agent sends label + scopes to unauthenticated
   `POST /api/v1/agent-tokens/device`. The response contains a 10-minute
   `device_code`, an `XXXX-XXXX` user code, the `/approve-agent` URL, and a
   five-second poll interval.
2. A signed-in user opens the URL. `GET /api/v1/agent-tokens/device/{user_code}`
   returns the label/scopes/expiry; `POST` to the same URL with
   `{"decision":"approve"}` or `{"decision":"deny"}` records the one-time
   decision. Admin/staff approval explicitly warns that the credential inherits
   tenant-wide project reach.
3. The agent sends the device code to unauthenticated
   `POST /api/v1/agent-tokens/device/poll`. Pending, early-poll, denied, and
   expired responses use `authorization_pending`, `slow_down`, `denied`, and
   `expired`. Approval returns `approved` with a normal user-scoped token
   exactly once.
4. `backend/scripts/phn_login.py` is the reference client. It writes
   `~/.config/phn/credentials.json` atomically with mode `0600` and never
   prints the token. The shared credential file has this stable shape:

   ```json
   {
     "phn_api": "https://api.ph-nav.com",
     "token": "<one-time token>",
     "label": "My workstation (agent)",
     "issued": "2026-08-01T12:00:00+00:00"
   }
   ```

Device codes are hashed at rest. Database state enforces the polling cadence,
single redemption, and expiry; terminal rows are retained for at most 30 days.
Separate per-IP request budgets protect start and poll before database work,
while an early poll also increases that grant's interval up to 30 seconds.
Approve/deny/token-issue actions are audited. Only device start and poll bypass
browser-Origin enforcement because they carry no session cookie. The
authenticated browser decision retains the normal Origin policy.

Editors issue and revoke project tokens through:

- `GET /api/v1/projects/{project_id}/mcp-tokens`
- `POST /api/v1/projects/{project_id}/mcp-tokens`
- `POST /api/v1/projects/{project_id}/mcp-tokens/{token_id}/revoke`

Plaintext tokens are shown only once. Stored rows keep a hash, prefix, scope
list, issuing editor, optional expiration, and revocation timestamp.
