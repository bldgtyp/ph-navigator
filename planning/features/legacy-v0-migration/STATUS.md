---
DATE: 2026-12-24
TIME: 14:00 EST
STATUS: In progress
AUTHOR: Claude (with Ed May)
SCOPE: Current state, open decisions and verification ledger for the V0 migration.
RELATED: README.md; PRD.md; PLAN.md
ISSUE: https://github.com/bldgtyp/ph-navigator/issues/128
---

# Legacy V0 migration — status

## State

**Phase 6 started: V0 is suspended and soaking (2026-12-10).** The static
site, the web service and the Postgres instance are all suspended in Render,
on purpose (Ed confirmed 2026-12-24). `v0.ph-nav.com` returns 503, which is
expected. Nothing is deleted. All 28 projects are migrated (24) or not
migrating (4). What remains is under "Phase 6" below; the rest of this
section and "Next step" are the history of Phases 3 to 5.

**Phase 3 started: spike done, spec drafted (2026-12-02).** Phases 1 and 2
are committed on the migration branch (not merged, no pull request yet).
The pilot bundle was loaded into a new local dev project with the existing
agent tools plus the browser-session routes for the four things the agent
surface cannot do. The saved document equals the bundle apart from two
server-stamped fields on each picked frame and glazing. The spec for the
new agent tools and the loader is in
[`phases/phase-03-load-path.md`](phases/phase-03-load-path.md). The agent
tools are merged (PR A); the loader is implemented on a branch (PR B) and
has loaded the pilot into local dev through agent tools only.

All eighteen of the pilot report's decisions are answered and applied
through the pilot's override file; the rebuilt bundle raises no open
decisions.

The backend CI job passed locally before the commit, with the new tests
under the repository's own test setup. The frontend job, which this work
does not touch, had one failing test on the workstation's newer Node
version; the pull request's CI run is the check of record.

## Phase 6 — open items

Suspension (PLAN Phase 6, step 2) is done. Still open:

1. Phase 5 closeout: revoke the project-create tokens.
   [#140](https://github.com/bldgtyp/ph-navigator/pull/140) is merged
   (2026-12-24).
2. Soak: at least six months (Ed, 2026-12-24). Counted from the suspension,
   V0 stays suspended until 2027-06-10 at the earliest. That date opens the
   question of removal; it does not schedule one.
3. PRD §7 gates 2 to 4 have no recorded check: the dump and snapshots in two
   places, no remaining consumer of the V0 URLs, and both partners' word that
   they have stopped using V0. Record each one before any deletion.
4. Billing while suspended (web service and database): not recorded.
5. Deletion needs Ed's explicit instruction for each resource (PLAN Phase 6,
   step 4).

## Next step (history, Phases 3 to 5)

PR A (the new agent tools,
[#129](https://github.com/bldgtyp/ph-navigator/pull/129)) is merged to
`main` as `7769c49f` (2026-12-09). Not deployed. The six answers below are
applied and the bundle rebuilt (2026-12-09).

**PR B (the loader,
[#130](https://github.com/bldgtyp/ph-navigator/pull/130)) is merged into
the migration branch** as `175961b5` (2026-12-09); the migration branch
itself is not merged to `main`.
`backend/scripts/v0_load.py` loads a bundle through agent tools only. The
pilot loaded into a fresh local dev project, read back with no unexpected
difference, and is saved there as the named version "V0 import"; project
id and number are in the private ledger. Ed waived the local review on 2026-12-09:
the machine checks cover fidelity, and the owner's review of each
production draft before saving covers the mapping. The owed review pass on `b68e9bd5`
ran the same day and found one contract defect (below), so Phase 3 is
complete apart from that fix. The fix,
[#131](https://github.com/bldgtyp/ph-navigator/pull/131), is merged to
`main` (2026-12-09), so Phase 3 is complete. #129 and #131 are deployed to
production (2026-12-09, `bea03971`). **Phase 4: the pilot is accepted in
production (2026-12-09).** Ed reviewed the draft and saved it into the
project's "Working" version (not a separate "V0 import" version; cosmetic).
The loader follow-ups below are fixed and merged into the migration branch
(#132, 2026-12-09). **Phase 5 run sheet approved 2026-12-09**
([`phases/phase-05-remaining-projects.md`](phases/phase-05-remaining-projects.md)).
§3 work merged 2026-12-09: the tool fixes and standing answers (#133,
`07ec62e5`) and the Airtable window builder (#135, `e40e1e0b`) into the
migration branch; the equipment single-select fix (#134, `acbb9261`) into
`main`, deployed to production 2026-12-09 (`acbb9261`, API and web
confirmed). **Wave A complete (2026-12-10):** all 9 loaded, verified (PASS) and saved
by Ed (into "Working", as for the pilot; each saved version re-diffed with 0
unexpected differences). Ed added two catalog rows for V0's placeholder frame
and glazing by catalog import (agents have no catalog write: #136). 2540's
first load stopped partway; its partial project was hard-deleted on Ed's
approval and the project reloaded. Transform and loader fixes found on the
way are on the migration branch (`380a8bc8`, `34104515`, `091e210f`,
`4a3fb72a`, `25e4923c`). From Wave B the loader saves its own PASS loads
(`--save`, authorized by Ed 2026-12-10; phase-05 §5). **Wave B complete (2026-12-10):** John approved his token. 2324, 2535 and
2310 loaded, verified and saved by the loader (`--save`, first production
use; saved versions re-diffed clean; owner John; Ed imported 2310's 11 Kawneer
catalog rows). 2213 loaded with a clean diff but its old HBJSON (schema
1.53.1) fails extraction: honeybee-ph reads `divisions` strictly on no-mass
and vegetation materials (PH-Tools/honeybee_ph#153). Fixed upstream (honeybee-ph
1.33.79), bumped in #137 and deployed; a failed extraction never retried, so
#138 (retry when the parser versions change) was merged and deployed
(`b49c38c8`). The model then extracted, and `--resume --save` passed and saved
2213 (0 unexpected diffs). **Wave C complete (2026-12-10):** all nine snapshots fresh; Ed answered every
open decision in one round (private `WAVE-C-DECISIONS.md`) and imported 53 catalog
rows (45 frames, 8 glazings; read back by exact name and value). Eight projects
loaded, verified and saved (2328, 2538, 2608, 2520 owner John; 2513, 2140, 2305, 2502
owner Ed); every saved version re-diffed with 0 unexpected differences. 2513 was the
window checkpoint: loaded unsaved, Ed reviewed its windows, then saved. 2601 is
excluded from the migration: a dead project, John's call via Ed; nothing of it was
created in production. Transform fixes on the branch: CONFIG/HBJSON tables match by
name as well as V0 key; a CONFIG section held as a one-item list (`5522f8e5`);
`exclude_records` drops a model row (`c130e44c`; 2608's only model row was copied
from 2601's base, loaded with no model on Ed's answer); Airtable frames or glazings
aliased to one catalog row become one project row (`76d12f0d`). **Wave D complete
(2026-12-10):** the three projects already in production (D-4), all backed up first.
2524 left as is (production canonical); 2536 three thermal-bridge psi values filled;
2242 merged with the loader's new merge mode
([#139](https://github.com/bldgtyp/ph-navigator/pull/139), squash `c0720293`): legacy
rows into the empty tables, production's windows and model untouched. The saved version
verified with 0 differences in both parts; 10 status items and the weather source
attached. The draft was already saved into «Working» when the finish run started, so no
separate «V0 merge» version exists. **Wave E complete (2026-12-10):** 2211, the
old-layout project, loaded into local dev first, then as a production draft; Ed reviewed
it and the loader saved it into «Working»; the saved version re-diffed with 0 unexpected
differences. It needed no transform code: a private script reshapes its Airtable base
into the V0 snapshot shape. Ed imported its 22 catalog rows (20 frames, 2 glazings).
**All 28 projects are now migrated (24) or not migrating (4), so Phase 5's exit is
met.** Next: Phase 5 closeout (revoke the project-create tokens, merge this branch), then
Phase 6. The project-create
token stays on the workstation for the Phase 5 loads and is revoked when
they finish of #129 (Ed requests it separately), the gate
into Phase 4.

## Pilot decisions answered 2026-12-09

| # | Question | Answer |
| --- | --- | --- |
| P-13 | Exterior condition per assembly | FLOOR - M2, FLOOR - FC3R and WALL - C4b → `ground`; WALL - SI-66 → `unconditioned_space`; the other 17 → `outdoor_air` |
| P-14 | Project name | The Airtable CONFIG name, not V0's |
| P-15 | Client | Left empty |
| P-16 | ERV «ENERGY RECOVERY [%]» | Maps to Moisture Recovery % (it was the WUFI moisture-recovery input) |
| P-17 | DHW TANKS rows (two heat-pump water heaters, two tankless) | All four go to `hot_water_heaters`; UEF, volts, phase, size and temperature land in built-in fields |
| P-18 | Thermal-bridge «ARCH-DRAWING» images | Attached to each bridge's datasheet slot |

## Phase 1 gaps — closed 2026-12-02

1. **Base schema and unmapped tables.** Captured for every base, the
   unlinked one included: field names and types, and the records and
   attachments of every table V0 does not map.
2. **Tables V0 can no longer serve.** Seven mapped table ids no longer
   exist in their two bases. In one base the rooms table had been recreated
   under a new id; in the other, the separate window-type tables had been
   replaced by one combined table. Both replacements are captured. The
   remaining four tables are gone from Airtable and have no successor.
3. **The unlinked project.** Its whole base is captured.

## Decisions

| # | Decision | Outcome |
| --- | --- | --- |
| D-1 | Data scope per project | **Decided 2026-12-02:** Tiers 1–3, everything that has a target table, with the source-of-truth rule in PRD §3.2 |
| D-2 | Load path | **Decided 2026-12-02:** Path A, extend the MCP tools (PLAN §1.3) |
| D-3 | Pilot | **Decided 2026-12-02:** one pilot, the current-template project named in the ledger. The project first proposed is an empty shell in V0 and becomes a Phase 5 special case |
| D-4 | Projects that already exist in PH-Navigator under the same number | **Decided 2026-12-02:** back up, produce an old-versus-new comparison for each, Ed decides per project. No writes to them until then |
| D-5 | Data with no target table (PRD §3.3) | **Decided 2026-12-09:** the default. It stays in Airtable and the snapshot; this packet adds no tables, the pilot's certification RFI tracker included. Once Airtable is retired the snapshot is the only copy |
| D-6 | Freeze date for V0 edits, per owner | **Decided 2026-12-02:** V0 is already frozen. Nobody edits or adds data in it; it is still read. V0 rows from the 2026-12-02 dump are final. This says nothing about the Airtable bases, which may still be edited: Airtable records are read again just before each project's transform and load |
| D-7 | Placeholder / test projects in V0 | **Decided 2026-12-09:** the one candidate in the ledger is `not migrating`; its snapshot is kept |
| D-8 | Old-layout project: frame rows exist but no glazing table | **Decided 2026-12-09:** the project used two glazings, one per window manufacturer; add both from their datasheets (paths and values in the ledger). Neither is in the production catalog, and a pick needs a catalog row, so both rows must be added to the catalog before its Phase 5 load. **Done 2026-12-10:** both rows imported and the project loaded |
| D-9 | Route for reading Airtable directly (schema, unmapped tables, replaced tables, the unlinked base) | **Decided 2026-12-02:** read-only, with access that already exists; no new credential and no secret written to disk. Method in the ledger; the script is private and stays out of the repository |
| D-10 | When to commit the extractor | **Decided 2026-12-02:** committed with the packet and the transform on a feature branch, on Ed's instruction |

## Verified facts (2026-12-02)

- V0 is three Render resources: a static site, a web service and a Postgres
  instance.
- V0 holds 28 projects; counts are in PRD §2.
- Linked bases can be read through V0 (probe in the ledger).
- The Airtable connector returns downloadable attachment URLs.
- PH-Navigator's REST write routes are cookie-session only; MCP has no
  project-create, byte-upload or status-item-write tool. Manufacturer
  filters are reachable through aperture commands.
- PH-Navigator catalog ids are name-derived; V0's are Airtable record ids.
- The pilot has datasheets, steel-stud segments,
  continuous-insulation segments, manufacturer filters, assemblies and
  apertures in V0.
- Project bases were made by duplicating earlier bases: table ids repeat
  across bases, and record ids repeat across many project pairs. Some
  projects hold rows whose content is identical to the same record in
  another project's base. In the pilot this is every row of one window
  table. PLAN §1.2 "Inherited rows" covers it.
- The production catalog is not the committed seed: it holds more rows in
  all three tables. The transform matches names against a private export
  of the production catalog, taken read-only.
- The target cannot hold a project-only frame or glazing: a pick needs a
  catalog row. Every frame or glazing name that misses the catalog blocks
  that window type from loading until the name is aliased or the row is
  added to the catalog. Materials can be project-only.
- Where a V0 name matches the catalog, values differ by rounding (the
  catalog keeps fewer decimals), so the computed-value acceptance check
  needs a tolerance.
- The agent write surface accepts client-chosen ids for table rows, custom
  fields, select options, assemblies, layers, segments, project materials
  and aperture types. Project frames, project glazings and assets get
  server ids, so the loader remaps exactly those. The target document
  validates and its assembly and aperture calculators run with no
  database.
- V0 stores no assembly type, exterior condition or status-item state, and
  one specification status per segment where the target holds one per
  material plus a datasheet status. The transform fills these by stated
  rules and lists each as a decision in the mapping report.
- A base's own configuration table can carry another project's name and
  number, because bases were copied. Project name and number come from
  V0, never from that table.
- The target's assembly calculator applies no steel-stud derating; V0's
  does. Steel-stud assemblies therefore differ by more than rounding.
- V0's catalog rows for frames and glazings point their datasheet links at
  Airtable URLs that have expired. Those files are not in the snapshot.

## Not verified

- Which V0 resources bill, and how much: inferred from plan names only.
- That nothing else calls the V0 URLs. One time-boxed sweep of the sibling
  repositories returned no hits but did not confirm it ran to completion;
  it is repeated properly as a Phase 6 gate.
- Whether aperture types with frame and glazing picks can be written at
  volume through the agent surface (Phase 3 spike).
- What Render suspension does to billing for each resource type.
- That the snapshot has a second independent copy. Dump and snapshots are
  both in one synced folder tree.
- The transform on any project other than the pilot.
- Most of the production side of the D-4 comparison: read by a subagent
  through the read-only tools; two claims spot-checked.
- The loader against production: it has run only against local dev. A
  production run needs PR A deployed and a `project:create` credential.
- The loader on any bundle other than the pilot. Paths the pilot does not
  exercise (segment photo evidence, frame evidence different from a fresh
  pick, several segments per layer, air barriers) are covered only by
  synthetic tests against a fake server, not by the real handlers.
- A model file near the size cap: the pilot's largest is far below it.

## Loader follow-ups from the production pilot (before Phase 5)

Both fixed on branch `fix/v0-loader-resilience` (pull request against the
migration branch; not merged, not run against production). Evidence:
`tests/test_v0_load_resilience.py`, 21 tests: 15 written failing first
on stubs, 4 more from the first review round failed before their fixes,
2 coverage tests from the second round; 67 passing with
`tests/test_v0_load.py`.

- **A transport error after project creation loses the run's id maps.**
  Fixed on branch. The production run broke on the client side at its first
  status-item call; the request never reached the server, and the same call
  succeeded when re-run. Now: the id maps (`load_id_maps.json`, with a
  `steps` list) are written after project creation, after the uploads and
  right after the picks. The MCP session is held in its own task, so a
  broken transport fails the pending call as `TransportError` instead of
  cancelling the load; the call is sent again once on a fresh session when
  it was never sent or only reads. A status-item batch broken in flight is
  listed first and sent again only when none of it landed. Any other write
  broken in flight stops the load. `--resume <project id>` finishes a stopped
  load: it reuses the persisted maps or rebuilds them as the hand-built
  production recovery did, creates status items only when the project has
  none, checks the model file and weather source by reading them, and runs
  the loader's verify. It never creates a project and never saves outside a
  loopback API. An in-process check against the real MCP SDK transport
  confirmed both paths (a read retried on a fresh session; a write failing
  with the error's class name only).
- **Errors inside the MCP session surface as `ExceptionGroup`.** Fixed on
  branch. The loader unwraps nested groups to their leaves: its own errors
  exit as before (2, with their text); anything else exits 3 with class
  names only.

## Known follow-ups in the tools (before Phase 5)

Found by the simplify review on 2026-12-02; none changes the pilot's
output. **All five fixed in #133** (Phase 5 §3.1; merged into the migration
branch 2026-12-09), each with a
test that failed first. The real snapshots hold every current-step value
as text and every model-file date in ISO form, so no project's status
items or latest model file change.

- A status table whose current-step value is stored as a number, not text,
  would mark every step as not done.
- "Latest model file" is chosen by sorting the date as text, which is only
  right for ISO dates.
- A record with several links into a single-link field can list one
  unresolved link twice in the report.
- The engine names one source table in its own strings, against the rule
  that all source names live in the map.
- Extractor status fields are plain strings with the allowed values in
  comments; the download-host check accepts lookalike subdomains of two
  allowlisted hosts.

## Phase 5 §3.1 merged (#133, 2026-12-09)

- The two #132 review follow-ups are covered by tests and needed no fix:
  a maps file without a `steps` list rebuilds every map from the project;
  a break in the second status-item batch (lost or landed) creates each
  item once. Known limit, tested: a partly landed second batch stops the
  load, and `--resume` does not add to a non-empty status list; that case
  needs a hand fix. No project has more than 50 status items.
- Standing answers (Phase 5 §4.1): the default map now carries a
  `confirmed` block (decision key → answer; a project's override still
  wins), promotes every computed column that has a built-in target, sends
  thermal-bridge drawings to the datasheet slot, holds the heat-pump
  derive and data-type rules, and lists the no-target tables under D-5.
  Engine: the default-level `confirmed` block, table rules an override
  repeats run once, and a promote line on a stored column is not reported
  as a promotion.
- Pilot rebuilt: every bundle file except the report is byte-identical;
  the report differs only in wording.
- Dry run of the 26 after the change: open decisions 302 → 129; no table's
  row count changed. Still asked per project: assembly exterior
  conditions, catalog misses, project name, the DHW tank/heater split,
  project metadata conflicts outside the approved table (number, Phius
  number, Dropbox link), paired equipment on the older single-table
  heat-pump layout, and tables that may have a target (heater and
  heat-pump variants, the Wave C window tables until §3.2).

## Phase 5 §3.2 merged (#135, 2026-12-09)

Window types from the Airtable unit, frame-type and glazing-type tables, for
projects whose V0 holds none (`_v0_transform_airtable_windows.py`, map
section `window_units`). Units sharing a name stem form one type, placed on
a grid by the column and row numbers in their names; a unit spans down its
column to the next unit, must be as tall as the rows it spans, and must
agree with the units sharing its row or column, or its type is excluded. Row 1 is the bottom row by default; bases differ, so a
type with more than one row raises a per-project question. Frames and
glazings resolve against the catalog by exact name as V0's do. Units with no
width or height are excluded, never sized by guess. Install psi links are
counted, not assigned.

- Dry run of the nine Wave C projects: 324 window types built from 453
  units (134 with every frame and glazing, 190 geometry only); 100 units
  excluded, all for having no width or height (two bases record none).
  Every frame and glazing name misses the catalog (65 frame and 11
  glazing rows across the projects), so no full window type can load until each is aliased or
  added to the catalog.
- V0 holds no computed window values for these projects. Compared instead,
  against Airtable's own formula and lookup columns: every element's grid
  size equals the unit's metric width and height, and every per-side frame
  and glazing name equals the unit's lookup.
- Two pairs of projects hold identical window units (one pair is a
  template's rows); each project's report asks whether they are its own.
- Projects with V0 window types and the pilot rebuild byte-identical.

## Known gaps between transform and target (found by the PR B review)

Neither gives a false pass: the loader's read-back diff fails, but only
after the project is created.

- Manufacturer filters: the target sorts and de-duplicates the allow-list
  case-insensitively and refuses one that strands a picked manufacturer;
  the transform sorts with Python's default order. An order-only or
  refused filter shows up late. Fix in the transform before Phase 5.
- A bundle that uses the target's default frame or glazing anywhere but
  first: the temporary window type adds the default first, so the project
  rows come back in a different order (rows and references are right).

Handled by the loader after review round 2: a blank room ceiling height
(row tables are sent twice, so the defaults a replace fills on new rows are
cleared) and a membrane layer's thickness (restored after the pick).

## Verification ledger

| Date | Check | Method | Result |
| --- | --- | --- | --- |
| 2026-12-02 | Dump equals live at dump time | Row counts, 19 tables, dump against live | Equal |
| 2026-12-02 | V0 unchanged between the dump and the end of the snapshot run | Count, max id and a content fingerprint for 11 tables, dump against live after the run | Equal; the newest timestamped V0 edit predates the dump by five weeks |
| 2026-12-02 | Snapshot V0 rows equal the dump | Independent parse of the dump, outside the extractor: per-project assembly and aperture counts, totals for 11 tables | Equal, no orphans |
| 2026-12-02 | Pilot rows are content-faithful | Field-by-field comparison of every pilot segment row against an independent dump parse | 0 differences |
| 2026-12-02 | Catalog rows captured for every reference | Every material, frame and glazing id referenced by a project has its catalog row in that project's snapshot; every element's frame and glazing row is present | No gaps, all projects |
| 2026-12-02 | Attachments complete | Attachment ids found by raw text search of the record files against the download index, all projects | 1,784 found, 1,784 on disk |
| 2026-12-02 | File integrity | Extractor's independent pass re-hashed all 1,836 files; reviewer re-hashed all 197 pilot attachments | 0 mismatches; each datasheet's MD5 equals the hash V0 stored at upload |
| 2026-12-02 | Computed values | One response file per assembly and per aperture type | 623 of 623 |
| 2026-12-02 | Extractor calls only read-only V0 handlers | The three allowlisted handlers and their service functions read in the V0 source | Query-only; session closes without commit |
| 2026-12-02 | No secrets in the snapshot | Text search of every snapshot, log and config file for token and password-hash shapes | None |
| 2026-12-02 | No client identifiers in the extractor or its tests | Text search for project numbers, base ids, hosts and names | None |
| 2026-12-02 | Cause of the seven table errors | Each table id read directly from Airtable | Not found in its base (gap 2) |
| 2026-12-02 | Airtable records in the snapshot equal Airtable | Every mapped table re-read directly from Airtable and compared record by record, ids and field content, signed URLs ignored | 521 tables, 12,799 records, all equal. The 7 remaining mapped tables do not exist |
| 2026-12-02 | Directly read tables complete | Attachment ids by raw text search against the download indexes; every new file re-hashed | 26 tables, 134 attachment ids, none missing, 0 mismatches |
| 2026-12-02 | No secrets written by the direct read | Text search of the script, snapshots and logs for token shapes | None |
| 2026-12-02 | Pilot bundle validates | Reviewer loaded the document with the repository's document model, database unreachable | Valid; every row count equals the source |
| 2026-12-02 | Transform is deterministic | Two builds, hash of every bundle file | Identical |
| 2026-12-02 | Pilot envelope is faithful | Layer order, thickness and material per layer against V0 rows; series R summed by hand from V0 values against V0's computed R, assemblies without steel studs | No mismatches; 18 of 18 equal |
| 2026-12-02 | Pilot computed values | The target's own calculators on the bundle against V0's captured values | 19 of 21 assemblies and 36 of 36 window types within 0.5%. The two outside are steel-stud walls: V0 derates the stud layer, the target does not. The rest of the difference is catalog rounding |
| 2026-12-02 | Pilot windows are faithful | All 152 elements against V0 rows: grid, spans, operation, frame per side, glazing | No mismatches |
| 2026-12-02 | Unit conversions | Converted values against Airtable's own SI formula columns for two tables | Equal to five decimals or better |
| 2026-12-02 | Asset manifest | Every file present and re-hashed; every placeholder id in the document resolves to a manifest entry | 213 files, 0 missing, 0 mismatches |
| 2026-12-02 | Transform code hygiene | 16 tests in isolation, lint, format, type check, boundary check; text search for client identifiers | Pass; none found |
| 2026-12-02 | Owner's answers applied | Rebuilt bundle read back: every project material, frame and glazing carries a catalog origin whose catalog name equals the row name; promoted room airflows against Airtable's own SI formula columns; promoted tags and bedroom counts against the source | 11, 20 and 7 of 11, 20 and 7; airflows equal to five decimals; no mismatches |
| 2026-12-02 | Pilot computed values after aliases | The target's calculators on the rebuilt bundle against V0's captured values | 19 of 21 assemblies (the two steel-stud walls outside) and 36 of 36 window types within 0.5% |
| 2026-12-02 | D-4 comparison, production side | Two claims re-read from production through the read-only tools | Both hold |
| 2026-12-02 | Backend CI gate | `make ci-backend` locally: format, lint, boundary check, type check, migrations, full test suite | Pass; 2,044 tests |
| 2026-12-02 | Pilot loads into local dev | Spike: existing agent tools plus browser-session routes for project create, upload, status items and weather source. Reviewer read the saved document from the local database and compared it with the bundle | Valid; every count equal; assemblies and rooms equal value for value; window types equal by resolved names; no placeholder ids left; 110 asset ids |
| 2026-12-02 | Custom single-select on equipment tables fails in the target | Reproduced in the spike project on one equipment table, through two write routes | Confirmed; rooms unaffected |
| 2026-12-02 | PR A, new agent tools | Local `make ci` on the branch head: backend 2,053 passed; frontend one known workstation-only failure, build passes. GitHub CI on the last reviewed head: backend and frontend green | Implemented on branch; PR #129 open |
| 2026-12-02 | PR A review | One adversarial pass before opening (nine items fixed); two Codex review cycles on the stronger model (two findings, then one; all fixed, every thread answered) | The last fix (`b68e9bd5`, wrong-container argument errors) landed after the second cycle and is unreviewed: it is owed one review pass before this packet is archived |
| 2026-12-09 | Six pilot answers applied | Override file updated; the transform now lets a per-project table map replace the default one for the same source (one new test). Rebuilt bundle read back field by field | Valid; 0 open decisions; 4 assemblies carry the new exterior conditions; the 4 DHW rows are heaters with model, size, temperature, UEF, volts and phase; 20 of 20 bridges carry their drawing as a datasheet; ERV moisture recovery set; computed-value check unchanged (19 of 21, 36 of 36). Transform tests, lint, format, boundary and type checks pass; the full backend suite was not run (local test database down) |
| 2026-12-09 | PR A merged | Squash-merged on Ed's instruction; CI green on `b68e9bd5`, merge state clean | `main` at `7769c49f`. `b68e9bd5` merged without review; the review pass is still owed |
| 2026-12-09 | PR B loader, pilot into local dev | `scripts.v0_load` against a fresh local project, agent tools only (local user-scoped token for the fixture user, revoked after). Backend request log over the token setup, both runs and the read-back: apart from the token setup's login and token issue, every request is `POST /mcp/` | Pass: preflight clean; 132 files uploaded; draft diff 0 unexpected, 54 allowed (`synced_at` and `catalog_schema_version` on 20 frames and 7 glazings); every table count equal; no placeholder id left; 21 of 21 assembly R and 36 of 36 window U equal the report (tolerances 1e-4 m²K/W, 5e-4 W/m²K; R tightened to 2e-6 in round 3); 8 status items equal, undated done item kept undated. About 14 s, 127 tool calls |
| 2026-12-09 | Saved pilot version | Saved as "V0 import" by the loader (`--save-as`, local only); independent read-back of the active version through agent tools | Source `version`, no draft; 0 unexpected differences; counts equal; model file extracted (295 spaces); weather source attached; 132 assets |
| 2026-12-09 | PR B loader tests | 19 focused tests (40 after three review rounds) on a synthetic bundle and a fake MCP server: full round trip, call order, preflight lists every problem and writes nothing, refused number, no save outside a loopback API, failed verification never saves, status dates, upload duplicates, remap, diff allow-list, table order, option lists, batching | Pass |
| 2026-12-09 | PR B backend gate | `make ci-backend` on the branch: format, lint, boundary check, type check, migrations, full suite | Pass; 2,105 passed, 7 skipped |
| 2026-12-09 | PR B review round 1 | Codex (gpt-6.2-sol) on the loader commit: 8 P1, 9 P2, 1 P3. Fixed: catalog rows merging into one pick, bytes re-hashed before PUT, model file must extract, full-manifest preflight, token shape and https for remote APIs, no environment proxy, null-on-both-sides and non-finite checks, truncated catalog searches, MCP reply timeout, paths inside the snapshot folder, status items in batches of 50, link cycles in preflight, upload batches capped by size, spec failure rule. Declined: room ceiling height and membrane thickness (listed above; caught by the diff). Pilot re-run on a fresh local project after the fixes | Pass: 0 unexpected, 54 allowed, counts equal, computed and status checks equal, model file extracted |
| 2026-12-09 | PR B review round 2 | Codex (gpt-6.2-sol) on `7238ca8a`: 7 P1, 7 P2. Fixed: null manufacturer filters, symbolic ids with `-` and `_`, one weather file required and its source checked, row tables replayed so new-row defaults do not stick, membrane thickness restored, status items paired by created id, oversized assemblies in preflight, stale evidence cleared, omitted computed values and duplicate names fail, bare API origin, unreadable files listed, project number trimmed. Declined: default-product order and filter canonical order (listed above; caught by the diff). Pilot re-run on a fresh local project | Pass: 0 unexpected, 54 allowed, counts equal, computed, status, model and weather checks equal |
| 2026-12-09 | PR B review round 3 | Codex (gpt-6.2-sol) on `6ba9ab90`: 3 P1, 10 P2. Fixed: symbolic ids remapped only in reference positions, split membrane layers in preflight, stale evidence cleared before startup, saved version re-read and diffed, one U result per window type, R tolerance at the tools' precision (2e-6), model link's asset and name checked, duplicate model links skipped, project metadata (client included) checked, server error text redacted, one upload intent per file right before its PUT. Declined again: default-product order, filter canonical order. Pilot re-run on a fresh local project, saved as "V0 import" | Pass: 0 unexpected, 54 allowed; counts, computed (R to 2e-6, U to 5e-4), status, model, weather and project metadata equal; saved version re-diffed with 0 unexpected |
| 2026-12-09 | PR B review round 4 (final) | `main` merged into the migration branch so the PR shows the loader alone (12 files). Membrane thickness tested through the real envelope handlers (a 30 mm membrane keeps 30 mm; without the restore it fails at 1 mm). Codex (gpt-6.2-sol) on `870e1780`: 3 P1, 4 P2. Fixed: exact stored-value diff with booleans by type, U at four places (5e-5), one file per symbolic asset id, blank `--save-as` refused. Logged for before Phase 5: missing MIME type, blank model title and untrimmed project metadata, each failing after create rather than in preflight | Pilot's saved version re-diffed offline with the exact comparison: 0 unexpected, 54 allowed; the target's window calculator on the saved document against the report: 36 of 36 at 5e-5, largest difference 0.0. `make ci-backend`: 2,132 passed |
| 2026-12-09 | Owed review of `b68e9bd5` (#129's unreviewed last commit) | Codex (gpt-6.2-sol), not posted (PR merged); the P1 re-checked by listing the built server's tools | **P1 confirmed:** `create_project.cert_programs`, both `items` arguments, `complete_asset_uploads.asset_ids` and `update_status_item.changes` publish no JSON type, so the input schema says "any value" where the contract says list or object; the tool-inventory check compares names only. Fix before the production deploy: keep the arguments permissive at runtime, publish the types with `WithJsonSchema`, and assert the shapes in `tools/list`. P2 (reviewer's word, not re-checked): malformed `changes` errors carry no `changes` path; no test sends malformed input with an under-scoped token |
| 2026-12-09 | Production deploy of #129 and #131 | Deploy Production workflow dispatched from `main` on Ed's request (run 48396657112); only these two PRs were undeployed (production was at `9983adb7`). Migration 20261202_0015 changes two CHECK constraints only and has a downgrade, so no manual backup beyond PITR and the nightly dump | Run green. API `/api/v1/version` and web `/version.json` both `bea03971`; `/ready` 200 with `db: true`; www and v0 200. The migration ran (the service migrates before it starts). Not verified: the new tools in production's `tools/list`; checked at the first Phase 4 call, which needs a `project:create` token Ed approves |
| 2026-12-09 | Phase 4: pilot loaded into production | D-6 freshness check first: every Airtable table the pilot reads (20 V0-route, 3 direct) re-read and compared record by record: 23 of 23 equal, so the bundle stood. Loader run with a user-scoped token holding `project:create` that Ed approved (separate credential file). It created the project and loaded everything through the weather source, then stopped on a client-side transport error before the status items (server logs: no error, and the request never arrived). Status-item step re-run alone: 8 created, 0 mismatches. Id maps rebuilt read-only (catalog by preflight, frames and glazings by catalog record, assets by SHA-256) and the loader's own verify run on the draft | Pass: 0 unexpected, 54 allowed; counts equal; 21 of 21 assemblies and 36 of 36 window types equal the report; status, model, weather and project metadata equal; 132 files attached. Draft unsaved; project id in the private ledger |
| 2026-12-09 | Phase 4: pilot accepted | Ed reviewed and saved the draft. Read back from production: one version, "Working", no draft open; the loader's verify re-run on the saved version | 0 unexpected, 54 allowed; counts, computed values, status, model, weather and metadata equal. Phase 4 exit met; loader lessons are the follow-ups above |
| 2026-12-10 | Merge mode review (#139) | Gemini (gemini-4-neon-xhigh, findings checked by Claude Sonnet) on `cdc338af`, then on the fixes `0b74946e` | Round 1: 1 P1 (a finish run stopped after its save could not be rerun) and recovery gaps, fixed with tests. Round 2: no P0/P1; three edge cases left (mistyped `--finish`, a bundle with no status items, a save landing during the finish run). Backend 2,227 passed, 7 skipped; CI green |
| 2026-12-10 | Wave D: 2242 merged in production | Loader `--merge-into` (draft), Ed's review, then `--finish` | Draft and saved version: part A 0, part B 0; no placeholder ids left; R equal. 57 files uploaded for the rows; 10 status items created, 0 mismatches; weather source attached and read back. Saved in «Working», not as a named version |
| 2026-12-10 | Wave E: 2211 loaded and saved in production | Capture re-read from Airtable (13 of 13 tables equal); loader into local dev, then production draft; Ed's review; `--resume --save`; independent read-back of the saved version | Local and production: 0 unexpected, 44 allowed; counts, computed values and status equal; no draft left; owner Ed. 21 files, 10 status items |
| 2026-12-24 | Phase 6: V0 suspended | Render's record for the three resources, read-only, and a request to each public V0 URL. Ed confirmed the suspension was intended | Web service suspended 2026-12-10 22:01:09 UTC and static site 22:01:20 UTC, both by the workspace user; Postgres status `suspended`, last changed 22:00:20 UTC the same day. All three URLs return 503 «suspended by its owner». The production app is unaffected |
