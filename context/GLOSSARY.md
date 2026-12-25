# Ubiquitous Language

> Extracted from the PH-Navigator V2 PRD set (`context/PRD.md`,
> `context/UI_UX.md`, `context/USER_STORIES.md`) on 2026-05-10.
> This is the canonical vocabulary for design discussions, code, API
> names, and docs. When a
> term here conflicts with a term elsewhere, this file wins — fix the
> other one.
>
> Naming note (2026-06-28): the rewrite formerly developed as
> `ph-navigator-v2` is now the canonical `bldgtyp/ph-navigator` repo and public
> app. Use **V0** only for the legacy repo/app (`bldgtyp/ph-navigator_v0`,
> `v0.ph-nav.com`).

## Project & versioning

| Term                  | Definition                                                                                              | Aliases to avoid                                   |
| --------------------- | ------------------------------------------------------------------------------------------------------- | -------------------------------------------------- |
| **Project**           | One building tracked through its lifecycle; identified by a `bt_number` and a UUID                      | Building, job, file (use only as metaphor)         |
| **Project document**  | The JSON body of a single **Version** — the canonical, validated representation of all project data    | Body, JSON, payload, blob                          |
| **Version**           | A named, individually-saveable snapshot of a Project document (e.g. "Working", "Round 1 Submit")        | Revision, snapshot (snapshot is a `kind`), copy   |
| **Active version**    | The Version a user opens by default for a Project                                                       | Current version, default version                   |
| **Draft**             | A server-side WIP buffer of in-flight edits to a Version; crash-recovery only, never a listed Version  | Draft version, pending version, autosave snapshot |
| **Save**              | Overwrite the active Version's body with the current Draft                                              | Commit, persist, write                             |
| **Save As**           | Create a new Version from the current Draft and switch to it                                            | Fork, branch, new revision                         |
| **Lock**              | A flag on a Version that rejects further Saves; required for cert submits and project close            | Freeze, finalize, protect                          |
| **Kind**              | A Version's lifecycle label: `working`, `submitted`, `closed`, or `snapshot`                            | State, phase, status (Status is a separate thing)  |
| **schema_version**    | The integer revision of the Project document shape; independent of API version                          | Doc version, body version                          |

## Catalog (the "bookshelf")

| Term                       | Definition                                                                                                 | Aliases to avoid                            |
| -------------------------- | ---------------------------------------------------------------------------------------------------------- | ------------------------------------------- |
| **Catalog**                | The shared, curated starting library of reusable entries (Materials, Frame Types, Glazing Types)            | Library, master list, reference data        |
| **Catalog entry**          | One identity row in a Catalog (e.g. one material), with one or more Catalog versions                       | Catalog row, catalog record, item           |
| **Catalog version**        | A specific snapshot of a Catalog entry's values (e.g. "Skyline Ridge frame, 2024 spec")                    | Catalog revision, spec, edition             |
| **Pick** *(verb)*          | Copying a Catalog version's values into a Project document; the Project then owns its copy                 | Import, link, reference, attach             |
| **Catalog origin**         | Metadata stored on a copied entry pointing back to the Catalog entry, version, schema_version, synced_at  | Source ref, provenance, lineage             |
| **Refresh from catalog**   | A per-entry UX that diffs a Project's copy against the live Catalog entry and lets the user reconcile     | Sync, pull updates, re-pick                 |
| **catalog_schema_version** | Integer pinned at Pick time recording the Catalog's row schema at that moment; drives shim chains         | Catalog spec version, catalog format        |
| **Project Material**       | A row in `tables.project_materials` — the Project's own copy of a Material, referenced by Segments by ID  | Material instance, used material            |
| **Project Glazing**        | A row in `tables.project_glazings` — the Project's own documented copy of a Glazing Type, referenced by Aperture Elements by `glazing_id` | Glazing instance, used glazing              |
| **Project Frame**          | A row in `tables.project_frames` — the Project's own documented copy of a Frame Type, referenced by Aperture Element frame-side ids | Frame instance, used frame                  |

## Envelope (assemblies & apertures)

| Term                  | Definition                                                                                                | Aliases to avoid                                   |
| --------------------- | --------------------------------------------------------------------------------------------------------- | -------------------------------------------------- |
| **Assembly**          | A named opaque envelope construction (`wall`, `floor`, `roof`, `other`) composed of ordered Layers       | Construction, build-up, wall section              |
| **Layer**             | One thickness band within an Assembly, made of one or more Segments side-by-side                          | Lamina, course, ply                                |
| **Segment**           | A horizontal slice of a Layer occupying a width (e.g. stud bay vs. stud); references a Project Material  | Strip, region, bay                                 |
| **Exterior Condition** | What an Assembly's outboard face is adjacent to (`outdoor_air`, `ventilated`, `ground`, `unconditioned_space`); the one user-selectable boundary axis | Boundary condition (that's the pair), adjacency |
| **Surface Film**      | The boundary-layer resistance at a face (Rsi interior, Rse exterior), derived from assembly type + exterior condition | Air film is fine; **not** an air *cavity*, which is a Material |
| **Material**          | A physical product with thermal properties (conductivity, density, etc.); lives in the Catalog           | Product, substance (when ambiguous, qualify it)    |
| **Datasheet**         | A per-project QA submittal PDF attached to a Project Material; **never lives in the Catalog**             | Spec sheet (only if it's literally the PDF)        |
| **Aperture Type**     | A named aperture family (doors, windows, skylights) defined by a row × column grid of Aperture Elements   | Window type, fenestration type                     |
| **Aperture Element**  | One pane/cell within an Aperture Type, carrying per-side Project Frame ids (`top/right/bottom/left`) and one Project Glazing id | Window element, sash, lite (lite = glass)   |
| **Empty panel (void element)** | An Aperture Element with wire `kind: "void"` that tiles grid cells but represents host wall, not part of the aperture; it produces no calculation/specification element row and does not enter U-w or SHGC. Reports/exports may retain only its excluded-count metadata for reconciliation. Its Glazed boundaries are window-to-wall junctions (jamb, sill, or head), not mullions. **Empty** is the UI label. A spandrel panel is not Empty; until `kind: "solid"` exists, represent it with a g=0 glazing entry. Distinct from an empty-state UI placeholder such as `ApertureEmptyState.tsx`. | Empty state, spandrel panel, blank cell |
| **Frame Type**        | A frame product (jamb, head, sill, mullion) with U-value, psi-install, etc.; catalogged                   | Profile, frame product                             |
| **Glazing Type**      | A glazing assembly (IGU spec) with U-value, SHGC, etc.; catalogged                                        | Glass, IGU (unless literally referring to the IGU) |
| **Install Type**      | A project-library window-install record (`aperture_install_types` row): a named Ψ-install value with source and optional Flixo/THERM report PDF; every project seeds an undeletable program-aware **Default** (Phius 0.052 / PHI 0.04 W/m·K) | Installation type, psi-install type |
| **Ψ-install (psi-install)** | The linear installation-junction heat-loss coefficient (W/m·K) of a window-to-wall edge; resolved per glazed-element side (assigned type → inherited Default), displayed alongside but always **excluded from** uninstalled U-w | Installation psi, psi-installation |
| **Perimeter vs interior (mulled) edge** | Per glazed-element side classification: a side whose neighboring cell is glazed is **interior (mulled)** and carries derived Ψ = 0 (never assignable); sides at the aperture boundary or against Empty panels are **perimeter** window-to-wall junctions and resolve to an Install Type | Mullion edge (the frame product is separate) |
| **Thermal Bridge**    | A linear envelope discontinuity carrying a psi-value, optional simulation file, and length                | TB, junction (junction is the geometric thing)     |

## Thermal performance

PHN follows honeybee-energy (LBT) terminology **verbatim** for U/R
quantities (D-12, accepted 2026-06-12): **"-Factor" = air films
included; "-Value" = air films excluded.**

| Term         | Definition                                                                                                          | Aliases to avoid                       |
| ------------ | --------------------------------------------------------------------------------------------------------------------- | --------------------------------------- |
| **U-Factor** | Heat-transfer coefficient **including** standard interior + exterior air-film resistances (EN673 / ISO10292); honeybee `u_factor`. Manufacturer whole-assembly and PHPP-style values are almost always Factors | U-Value (when films are included)      |
| **U-Value**  | Heat-transfer coefficient of the material layers only, films **excluded**; honeybee `u_value`. Matches the envelope builder's layer-sum convention | U-Factor (when films are excluded)     |
| **R-Factor** | Thermal resistance including air films; honeybee `r_factor`                                                            | —                                       |
| **R-Value**  | Thermal resistance of layers only, films excluded; honeybee `r_value`                                                  | —                                       |
| **Uninstalled U-w** | ISO 10077-1 whole-window thermal transmittance from glazing, frame, and glazing-edge terms before installation-junction losses; PHN displays Ψ-install separately and excludes it from this rollup | Installed U-value, U-window (when installation is included) |
| **45° corner split** | PHN's aperture frame-area convention: each rectangular frame corner is bisected diagonally, so each adjoining edge receives half of the shared corner area | Full-corner allocation |
| **Glazing-area-weighted SHGC** | Aperture SHGC calculated among elements with a numeric SHGC, weighted by glazing area only. Frame area and Empty panels do not enter the denominator; a missing glazing g-value warns and excludes that element from both numerator and denominator. | Whole-unit SHGC (unless the weighting basis is stated) |

Surfaces that show both quantities (e.g. the Model tab inspector)
label each row explicitly and state the film convention in tooltips.

## Rooms & equipment

| Term            | Definition                                                                                       | Aliases to avoid                              |
| --------------- | ------------------------------------------------------------------------------------------------ | --------------------------------------------- |
| **Room**        | One interior space with floor level, occupancy, iCFA factor, and ERV associations                | Space, zone (Building Zone is separate), unit |
| **Building Zone** | A user-defined single-select grouping a Room belongs to                                        | Sector, area, region                          |
| **Equipment**   | Mechanical devices the Project owns; in v1: Fans, Pumps, ERVs, Heat Pumps                        | Devices, gear, MEP                            |
| **ERV**         | An ERV/HRV ventilation unit row; `unit_type` is a user-defined option                            | Ventilator, recovery unit                     |
| **HP Outdoor Equipment** | Project-scoped "type" table row. One row per unique AHRI-rated outdoor + paired-indoor model combo used on the project. Carries the performance data the Phius HP Estimator consumes. | HP type, outdoor model, HP equip |
| **HP Indoor Equipment** | Project-scoped type table row. One row per unique indoor head / cassette / concealed-duct model used on the project.        | Indoor type, AHU model                        |
| **HP Outdoor Unit** | An installed condenser instance with a drawing-schedule tag (e.g. `HP-17`). References one HP Outdoor Equipment row. | Outdoor unit, condenser, HP instance          |
| **HP Indoor Unit** | An installed indoor head / cassette / concealed-duct instance with a drawing-schedule tag (e.g. `AHU-17L`). References one HP Indoor Equipment row, the HP Outdoor Unit it's wired to, and 0..N served Rooms. | Indoor unit, AHU instance, head           |
| **Integrated unit** | A physical box that implements both an HP indoor coil and an ERV core (e.g. Mitsubishi LEV Kit + Lossnay LGH). Modeled as one HP Indoor Unit row + one ERV row, linked by `linked_erv_unit_id`. | Combo unit, dual unit, hybrid ERV    |
| **Phius HP Performance Estimator** | The current-version Phius spreadsheet (`Phius_Heat Pump Performance Estimator_v25.1.1`) whose "Air Source Heat Pump Performance Data" section is the export target for HP Outdoor Equipment. | Phius HP calc, HP estimator        |
| **HBJSON**      | A Honeybee-PH JSON model file uploaded for the Model tab's 3D viewer; **read-only**, never imports into Builder tables | HB model, 3D file, geometry file |
| **Model Viewer MEP Element** | A selectable duct or hot-water pipe run in an uploaded HBJSON: one duct element, or one pipe element at trunk/branch/fixture/recirc depth. The Model tab selects/highlights the whole element and reports Total Length. Distinct from Envelope **Segment** and **Aperture Element**. | MEP run, duct run, pipe run |
| **Model Viewer MEP Segment** | One rendered line segment inside a Model Viewer MEP Element. Segment table numbers are stable display indexes only, not physical start-to-end path order. | Duct segment, pipe segment |

## People & access

Access-capability model shipped 2026-06-27 (beta, Phases 1–4b; see
`planning/archive/dated/2026-06-27/access-capability-model/`). Every request
resolves to a **Principal**, which maps to a **Capability** set —
`features/access/capabilities.py` / `principals.py`.

| Term         | Definition                                                                                                          | Aliases to avoid                          |
| ------------ | ------------------------------------------------------------------------------------------------------------------- | ----------------------------------------- |
| **User**     | An authentication identity (a row in `users`); Admins invite additional Users via the admin user-management surface — no longer just Ed/John | Login, account                            |
| **Principal** | What a request resolves to before capability lookup: `ViewerPrincipal` (anonymous, `audience="client"`) or `UserPrincipal` (signed-in, carrying `is_staff` + granted capabilities). `certifier` audience and MCP `TokenPrincipal` are reserved, not yet issued (Phase 5) | Role, actor |
| **Capability** | A stable string key a route gates on (`project.view`, `project.edit`, `catalog.edit`, `admin.users.manage`, per-surface export keys), resolved per-Principal by `capabilities_for` | Permission, scope (scope is the MCP-token term) |
| **Editor**   | Informal shorthand for a signed-in User holding `project.edit`; the capability describes what they may do after project reach is established, not which projects they may reach | Author, admin, member                     |
| **Viewer**   | Informal shorthand for an anonymous request holding only `CLIENT_CAPS` (read-only, redacted metadata, no bulk exports) via a Project URL | Guest, public user, anonymous client      |
| **Admin**    | A User holding the grantable `admin.users.manage` capability (`user_grants`), backing invite/reset-link/deactivate/grant flows — never a hard-coded superuser | Superuser, root |
| **Owner**    | The User listed in `projects.owner_id`; the primary signed-in relationship that grants project reach and drives the personal dashboard filter | Author, admin, project lead               |
| **All-project access** | The derived `projects.access.all` capability; permits signed-in read/write reach regardless of ownership. Currently derived from `users.is_staff` or, as an interim bridge, the Admin preset. Does not grant delete/restore/hard-delete of another User's Project | Superuser, owner bypass |
| **Session**  | A server-side authenticated session row; single-active-per-user with 480-minute (8h) sliding idle expiry            | Token (Session ID is a token, but bare "token" is ambiguous) |

## UI surfaces

| Term                | Definition                                                                                                     | Aliases to avoid                                  |
| ------------------- | -------------------------------------------------------------------------------------------------------------- | ------------------------------------------------- |
| **Dashboard**       | The signed-in landing page (`/dashboard`) listing the User's owned Projects                                    | Home, projects page                               |
| **Project workspace** | The per-Project page (`/projects/{id}`) hosting the tab strip and Version panel                              | Project page, editor                              |
| **Tab**             | One section of the Project workspace: Status, Climate, Apertures, Envelope, Spaces, Equipment, Thermal Bridges, Model, Documentation | Page, panel, view (use only contextually)         |
| **Documentation tab** | The project-wide evidence tab at `/projects/{id}/documentation`; summarizes specification status, datasheets, and site-photo coverage from the owning document tables for editors and read-only public viewers | Site Photos tab, evidence page                    |
| **Builder**         | The collective editing surfaces inside the Project workspace (everything that writes to the document)          | Editor, authoring mode                            |
| **Catalog manager** | The top-nav surface for editing Catalog entries (`/catalog/{slug}`)                                            | Library admin, catalog editor                     |
| **DataTable**       | The shared React grid component used by every tabular surface (Catalog pages, Builder sub-tabs, picker, etc.) | Grid, table (lowercase "table" = data table)    |
| **Display Name**    | The user-facing label rendered in a DataTable's pinned leading identifier column — the row's descriptive `name` (a `{Number} — {Name}` formula on Rooms). Declared per-table via the `isIdentifier` column flag. Always non-unique — duplicate values surface a non-blocking warning chip. Maps to Honeybee `display_name`. Supersedes the retired **"Record-ID"** and **"Name"** labels. | Identifier column, primary field, pinned label |
| **Specification Status** | The shared per-record evidence status used by documentation-bearing tables (`Needed`, `Question`, `Complete`, `N/A`); stored on table rows but projected into the Documentation tab's spec axis | Spec status, product status                       |
| **Documentation axes** | The three independent completeness dimensions in the Documentation tab: specification status, datasheets, and site photos | Evidence axes, rollup axes                        |
| **Waiver ("not required")** | An explicit per-axis declaration that a datasheet or photo is not required for a row; counts that axis as complete without adding an attachment | N/A checkbox, exemption                           |
| **Tag**             | The ordinary, non-unique short-code field (`record_id` field key) — formerly the pinned identifier, now an unpinned, editable, non-constrained column. Absent on Rooms (whose Display Name is the `{Number} — {Name}` formula). | Short code, `record_id` |
| **Database-ID**     | The per-row PK (`pmp_…`, `rm_…`, `rec_…`) that drives FK joins, React keys, undo, and clipboard mapping. Never rendered in DataTable UI; it is the only enforced-unique row identity. Distinct from the **Display Name**, which is a non-unique label. Maps to Honeybee `identifier`. Project-document PKs (`pmp_…`, `rm_…`) are local to their database; catalog `rec_…` ids are additionally a *portable* identifier — they appear verbatim in exported Catalog JSON files and serve as the dedup key when re-importing (see `planning/archive/dated/2026-06-03/materials-catalog-import-export/`). | Row id, PK, internal id |
| **Bookshelf picker**| The modal/inline UI for picking from a Catalog into a Project                                                  | Library picker, catalog browser                   |
| **Version panel**   | The Version list + Save / Save As / Lock controls on the Project workspace                                     | History panel, revisions sidebar                  |

## Relationships

- A **Project** has one or more **Versions**; one is the **Active version**.
- A **Version** holds one **Project document** (its `body`). Editing flows through a **Draft**, never the Version body directly.
- **Save** overwrites the Active version; **Save As** creates a new Version. Locked Versions reject Save.
- A **Project document** contains **Tables**: `assemblies`, `project_materials`, `project_glazings`, `project_frames`, `apertures`, `rooms`, `thermal_bridges`, `equipment`, `manufacturer_filters`.
- An **Assembly** has ordered **Layers**; each Layer has **Segments**; each Segment references a **Project Material** by id.
- A **Project Material** is the Project's copy of a Catalog **Material**, linked back via **catalog_origin**.
- An **Aperture Type** is a grid of **Aperture Elements**, each referencing four side-specific **Project Frame** rows and one **Project Glazing** row by id. Apertures cover all envelope openings — doors, windows, skylights.
- **Catalog entries** have **Catalog versions**; Picking copies values in. A Project never references a Catalog version live.
- **Heat Pumps** are modeled as four project-scoped tables under `tables.equipment`: `heat_pump_outdoor_equip` (types) ← `heat_pump_outdoor_units` (instances, 1:N) → `heat_pump_indoor_units` (instances, 1:N) → `heat_pump_indoor_equip` (types, N:1). Indoor units may additionally link to an **ERV** row via `linked_erv_unit_id` for **Integrated unit** cases.
- **HBJSON** files are independent of Versions and never feed Builder tables.

## Example dialogue

> **Dev:** "When the user clicks Save on a locked Version, what happens to the **Draft**?"

> **Domain expert:** "Save returns 409 — locked Versions reject Save. The Draft stays untouched. The UI prompts the user to **Save As** instead, which creates a new Version from the Draft and clears it."

> **Dev:** "And if the user picks a new **Material** from the **Catalog** into an **Assembly Segment** while drafting — is that change in the Version yet?"

> **Domain expert:** "No. The Pick adds a row to `tables.project_materials` and sets the Segment's `project_material_id` *in the Draft body*. The Version's saved body doesn't change until Save runs. The new **Project Material** carries a **catalog_origin** so **Refresh from catalog** can later diff it against the live Catalog entry."

> **Dev:** "What if the Catalog **schema_version** has bumped since the Pick?"

> **Domain expert:** "The Project Material still has the old `catalog_schema_version` pinned on its `catalog_origin`. When the user opens Refresh, the shim chain runs the project's pinned snapshot forward to the current Catalog schema before computing the diff — the Project document itself isn't migrated until the user accepts."

## Flagged ambiguities

- **"Project"** was used in two senses across the PRD: (a) the **Project** entity (metadata, owner, bt_number) and (b) the **Project document** (the JSONB body of a Version). These are distinct — Project metadata lives in the `projects` row; Project document lives in `project_versions.body`. Always qualify "Project document" when you mean the JSON body.
- **"Material"** is overloaded: it can mean a **Catalog entry** (`catalog_materials`), a **Catalog version** (`catalog_material_versions`), or a **Project Material** (the inlined copy in `tables.project_materials`). Use the qualified term — the distinction matters for Refresh-from-catalog semantics.
- **"Draft"** is *not* a kind of Version — it's a server-side WIP buffer for crash-recovery. Never list it as a Version, never include it in diff `from`/`to` selectors except for "live vs last save" explicitly.
- **"Owner"** is both the dashboard filter and the primary signed-in project
  reach relationship. A non-owner needs `projects.access.all`; team membership
  and share ACLs remain deferred.
- **"Tab"** in this product means a workspace section (Overview/Climate/Apertures/Envelope/Spaces/Equipment/Thermal Bridges/Model/Documentation), but the same word is used for browser tabs in concurrency discussions ("a second browser tab opening the same Version"). Qualify with "workspace tab" vs "browser tab" when both are in play.
- **"Editor"/"Viewer"** are informal shorthand, not distinct account types —
  see **Principal**/**Capability** in People & access. Every signed-in User holds
  Editor-equivalent `MEMBER_CAPS`, but those global capabilities do not bypass
  owner-or-`projects.access.all` project reach. Team/share membership remains
  deferred to Phase 5.
- **"Snapshot"** appears as both (a) a Version `kind` (`'snapshot'`) and (b) loose talk for any saved Version. Prefer **Version** for the general concept; reserve **snapshot** for the specific `kind`.
- **"Overview"** is the default workspace tab. It combines the project
  lifecycle Roadmap (`project_status_items`) with counts-only Documentation
  progress. **"Status"** names individual field values or the Roadmap API; it
  is not a workspace-tab label.
