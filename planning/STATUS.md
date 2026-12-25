# Planning Status

DATE: 2026-11-23
TIME: 20:53 EST
STATUS: Active routing index for tracked planning material.
AUTHOR: Claude (with Ed May)
SCOPE: Active-only index after the migration to GitHub Issues. Completed and
superseded packets live in `archive/README.md`; every unit of work carries a
GitHub issue (`bldgtyp/ph-navigator`).

## Active / current work

| Item | Kind | State | Issue | Pointer |
| --- | --- | --- | --- | --- |
| Window Thermal Comfort Check | Feature | **Merged to main** — [PR #126](https://github.com/bldgtyp/ph-navigator/pull/126); packet still to be archived | [#72](https://github.com/bldgtyp/ph-navigator/issues/72) | [`features/window-thermal-comfort-check/`](features/window-thermal-comfort-check/STATUS.md) |
| Agent text to checks | Refactor | **Merged to main** — [PR #156](https://github.com/bldgtyp/ph-navigator/pull/156), [PR #157](https://github.com/bldgtyp/ph-navigator/pull/157); asset audit log still to be decided | [#155](https://github.com/bldgtyp/ph-navigator/issues/155) | [`refactor/agent-text-to-checks/`](refactor/agent-text-to-checks/STATUS.md) |
| Legacy V0 Migration and Retirement | Feature | **In progress** — Phases 1–3 done (tools on main and deployed; transform and loader on the feature branch); Phase 4 pilot accepted in production 2026-12-09; Phase 5: pre-load work merged (#133–#135), Waves A (9 projects) and B (4 projects) loaded and saved 2026-12-10; Wave C (8 projects) saved 2026-12-10, 2601 excluded (dead project); Wave D (3 projects already in production) done 2026-12-10; Wave E (2211, the last project) saved 2026-12-10, so every project is migrated or not migrating; #140 merged 2026-12-24; Phase 5 closeout open (token revocation); Phase 6 started: V0 suspended 2026-12-10, nothing deleted, no removal considered before 2027-06-10 | [#128](https://github.com/bldgtyp/ph-navigator/issues/128) | [`features/legacy-v0-migration/`](features/legacy-v0-migration/STATUS.md) |
| Apertures Catalog-Drift UX Parity | Refactor | **Merged to main** — [PR #125](https://github.com/bldgtyp/ph-navigator/pull/125); packet still to be archived | [#74](https://github.com/bldgtyp/ph-navigator/issues/74) | [`refactor/aperture-catalog-drift-ux-parity/`](refactor/aperture-catalog-drift-ux-parity/STATUS.md) |

## Deferred — v1.1 candidates ([milestone v1.1](https://github.com/bldgtyp/ph-navigator/milestone/1))

| Item | Issue | Pointer |
| --- | --- | --- |
| Catalog Manage Options modal | [#77](https://github.com/bldgtyp/ph-navigator/issues/77) | [`features_v1.1/catalog-manage-options-modal/`](features_v1.1/catalog-manage-options-modal/STATUS.md) |
| Design-conditions contract endpoint | [#78](https://github.com/bldgtyp/ph-navigator/issues/78) | [`features_v1.1/climate-design-conditions/`](features_v1.1/climate-design-conditions/STATUS.md) |
| Rain-exposure-class Climate metric | [#79](https://github.com/bldgtyp/ph-navigator/issues/79) | [`features_v1.1/climate-rain-exposure/`](features_v1.1/climate-rain-exposure/STATUS.md) |
| Contributor auth | [#80](https://github.com/bldgtyp/ph-navigator/issues/80) | [`features_v1.1/contributor-auth/`](features_v1.1/contributor-auth/STATUS.md) |
| Model Viewer post-MVP roster | [#81](https://github.com/bldgtyp/ph-navigator/issues/81) | [`features_v1.1/model-viewer-post-mvp/`](features_v1.1/model-viewer-post-mvp/STATUS.md) |
| Table CSV download follow-ups | [#82](https://github.com/bldgtyp/ph-navigator/issues/82) | [`features_v1.1/table-csv-download-followups/`](features_v1.1/table-csv-download-followups/STATUS.md) |
| User-defined attachment fields | [#83](https://github.com/bldgtyp/ph-navigator/issues/83) | [`features_v1.1/user-defined-attachment-fields/`](features_v1.1/user-defined-attachment-fields/STATUS.md) |

## Deferred — v2.0 / speculative ([milestone v2.0](https://github.com/bldgtyp/ph-navigator/milestone/2))

| Item | Issue | Pointer |
| --- | --- | --- |
| Access-capability enforcement (Phase 5) | [#84](https://github.com/bldgtyp/ph-navigator/issues/84) | [`features_v2.0/access-capability-enforcement/`](features_v2.0/access-capability-enforcement/STATUS.md) |
| Account-security hardening | [#86](https://github.com/bldgtyp/ph-navigator/issues/86) | [`features_v2.0/account-security-hardening/`](features_v2.0/account-security-hardening/STATUS.md) |
| Multi-tenant teams | [#87](https://github.com/bldgtyp/ph-navigator/issues/87) | [`features_v2.0/multi-tenant-teams/`](features_v2.0/multi-tenant-teams/STATUS.md) |
| Public account recovery + email | [#88](https://github.com/bldgtyp/ph-navigator/issues/88) | [`features_v2.0/public-account-recovery/`](features_v2.0/public-account-recovery/STATUS.md) |

## Completed / archived work

Every completed or superseded packet is indexed newest-first in
[`archive/README.md`](archive/README.md); grep it by slug. Do not treat
archived material as current unless an active packet points to it.

## Update rule

When an item reaches `Complete`, fold its outcome into the relevant `context/`
doc, move the packet flat-by-slug to `archive/<slug>/`, add a row (with the
closed-issue link) to `archive/README.md`, and let the PR close the issue.
