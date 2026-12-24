---
DATE: 2026-12-02
TIME: 17:40 EST
STATUS: Scoped — draft for Ed's review
AUTHOR: Claude (with Ed May)
SCOPE: Pipeline design and phase sequence for the V0 migration and retirement.
RELATED: README.md; PRD.md; STATUS.md
ISSUE: https://github.com/bldgtyp/ph-navigator/issues/128
---

# Legacy V0 migration — plan

## 1. Pipeline

```text
V0 Postgres ─┐
V0 bucket ───┼─► EXTRACT ─► raw snapshot ─► TRANSFORM ─► bundle + report ─► LOAD ─► draft ─► owner review ─► saved version
Airtable ────┘   (once)      (immutable)     (pure, repeatable)              (local, then prod)
```

Three stages with a file boundary between each. A stage can be rerun without
touching the one before it.

### 1.1 Extract

| Source | Route |
| --- | --- |
| V0 Postgres rows | Parsed from the cold backup file, never from the live database |
| V0 computed values | Read from V0 itself, read-only |
| V0 bucket files | The object URLs stored in the V0 rows |
| Airtable records, linked bases | Read through V0, one call per mapped table |
| Airtable attachments | The URLs in those records, downloaded in the same pass |
| Airtable schema, unmapped tables, unlinked or old-layout base | Airtable's own API, read directly to disk (D-9) |
| Cold backup | One `pg_dump` custom-format file of the whole V0 database, checked table by table against live |

Access details for every route (hosts, routes, credentials) are in the
private ledger, not here. No route writes to V0 or Airtable, and no secret
is written to disk.

Output is the raw snapshot in PRD §5.1, written under
`working/legacy-v0-migration/snapshots/<project>/`.

### 1.2 Transform

A pure function from a snapshot to a bundle and a report. It lives in the
repository as generic code and holds no project identity; per-project
mapping overrides live beside the snapshot.

- **Mapping config.** A default map for the standard base template (table
  key → target table, column → built-in field) plus an optional per-project
  override. Both are data files, kept private beside the snapshots until
  the map has been reviewed; the engine in the repository holds no column
  names. A column with no built-in target becomes a custom field of the
  closest type; a column that is a formula, lookup or rollup in Airtable is
  dropped and reported, since the target computes its own.
- **Catalog resolution.** Resolve each V0 material, frame and glazing id to
  its V0 catalog row, then match the row name exactly against the
  PH-Navigator catalog. Match → copy values, set `catalog_origin`. Miss →
  project-only row carrying V0's values.
- **Units.** V0's relational tree is SI. Airtable columns carry their unit
  in the column name; the map states the conversion per column.
- **Ids.** Row ids are minted deterministically from the source id, so a
  rerun produces the same bundle.
- **Inherited rows.** Project bases were made by duplicating an earlier
  project's base, so a base can still hold another project's rows. A row
  whose record id and content are identical in another project's snapshot
  is flagged in the report, table by table, and the owner decides whether
  it belongs to this project. Nothing is dropped silently.
- **Validation.** The assembled document is validated with the repository's
  own document validator before the bundle is written.

### 1.3 Load

**Decided 2026-12-02: Path A.** Path B is kept below as the recorded
alternative.

**Path A — agent write surface (chosen).** The loader is a client of
the MCP tools: create the project, upload assets, replace tables, apply
envelope and aperture commands, leave a draft.

What the MCP surface covers today: table replace for rooms, space types,
thermal bridges, install types, all equipment tables and aperture types;
envelope commands for assemblies and project materials; aperture commands
for frame and glazing picks and manufacturer filters; attach; HBJSON file
link; save.

What it lacks, all of which exist on the cookie-session REST API only:

1. **Create a project**, with its metadata (client, programs, Phius
   fields).
2. **Upload an asset** (upload-intent + complete-upload).
3. **Write a status item** (needed only if certification status steps are
   in scope).

Project frames and glazings have no direct write; they arrive through
aperture picks. Whether that holds at volume is the Phase 3 spike. Project
location is not needed: V0 stores none.

- The same loader runs unchanged against local dev and production.
- Every write passes draft, etag and document validation, and is audited.
- No production database access, no production operator script, and loader
  fixes need no deploy.
- Cost: one feature PR adding three or four MCP tools, plus one production
  deploy, before Phase 4. If the aperture spike fails, a fourth gap
  (direct frame and glazing write) is added to that PR.
- The project owner is the token's issuer, so each partner's projects load
  under that partner's token.

**Path B — committed import script run on the production host.** A script
under `backend/scripts/` builds the document and calls the repository and
asset services directly, guarded by `--confirm-production`.

- No new MCP tools; owner is a parameter.
- Bundles and file bytes must first be shipped to the production host.
- Bypasses the draft spine unless it re-implements those checks.
- Every script fix is a merge plus a production deploy, and each run is a
  production operator action needing its own explicit request.

A third route, running the script locally against the production database
URL and bucket keys, is rejected: the repository discourages it and it puts
production secrets on a workstation.

### 1.4 Review and save

The loader stops at a draft. The owner opens the project, the diff and the
mapping report are checked against PRD §6, and only then is the draft saved
as a named version marking the import. A rejected load is discarded as a
draft; nothing persists.

Rerun rule: the loader refuses to create a project whose number is already
live. Loading into an existing project is a separate, explicit mode.

## 2. Pilot

One pilot, a typical current-template project that has every kind of data
V0 owns: assemblies and aperture types in V0 Postgres, steel-stud and
continuous-insulation segments, bucket datasheets, manufacturer filters, a
full set of mapped Airtable tables, and a model file. It is named in the
ledger. (Decided 2026-12-02; the project first proposed turned out to be an
empty shell in V0 and is now handled as a special case in Phase 5.)

No batch work starts until the pilot is accepted in production.

Two paths the pilot does not exercise get their own checkpoint in Phase 5,
each with the same local-first review as the pilot:

- **Windows or assemblies built from Airtable tables**, for projects where
  V0 holds none.
- **The old-layout base**, which needs its own mapping.

## 3. Phases

### Phase 0 — Decisions

Decisions D-1 to D-4 and D-6 are recorded in `STATUS.md`. Remaining: open
the GitHub issue.

### Phase 1 — Backup and snapshot (read-only)

1. Cold export of every V0 table, stored in the office archive.
2. Build the extractor. Snapshot the pilot.
3. Snapshot every remaining project. This is cheap and removes all time
   pressure from later phases.
4. Verify each snapshot: counts against V0, every attachment present and
   hashed.

Exit: every project has a verified snapshot. From here V0 is needed only
as a convenience for side-by-side review.

### Phase 2 — Transform and mapping report (no writes anywhere)

1. Schema census across all snapshots: which table keys and columns occur,
   how often, in what types. This sets the default map.
2. Build the transform. Produce the bundle and report for the pilot.
3. Ed reviews the report: what mapped, what became custom fields, what was
   dropped, which catalog names missed.
4. Produce the old-versus-new comparison for each project that already
   exists in PH-Navigator (D-4). No writes; Ed decides each.

Exit: pilot report accepted. This is the cheapest point to change scope.

### Phase 3 — Load path and local pilot

1. Spike the unproven writes against local dev: aperture types with frame
   and glazing picks at volume; segment fields through envelope commands.
2. Build the load path (D-2: the missing MCP tools via the normal PR loop,
   then the loader).
3. Load the pilot into local dev. Run the PRD §6 checks. Ed reviews in the
   browser.

Exit: the pilot passes locally.

### Phase 4 — Production pilot

1. Deploy the load-path feature (explicit production deploy).
2. Load the pilot into production as a draft. Check, review, save.

Exit: pilot accepted in production. Fold any lessons into the map and the
loader.

### Phase 5 — Remaining projects

1. First owner's projects, one at a time. Each: transform → report → local
   load → production draft → review → save → ledger row. Order: projects
   whose data is all in V0 first.
2. Checkpoint: the first project whose windows or assemblies come from
   Airtable tables. Stop for Ed's review of that mapping before the rest of
   that group.
3. Checkpoint: the old-layout project, last in the first owner's set, with
   its own mapping.
4. Projects that already exist in PH-Navigator follow Ed's per-project
   decision from Phase 2.
5. Second owner's projects, under that owner's token, same loop.

Exit: every ledger row is `migrated` or `not migrating`.

### Phase 6 — Retire V0

1. Recheck the PRD §7 gates. Search every sibling repository and the
   partners' tooling for the V0 URLs.
2. **Done 2026-12-10** (the database too; billing check not recorded).
   Suspend the V0 web service and static site. Confirm from Render's own
   documentation, at that time, what suspension does to billing for the web
   service and for the database.
3. Soak for at least six months: no removal is considered before 2027-06-10
   (Ed, 2026-12-24).
4. On Ed's explicit instruction per resource: delete the web service, the
   static site, the database (after a final export), the V0 custom-domain
   DNS record, and the V0 cloud bucket; revoke the Airtable tokens V0
   stored; archive the V0 repository.
5. Docs pass: update the production and migration contracts in `context/`,
   archive this packet.

## 4. What gets built

| Piece | Where | Notes |
| --- | --- | --- |
| Extractor | Repository script, generic | Reads project identity from a private config file |
| Transform + default map | Repository, generic, unit-tested on synthetic fixtures | No client data in tests |
| Per-project overrides, snapshots, bundles, reports, ledger | `working/legacy-v0-migration/` | Private |
| Load-path feature (Path A) | MCP: create project, upload asset | Its own small packet and PR |
| Loader | Repository script, generic | Local and production targets |
