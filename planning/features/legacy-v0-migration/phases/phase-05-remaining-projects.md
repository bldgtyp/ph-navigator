---
DATE: 2026-12-09
TIME: 18:30 EST
STATUS: All waves done 2026-12-10; exit met (every project migrated or not migrating). Closeout pending.
AUTHOR: Claude (with Ed May)
SCOPE: Phase 5 of the V0 migration: how the 26 remaining projects reach production, in what order, and what has to be built or decided first.
RELATED: ../PLAN.md §2 and §3 (Phase 5); ../PRD.md §6; ../STATUS.md; phase-03-load-path.md
ISSUE: https://github.com/bldgtyp/ph-navigator/issues/128
---

# Phase 5 — remaining projects

Project identities, the per-project order and each project's wave are in
the private ledger (`working/legacy-v0-migration/LEDGER.md`, "Phase 5 run
sheet"). This file holds only counts and rules.

## 1. Where the 28 V0 projects stand

| Group | Projects | State |
| --- | --- | --- |
| Pilot | 1 | Migrated (Phase 4) |
| Not migrating (D-7) | 1 | Done |
| Remaining | 26 | Transform dry run 2026-12-09: every bundle validates |

Dry run of the transform on all 26 (offline, private output in
`working/legacy-v0-migration/logs/phase5-dryrun/`):

- **Every document validates.** The largest is 1.15 MB, 14% of the 8 MiB
  cap.
- **Computed values.** Assemblies outside 0.5% occur only in the 12
  projects that have steel-stud segments, the same cause as the pilot's two
  walls (V0 derates the stud layer; PH-Navigator does not). Every window
  type that loads is within 0.5%.
- **302 owner decisions in total**, 2 to 19 per project. Most repeat a
  question already answered for the pilot (§4.1).
- **Two transform gaps.** Nine projects have no window types in V0, and
  their windows live only in Airtable tables (frame types, glazing types,
  window units). The transform does not build windows from those tables
  yet, so those bundles load with no windows. One of the nine also keeps
  its assemblies only in Airtable. The old-layout base (D-8) maps no
  envelope at all yet.

## 2. Waves

| Wave | Projects | Owner | Needs before it can load |
| --- | --- | --- | --- |
| A | 9 | Ed | Standing answers (§4.1), tool fixes (§3.1) |
| B | 4 | John | Wave A rules, plus John's own project-create approval |
| C | 9 | Ed 4, John 5 | Airtable window builder (§3.2); checkpoint on the first one |
| D | 3 | Ed 2, John 1 | D-4: back up, compare, decide per project (already in PH-Navigator) |
| E | 1 | Ed | Old-layout mapping and the two D-8 glazings in the catalog |

Wave A first because every one of its paths was exercised by the pilot.
Within a wave, smaller projects first.

**Ownership.** The loader makes the token's issuer the owner, and
PH-Navigator has no ownership transfer. John's projects therefore load
under a project-create token that John approves at the device-approval
page while signed in as himself. The credential is stored here in its own
file, next to Ed's, and is revoked when his projects are done.

## 3. Work before the first Phase 5 load

### 3.1 Fixes (one PR into the migration branch)

**Implemented on branch `fix/v0-phase5-tool-fixes` (2026-12-09), not
merged.** Evidence in STATUS.md, "Phase 5 §3.1 on branch". Open decisions
across the 26 dry runs: 302 → 129.

- The five tool follow-ups in STATUS.md "Known follow-ups in the tools",
  each with a reproducing test first.
- The two review follow-ups from #132: a maps file from before #132 (no
  `steps` list), and a break in a second status-item batch.
- Standing answers in the default map (§4.1), so they stop being asked per
  project.

### 3.2 Airtable window and assembly builder (Wave C)

**Windows implemented on branch `feat/v0-airtable-windows` (2026-12-09),
stacked on §3.1, not merged.** Evidence in STATUS.md, "Phase 5 §3.2 on
branch". **No assembly builder:** the one Wave C project without V0
assemblies has no Airtable material or layer tables, only a list of
assembly type names (copied from a template base), so there is nothing to
build layers from. Its assemblies need another source or stay empty; that
is a decision for its owner.

A transform addition: window types from the Airtable frame-type,
glazing-type and window-unit tables, matched to the production catalog by
name as V0's own windows are, and assemblies from Airtable material and
layer tables for the one project that needs it. Its own PR with synthetic
tests. Checkpoint per PLAN §3: Ed reviews the first such project's windows
before the rest of the wave.

### 3.3 Server defect: custom single-select on equipment tables

Open since the spike (phase-03 §5.1). Until it is fixed, select columns on
equipment tables load as text. P3-4 recommended fixing it before the
remaining projects. It is a production deploy, so it needs its own request.

## 4. Decisions for Ed

### 4.1 Standing answers

**Approved 2026-12-09.**

Apply the pilot's answers to every project as defaults, so a project's
report asks only what is particular to it:

| Question (projects asking) | Standing answer |
| --- | --- |
| Evidence status mapping (24) | As listed, as for the pilot |
| Status items from CONFIG (23) | As listed |
| ERV energy recovery → Moisture Recovery % (23) | Yes |
| Computed columns (22) | Promote the ones with a built-in target; drop the rest |
| No target table (18) | D-5: stays in Airtable and the snapshot |
| Inherited rows (11) | Keep all |
| Model files (7) | Latest only |
| Thermal-bridge drawings (8) | Datasheet slot |
| Heat-pump data types, paired equipment (8) | The pilot's rules |
| Client (26) | Empty unless Ed names one |

Still asked per project: the project name when V0 and CONFIG differ (a
copied base's CONFIG can carry another project's name), exterior condition
per assembly, catalog names that miss, and how DHW rows split between
tanks and heaters.

### 4.2 Open questions

**Decided 2026-12-09: all four as recommended** (accept and list steel-stud
differences; local load only for checkpoint projects; Save As "V0 import";
fix the equipment single-select defect before Wave A).

1. **Steel-stud derating.** 12 projects have steel-stud segments. Accept
   the R-value difference and list it, as for the pilot, or add derating
   to PH-Navigator's calculator first? Recommendation: accept and list it;
   derating is calculator work with its own packet.
2. **Local dry-run load per project.** PLAN Phase 5 loads each project
   into local dev before production. Local dev lacks most of the
   production catalog's frame and glazing rows, so this step needs a
   catalog sync first. Recommendation: local load only for checkpoint
   projects (the first of Wave C, and Wave E). The production load stops
   at a draft, verifies itself, and `--resume` recovers interruptions.
3. **Saved version name.** "Save As → V0 import" for every project, or
   save into "Working" as the pilot was? Recommendation: Save As, so the
   import is a named version (PRD §6.6).
4. **Server defect §3.3:** fix and deploy before Wave A, or load equipment
   select columns as text and fix later? Recommendation: fix first.
   Converting text back to selects in 25 projects later costs more than
   one deploy now.

## 5. Per-project loop

1. D-6 freshness check (`pilot_freshness.py <bt>`); rebuild the bundle if
   anything changed.
2. Transform; Ed answers the project's remaining decisions in its override
   file.
3. Loader to production (`v0_load.py --save`, `--resume --save` after an
   interruption). It verifies itself (read-back diff, counts, computed
   values) and, only on a PASS, saves the draft into the project's active
   version, then diffs the saved version again. A failed verify leaves the
   draft unsaved.
4. Ed reviews in the browser when he chooses. Authorized by Ed 2026-12-10
   after Wave A ("you should be able to save without me"); before that the
   load stopped at the draft and Ed saved each one (all 13 into "Working",
   not Save As "V0 import").
5. Ledger row: `migrated`, with the verify evidence.

Measured on the pilot: about 4 minutes of loading per project, most of it
uploads. Ed's time per project is the decisions plus the review.

Exit: every ledger row is `migrated` or `not migrating`.
