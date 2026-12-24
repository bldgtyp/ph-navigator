---
DATE: 2026-12-02
TIME: 17:40 EST
STATUS: Scoped — scope (Tiers 1–3) accepted by Ed 2026-12-02
AUTHOR: Claude (with Ed May)
SCOPE: Behavior contract for the V0 → PH-Navigator project migration and the V0 retirement.
RELATED: README.md; PLAN.md; context/technical-requirements/stack-auth-migration.md §14 (older sketch, superseded by this packet where they differ)
ISSUE: https://github.com/bldgtyp/ph-navigator/issues/128
---

# Legacy V0 migration — PRD

## 1. Goal

1. Every project in V0 is either present and verified in PH-Navigator, or
   explicitly dispositioned as "not migrating" by its owner.
2. Nothing V0 holds is lost when V0 is switched off.
3. The V0 web service and V0 Postgres are deleted and stop billing.

## 2. What V0 actually holds (verified 2026-12-02, read-only)

Counts are from the live V0 database; identities are in the private ledger.

| | Count |
| --- | --- |
| Projects | 28, split between two owners (17 / 11) |
| Projects linked to an Airtable base | 27 |
| Airtable table mappings | 528 rows, 43 distinct table keys |
| Assemblies / layers / segments | 186 / 723 / 1,119 |
| Aperture types / elements | 437 / 1,154 |
| Datasheet files (cloud bucket) | 26 |
| Material photos | 0 |
| Manufacturer filter rows | 180 |

### 2.1 Three classes of data

**Class A — owned by V0, lost at shutdown unless moved.**

- The project row: name, project number, Phius number, Phius Dropbox link,
  owner.
- Assemblies → layers → segments (material, width, steel-stud spacing,
  continuous-insulation flag, specification status, notes).
- Aperture types → element grid → per-side frame picks and glazing pick,
  operation.
- Datasheet files in the V0 cloud bucket, attached to segments.
- Per-project manufacturer filters.
- The link from each project to its Airtable base and the per-project table
  map (which Airtable table plays which role).

**Class B — displayed by V0, stored in Airtable, survives shutdown.**

- Certification status steps (a key/value config table).
- Equipment tables: ventilators, pumps, hot-water tanks, fans, lighting,
  appliances, each with a datasheet attachment.
- The model file history: HBJSON and EPW attachments, by date.

**Class C — in the Airtable base, never displayed by V0.**

Rooms, thermal bridges, window units and install psi-values, heat-pump
tables, space types, summary and certification tables, drawing lists, and
one-off tables that exist in only one or two bases.

Airtable bases are schemaless per project: table and field names vary, and
older bases predate the standard template entirely.

### 2.2 Findings that shape the plan

- **Catalog foreign keys do not carry over.** V0 keys materials, frame types
  and glazing types by Airtable record id. PH-Navigator's catalogs derive
  their ids from the row name and store no legacy id. The only join is the
  exact name. A spot check found most names present and some absent (air
  layers, placeholder "default" rows, a few manufacturer rows).
- **Airtable attachment URLs expire** within hours. Files must be downloaded
  at extract time; a URL is never a migration artifact.
- **Linked bases can be read through V0**, so the migration needs no new
  Airtable credential for those. Details are in the private ledger.
- **The asset plan in the older sketch is obsolete.** It assumed a shared
  bucket and reusable URLs. PH-Navigator assets are project-scoped rows with
  server-generated keys, so every file is re-uploaded.
- **Some projects already exist in PH-Navigator** under the same project
  number, and the number is unique among live projects. Each needs an owner
  decision (merge, skip, or replace).
- **At least one V0 project is an empty shell**: a row with no Airtable link,
  no assemblies and no apertures, whose real data is in an Airtable base of
  an older layout.
- **V0's relational tree is uneven.** Ten projects have no aperture types
  in V0 and three have no assemblies, yet their Airtable bases carry
  window-unit and assembly tables. Datasheet files exist on three projects
  only. Steel-stud segments occur in about half the projects.

## 3. Scope

### 3.1 In scope

| Tier | Data | Why |
| --- | --- | --- |
| 1 | Class A, all of it | Required before shutdown |
| 2 | Class B that has a target table | Parity with what V0 showed |
| 3 | Class C that has a target table (rooms, space types, thermal bridges, install psi-values, heat pumps, hot-water heaters, electric heaters) | The base is already being read; the marginal cost is a mapping |

Every project also gets a **raw snapshot** (section 5.1) regardless of tier.

### 3.2 Target mapping

| Source | Target in PH-Navigator | Write path |
| --- | --- | --- |
| Project row | Project record + document `project` block | Project create |
| *Source-of-truth rule for envelope and windows* | V0's rows where the project has any. Where V0 has none and the Airtable base has assembly or window-unit tables, those tables are the source. | — |
| Assemblies / layers / segments | `assemblies` + `project_materials` | Envelope commands |
| V0 material catalog rows referenced | `project_materials`, `catalog_origin` set on exact-name match, otherwise project-only | Envelope commands |
| Aperture types / elements | `apertures` | Aperture commands or table replace |
| V0 frame / glazing rows referenced | `project_frames` / `project_glazings`, same name-match rule | Aperture picks |
| Segment datasheets (bucket) | Datasheet attachment on the project material | Asset upload + attach |
| Manufacturer filters | `manufacturer_filters` block | Aperture command |
| Ventilators, fans, pumps, tanks, appliances | The matching `equipment.*` table; unmapped columns become custom fields | Table replace |
| Equipment datasheet attachments | Datasheet attachment on the row | Asset upload + attach |
| Rooms, space types, thermal bridges, install psi-values, heat pumps | Matching table; unmapped columns become custom fields | Table replace |
| Thermal-bridge and install calculation PDFs | The table's PDF attachment slot | Asset upload + attach |
| Latest HBJSON (+ EPW) | Model tab file list | Asset upload + file link |
| Certification status steps | Project status items | Status-item write (to confirm in Phase 2) |

### 3.3 No target today — stays in Airtable and in the snapshot

Lighting fixtures, domestic hot-water piping tables, assembly-level
calculation PDFs (assemblies have no attachment slot), older HBJSON history
beyond the latest file, summary / certification / drawing / purchasing /
schedule tables, and the non-status rows of the config table.

Giving any of these a home is new product work with its own packet. This
migration does not add tables.

### 3.4 Out of scope

- Airtable bases that have no V0 project.
- Deleting or changing anything in Airtable. Bases stay as they are.
- Any change to the V0 application or database. V0 is read-only throughout.
- Automatic or scheduled migration. Each project is run deliberately.

## 4. Principles

1. **Snapshot first.** Everything is extracted to an immutable local snapshot
   before any transform. The transform and load never read a live source.
   This makes runs repeatable and makes shutdown safe independent of how good
   the mapping is.
2. **One project at a time**, each with its own report and its own
   acceptance.
3. **Local before production.** Every project loads into the local dev stack
   and is checked there first. Production is never the test target.
4. **Through the front door.** Loads go through the same validated write
   surface the app and agents use (drafts, etags, document validation,
   audit), not direct table writes.
5. **Nothing silent.** Every unmatched catalog name, unmapped column, dropped
   value, unit conversion and skipped file appears in the per-project report.
6. **The save is the owner's.** The loader leaves a draft; the owner reviews
   the diff and the page, then the version is saved.

## 5. Artifacts

### 5.1 Raw snapshot (per project, private)

- V0 rows for the project, as JSON, including the referenced catalog rows.
- V0 computed values captured at extract time: assembly R/U-values and
  aperture U-values, for later comparison.
- Every bucket file, with its SHA-256.
- The Airtable base schema and every record of every table.
- Every Airtable attachment's bytes, with SHA-256 and the record and field
  it came from.
- A manifest with counts and the extract timestamp.

Plus one whole-database dump of V0 as the cold backup.

### 5.2 Migration bundle (per project, private)

Target-shaped JSON produced by the transform: one complete project document
that passes the repository's own document validation offline, plus project
metadata, status items, model files, the asset manifest (file → table, row,
field) and an id map naming the ids the loader must remap. The loader
derives its table payloads and command batches from the document, so there
is one source of truth to diff against after a load.

### 5.3 Mapping report (per project, private)

Row counts per source and target table, catalog matches and misses, columns
mapped / promoted to custom fields / dropped, files attached / archived-only,
and warnings (for example steel-stud assemblies).

## 6. Acceptance per project

A project is **migrated** when all of these hold in production:

1. **Counts** match the snapshot: assemblies, layers, segments, aperture
   types, elements, rows per mapped table, attached files.
2. **Files** match by SHA-256.
3. **Computed values** agree with the values captured from V0: assembly
   R-value and aperture U-value within a stated tolerance. Steel-stud
   assemblies are expected to differ (films are counted once in the new
   exporter); those are listed, not failed.
4. **Mapping report** has no unexplained drops.
5. **Owner review**: the owner has looked at the project in the browser and
   accepted it.
6. A named saved version exists that marks the import.

## 7. Gates before V0 is switched off

1. Every V0 project is `migrated` or `not migrating` in the ledger.
2. The cold database dump and every snapshot exist in two places.
3. No remaining consumer of the V0 URLs (apps, scripts, Grasshopper
   components, bookmarks the partners rely on).
4. Both partners confirm they have stopped using V0.
5. Suspend first, soak, then delete. Deletion is a separate explicit
   instruction from Ed for each resource.

## 8. Risks

| Risk | Mitigation |
| --- | --- |
| Edits made in V0 after its snapshot | Agree a freeze date per owner; re-snapshot is cheap |
| Per-base schema variance makes a generic mapping brittle | Default mapping for the standard template + a small per-project override file; report everything unmapped |
| Catalog name misses | Land as project-only rows with V0's own values; nothing is lost, only the catalog link |
| Old-layout bases | Treated as individual cases with their own mapping, after the standard path is proven |
| Aperture and frame/glazing write path through the agent surface is unproven at this volume | Phase 3 spike before committing to the load path |
| Projects owned by the second partner | Loaded under that partner's own token, after the first partner's set is done |
| Document size on the largest project | Check bundle size against the document budget in Phase 2 |
