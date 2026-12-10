# `backend/scripts/` — one-shot utilities

CLI tools that don't belong in the request/response surface. Examples
(added as needed):

- seed loaders that populate dev data
- one-time data migrations distinct from Alembic schema migrations
- adapters for importing from external sources

Run any script with `cd backend && uv run python scripts/<name>.py`.

Licensed dataset operator commands are exposed from the repo root:

```bash
make datasets-status
make datasets-apply ARGS=--all-pending
make datasets-publish-local
```

They print only slugs, versions, checksums, and row counts. Production apply
requires both `PHN_DATASETS_ALLOW_PRODUCTION=1` and an explicit non-default
`PHN_DATASETS_APPLIED_BY` identity; use the Ed-dispatched **Apply Production
Datasets** workflow, not a Render shell. Full runbook:
`context/DATASET_PIPELINE.md`.

To authorize an agent machine without copying a token, run:

```bash
cd backend && uv run python -m scripts.phn_login
```

The command opens the signed-in PH-Navigator approval page, polls the 10-minute
device grant, and atomically writes `~/.config/phn/credentials.json` with mode
`0600`. It never prints the token.

`scripts.seed_surface_films` is retired and exits with that runbook pointer.
Licensed publishing belongs exclusively to private `ph-navigator-data`.

To refresh the bundled Census locality index used by Project Location town
search, run:

```bash
cd backend && uv run python -m scripts.import_census_localities
```

The command downloads the pinned official 2025 Places, County Subdivisions,
and ZCTA Gazetteer archives, validates them, and writes deterministic artifacts
under `features/project_location/data/`. It also accepts local source paths;
run it with `--help` for the review/offline options.

For repeatable local browser/UI inspection, use the self-healing Make wrapper:

```bash
make agent-browser-ready
```

It starts or reuses the strict local backend/frontend services, validates their
application-specific health markers and Vite's same-origin `/api` proxy, then
creates or reuses a task-isolated login and `AGENT-BROWSER-*` project with a
dirty draft. `CODEX_THREAD_ID` provides automatic isolation;
`PHN_AGENT_BROWSER_ID` is the explicit override for other runtimes. The command
prints the credentials, a clean-profile sign-in route, and the direct
`localhost:5173` project route. Use `make agent-browser-check` for a read-only
readiness check. If a browser tab has already shown a network error, discard it
and open the printed sign-in route in a fresh tab.

For frontend performance sweeps, seed the non-destructive stress fixture:

```bash
make seed-perf-stress
```

It creates or repairs the `codex@example.com` login plus the `PERF-STRESS`
project, then prints the `PERF_PROJECT_ID` needed by `make e2e-perf`.

For the production frontend performance fixture, run the guarded script from
the production API environment only:

```bash
cd backend
uv run python -m scripts.seed_perf_stress_fixture \
  --confirm-production \
  --email codex@testing.com \
  --table-rows 250 \
  --equipment-rows 250
```

The production path refuses non-production app environments, prompts for the
testing-account password if `--password` is omitted, resets the same
`PERF-STRESS` project in place, seeds Climate/Envelope/Apertures data, and does
not print the password.

For project-document schema bump checks:

```bash
cd backend && uv run python scripts/check_project_document_upgrade.py --fixtures --strict
cd backend && uv run python scripts/check_project_document_upgrade.py --fixtures --fielddef-drift --strict
cd backend && uv run python scripts/check_project_document_upgrade.py --db --strict
cd backend && uv run python scripts/check_project_document_upgrade.py --db --fielddef-drift --strict
```

## Legacy V0 migration (one-off)

Three tools move projects out of the legacy V0 app: two offline, one loader. Plan and
status: `planning/features/legacy-v0-migration/`. Project identity, the V0
address, snapshots, maps and bundles live only under gitignored
`working/legacy-v0-migration/`; no tool holds any of it.

```bash
cd backend
uv run python -m scripts.v0_snapshot extract --project <number> --stage records|full
uv run python -m scripts.v0_snapshot report
uv run python -m scripts.v0_transform build --project <number>
uv run python -m scripts.v0_load --bundle <bundle dir> --credentials <file> [--bt-number <n>] [--save-as <name>] [--resume <project id>]
```

- `scripts.v0_snapshot` captures a read-only raw snapshot per project: V0 rows
  parsed from a `pg_dump` file, V0's computed values through an allowlist of
  read-only routes, bucket files, and Airtable records with their attachment
  bytes. It writes nothing to V0, Airtable or PH-Navigator. `report` is
  offline.
- `scripts.v0_transform` is pure and offline. It turns one snapshot into a
  bundle: a project document that passes `ProjectDocumentV1` validation,
  project metadata, an asset manifest, an id map and a mapping report. Column
  mappings come from private map files, not from the engine. Two builds of the
  same inputs are byte-identical.
- `scripts.v0_load` loads one bundle into a new project through MCP agent
  tools only (file bytes go to the signed upload URLs). It runs a no-write
  preflight first (number free, every catalog name resolves in the target's
  catalog, every file matches its hash), refuses a number already in use,
  and ends at a draft unless asked: `--save` commits it into the active
  version and `--save-as` into a new named version, each only after the
  verify passes, and the saved version is diffed again. It reads the draft back and writes the diff
  against the bundle, the id maps and the computed-value checks beside the
  bundle. `--credentials` is an explicit credential file holding a
  user-scoped token with `project:create`; it never defaults to the
  everyday `~/.config/phn/credentials.json`.
  The id maps are written as each step produces them. A call that breaks at
  the transport is sent again once on a fresh MCP session when it was never
  sent or only reads, and status items are listed before they are sent
  again; any other write broken in flight stops the load. `--resume <project
  id>` finishes a stopped load: it never creates a project, reuses or
  rebuilds the id maps, creates status items only when the project has none,
  and verifies the draft.
