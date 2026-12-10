---
DATE: 2026-12-02
TIME: 23:10 EST
STATUS: In progress — P3-1 and P3-2 accepted by Ed 2026-12-02; PR A merged (#129, 2026-12-09); PR B implemented on branch `feat/legacy-v0-loader` (2026-12-09, not merged).
AUTHOR: Claude (with Ed May)
SCOPE: Phase 3 of the V0 migration: the spike's findings, the new agent tools the loader needs, the loader, and how the work is split into pull requests.
RELATED: ../README.md; ../PLAN.md §1.3 and §3; ../STATUS.md; context/mcp.md; context/technical-requirements/llm-mcp-schema.md
ISSUE: https://github.com/bldgtyp/ph-navigator/issues/128
---

# Phase 3 — load path and local pilot

## 1. What the spike showed (2026-12-02)

The pilot bundle was loaded into a new project in local dev with nothing
built: the existing agent tools did everything they can, and the
browser-session REST routes covered the rest. The saved document was then
read straight from the local database and compared with the bundle.

- **It loads, and it is faithful.** Every table count equals the bundle.
  Assemblies and rooms are equal value for value; window types are equal
  once frame and glazing ids are resolved to names. No placeholder id is
  left. The only differences are two server-stamped fields on each picked
  frame and glazing (the pick time and a catalog schema version).
- **Computed values hold.** The target's own tools return the same assembly
  and window values as the bundle's report.
- **It is fast.** About 21 seconds for the whole project, 112 files
  included; roughly 50 agent writes. No rate or size limit was reached.

What the existing agent surface already does, unchanged:

| Step | Tool | Note |
| --- | --- | --- |
| Project materials | `replace_table` | Client ids; a catalog origin needs its sync time |
| Assemblies | `apply_envelope_command` | All of them in one batch with client ids |
| Project frames and glazings | `apply_aperture_command` picks | Through one temporary window type; the rows survive when the type is replaced; two default rows are removed afterwards |
| Window types | `replace_table` | Client ids, full grids |
| Manufacturer filters | `apply_aperture_command` | After the picks |
| Row tables, custom fields, option lists, links | `replace_table` | Link targets first; every option list of a table must be sent, not only new ones |
| Attachments | `replace_table` with real asset ids | Validated on write |
| Model file | `create_hbjson_file` | After the upload |
| Save | `save_draft_as` | One draft held everything |

What it cannot do, and REST did in the spike:

1. Create a project with its metadata.
2. Upload bytes (intent, upload, complete).
3. Create or change a status item.
4. Attach a weather source from an uploaded weather file.

Two environment facts the loader must respect:

- **Catalog ids differ between environments.** The bundle carries the
  production catalog's ids. The loader resolves every material, frame and
  glazing by exact name in the catalog of the environment it loads into,
  and stops with a list if a name is missing. Local dev needed the pilot's
  frame and glazing rows added to its catalog first.
- **A "done" status item created without a date gets today's date.** The
  loader clears it where the source has none.

## 2. New agent tools

Only what the spike proved necessary. Each is a thin wrapper over the
service the REST route already calls, with the same validation and audit.

| Tool | Wraps | Token | Notes |
| --- | --- | --- | --- |
| `create_project(name, bt_number, client?, cert_programs, phius_number?, phius_dropbox_url?)` | Project create | User-scoped only | The token's issuer becomes the owner. A taken number is a conflict, never an overwrite |
| `create_asset_upload_intents(project_id, items[])` | Asset upload intent | `asset:write` | Returns signed upload URLs; bytes still go straight to the object store. Reports a content-hash duplicate with its upload state |
| `complete_asset_uploads(project_id, asset_ids[])` | Asset upload completion | `asset:write` | Per-item results |
| `create_status_items(project_id, items[])`, `update_status_item(project_id, item_id, ...)` | Status items | `project:write` | A done item may be created with no date |
| `attach_weather_source(project_id, epw_asset_id, ...)` | Weather source from upload | `project:write` + `asset:write` | |

Not added: a direct write for project frames and glazings. The pick
sequence works with the tools that exist, at about thirty calls per
project.

### Decisions for Ed

| # | Decision | Recommendation |
| --- | --- | --- |
| P3-1 | Tool set above | **Accepted 2026-12-02.** Built in PR #129 as six tools: upload intents and completion are two tools, status items create and update are two |
| P3-2 | Scope for `create_project` | **Accepted 2026-12-02:** a new `project:create` scope, user-scoped tokens only, granted only when asked for by name. It needs a small schema migration, so the production deploy of PR A carries one |
| P3-3 | Files the loader uploads | Only files a row or the model slot references, the latest model file and the weather file. Everything else stays in the snapshot |
| P3-4 | Server defects found by the spike (section 5) | File all three; fix the option-list one before the remaining projects are loaded, so select columns on equipment tables can stay selects |

## 3. The loader

A repository script, generic, holding no project identity: bundle in,
project out. The same code runs against local dev and production; only the
address and the token differ.

Call sequence, as proven by the spike:

1. Preflight, no writes: the project number is free; every catalog name
   resolves; every file in the manifest exists and matches its hash.
2. Create the project.
3. Upload files; build the placeholder-to-asset-id map.
4. Project materials, then all assemblies in one batch.
5. One temporary window type; one pick per distinct frame and glazing; read
   the new ids back; replace window types with the remapped set; remove the
   two leftover default rows; set manufacturer filters.
6. Row tables in dependency order, with field definitions and full option
   lists.
7. Model file, weather source, status items.
8. Stop at a draft. Read the draft back and diff it against the bundle:
   the only allowed differences are the server-stamped pick fields. Write
   the diff and the id maps beside the bundle.

Rules:

- **Never into an existing project.** The loader refuses a number that is
  already live. Loading into an existing project is a separate, explicit
  mode decided per project (D-4).
- **Never saves in production.** The owner reviews the draft and saves it
  as a named version. Local runs may save.
- **A failed run leaves its project behind**: the new project with its
  number, uploaded files, and any model file, weather source and status
  items already written, plus a draft to discard. The number stays taken,
  so the next attempt uses a new number (or the leftover project is deleted
  first). Duplicate-file reuse works only within one project.
- **Credentials** come from the agent credential file the repository's own
  login command writes. The loader never prints or stores a token.

### As built (PR B, 2026-12-09)

`backend/scripts/v0_load.py` with private helpers `_v0_load_*.py`. Points
where the build settles what the spec left open:

- **Credentials.** An explicit `--credentials` file in the documented shape;
  no default, so the everyday credential is never read. The token needs
  `project:create`.
- **Production detection.** Only a loopback API address counts as local;
  every other address is treated as production. Until 2026-12-10 `--save-as`
  was refused there; Ed then authorized loads to save themselves after a PASS
  (`--save` into the active version, see phase-05 §5).
- **Number check.** The preflight check reads the projects the token can
  see; `create_project`'s `bt_number_taken` is the hard guard.
- **Catalog names.** Exact name only; with several exact matches the one
  carrying the bundle's id wins, otherwise the name is reported as
  ambiguous.
- **Uploads.** Batches of at most 50 files and 100 MB run intent, upload,
  completion in turn. A
  same-hash file is reused only when its upload finished; a pending or
  failed one stops the load naming the file (defect 3 in section 5).
- **Option lists.** Each table's built-in lists come from the server's own
  table request model, so a heat-pump leaf gets only the lists it owns.
- **Table order.** Link targets first, from the declared sibling links and
  each `linked_record` field definition.
- **Status items.** An explicit null date is sent; a stamped date is
  cleared if one still appears.
- **No resume.** A failed run leaves its project (see the rule above); the
  next attempt takes a new number.
- **Checked before any write.** Besides the spec's three checks, the
  preflight checks every manifest file (inside the snapshot folder, size
  and hash), references missing from the manifest, link cycles between
  tables, and two bundle rows that would merge into one pick. A truncated
  catalog search resolves a name only when it shows the bundle's own id.
- **Verification.** Besides the diff, counts and computed values (null on
  both sides matches; an omitted value, a duplicate name or a non-finite
  value fails), the model file is read once, which runs extraction, and
  must reach `success`, and the weather source must point at the uploaded
  file. File bytes are re-hashed right before each upload. Evidence files
  from an earlier run are deleted when a run starts.
- **Assemblies.** "One batch" holds while the commands fit the server's
  cap of 200; a larger envelope goes in several batches of whole
  assemblies, and one assembly over the cap is a preflight problem. A
  membrane layer's thickness is set again after its material pick, which
  snaps it.
- **Row tables are sent twice.** A replace fills defaults (a room's ceiling
  height, select defaults) only on rows it adds; the second pass, once every
  row id exists, keeps the bundle's blanks.
- **References only.** Symbolic ids are remapped, collected and checked only
  in id positions (`id`, `*_id`, `*_ids`, an element's `frames`); text that
  looks like one is left alone.
- **Saved version re-checked.** After `--save-as`, the saved version is read
  back and diffed again; the project metadata (client included), one U
  result per window type, and the model link's asset and name are checked
  too. R is compared at the tools' six places (2e-6), U at the
  calculator's four (5e-5). Stored document values compare exactly, with
  booleans compared by type; tolerances belong only to computed values.
- **One file per asset id.** A symbolic asset id that names two files in
  the manifest is a preflight problem.
- **Uploads.** One intent per file, requested right before its PUT.
- **One weather file.** Two distinct weather files on the loaded model
  entry are a preflight problem.
- **Evidence.** `load_diff.json`, `load_id_maps.json`, `load_checks.json`,
  `load_calls.json`, `load_result.json` and `load.log` are written to
  `--out-dir` (default: the bundle folder).

Pilot result: see the packet's verification ledger (2026-12-09).

## 4. Pull requests

| PR | Branch from | Contents | Review |
| --- | --- | --- | --- |
| A | `main` | The new agent tools, their tests, the tool inventory and contract docs | The stronger pass: this is a public contract |
| B | The migration branch | The loader and its tests on synthetic bundles | Ordinary |

PR A does not depend on the migration scripts and can merge first. A
production deploy of PR A is the gate into Phase 4 and is requested
separately.

## 5. Server defects found by the spike

Each has a minimal reproduction in the private spike notes. None is fixed
here.

1. **Custom single-select on equipment tables.** Option lists are stored
   under one key and validated under another, so a value never validates.
   Rooms are unaffected. The transform stores such columns as text until
   this is fixed.
2. **`preview_replace_table` fails on list-backed tables** such as project
   materials. `replace_table` with the same payload works.
3. **Content-hash dedupe returns a failed or unfinished upload**, with no
   upload URL, so the same bytes cannot be uploaded to that project while
   that row exists.

Smaller: one misleading error message, validation errors that carry no
field path, and two sibling tools that name the same parameter differently.

## 6. Acceptance for this phase

- PR A merged with CI green; the tool inventory check passes.
- The loader loads the pilot bundle into a fresh local project using agent
  tools only, with no browser-session route. **Done 2026-12-09** (PR B branch).
- The read-back diff shows only the allowed differences; computed values
  equal the bundle's report. **Done 2026-12-09.**
- ~~Ed has opened the local project and reviewed it against the mapping
  report.~~ Waived by Ed 2026-12-09: the read-back diff and computed checks
  cover fidelity; the owner's review of each production draft covers the
  mapping.
