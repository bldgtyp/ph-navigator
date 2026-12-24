---
DATE: 2026-12-02
TIME: 17:40 EST
STATUS: In progress — Phase 5 exit met, closeout open; Phase 6 started: V0 suspended 2026-12-10, soak under way.
AUTHOR: Claude (with Ed May)
SCOPE: Router for migrating every project out of the legacy V0 app and retiring its Render services.
RELATED: context/technical-requirements/stack-auth-migration.md §14; context/PRD.md §14; context/PRODUCTION_DEPLOYMENT.md
ISSUE: https://github.com/bldgtyp/ph-navigator/issues/128
---

# Legacy V0 migration and retirement

Move every project that lives in the legacy V0 app into PH-Navigator, then
turn the V0 Render services off.

V0 is two data systems, not one. It owns a small relational tree in its own
Postgres (assemblies, apertures, a handful of datasheet files) and displays
the rest live from one Airtable base per project. The migration therefore has
two sources per project and one target.

## Read order

1. [`PRD.md`](PRD.md) — what moves, what does not, how a migrated project is
   judged correct, and the gates before anything is switched off.
2. [`PLAN.md`](PLAN.md) — pipeline design and the phase sequence.
3. [`STATUS.md`](STATUS.md) — current state and the decisions waiting on Ed.
4. [`phases/phase-03-load-path.md`](phases/phase-03-load-path.md) — spike
   findings, new agent tools, loader, pull requests (complete).

## Private companion (gitignored)

This repository is public. Project names, BT numbers, Airtable base ids, the
per-project inventory, per-project field mappings, and every extracted
snapshot live in `working/legacy-v0-migration/`, never here. Start with
`working/legacy-v0-migration/LEDGER.md`.

## Phase map

| Phase | Deliverable | State |
| --- | --- | --- |
| 0 | Decisions recorded; freeze date agreed | Complete; every decision answered (STATUS.md) |
| 1 | Cold backup + raw snapshot of every project | Complete 2026-12-02 |
| 2 | Transform + mapping report for the pilot (no writes) | Complete; all 18 pilot decisions applied 2026-12-09 |
| 3 | Load path built; pilot loaded into local dev and verified | Complete 2026-12-09 |
| 4 | Pilot loaded into production and accepted | Complete 2026-12-09 |
| 5 | Remaining projects, owner by owner | Exit met 2026-12-10: 24 migrated, 4 not migrating. #140 merged 2026-12-24. Closeout open: revoke the project-create tokens |
| 6 | V0 suspended, soaked, then deleted | In progress: all three Render resources suspended 2026-12-10; nothing deleted, and no removal considered before 2027-06-10 |
