# PH-Navigator agent guidance

PH-Navigator is the live web app for managing Passive House project data during design:
FastAPI in `backend/`, React in `frontend/`. Older documents say "V2" for this app and "V0" for
the legacy one.

Most rules here are checks, not prose. `make check-static` runs every lint, type, architecture and
docs check in seconds with no database, and each failure says how to fix it. Run it while you work.
This file holds only what a tool cannot check.

## Read when the task touches it

| Task | Read |
| --- | --- |
| Current work, status, authorization | [`planning/STATUS.md`](planning/STATUS.md), then the packet it names |
| Creating, moving or archiving a packet | [`planning/.instructions.md`](planning/.instructions.md) |
| Backend or frontend code | [`backend/.instructions.md`](backend/.instructions.md), [`frontend/.instructions.md`](frontend/.instructions.md) |
| Anything a user can see | [`context/DESIGN_SYSTEM.md`](context/DESIGN_SYSTEM.md) and the one matching file in `context/ui/pages/` |
| Driving the app in a browser | [`context/USING_A_WEB_BROWSER.md`](context/USING_A_WEB_BROWSER.md) |
| Local services, database, login | [`context/ENVIRONMENT.md`](context/ENVIRONMENT.md) |
| Production, deploys, Render, DNS, R2 | [`context/DEVELOPMENT_WORKFLOW.md`](context/DEVELOPMENT_WORKFLOW.md), [`context/PRODUCTION_DEPLOYMENT.md`](context/PRODUCTION_DEPLOYMENT.md) |
| Where data lives, licensed datasets | [`context/DATA_STORAGE.md`](context/DATA_STORAGE.md), [`context/DATASET_PIPELINE.md`](context/DATASET_PIPELINE.md) |
| MCP tools | [`context/mcp.md`](context/mcp.md) |
| Anything else | [`context/README.md`](context/README.md), the full index |

Archived plans and `research/` are history, not authorization. Nothing in `research/` is importable.

## Design rules no check covers

- Calculations and data manipulation belong in the backend, including totals and other derived
  values. The frontend displays results.
- Project data is a versioned JSON document. Edits go to a draft. Save overwrites an unlocked version;
  a locked version's content changes only through Save As.
- Proposed, implemented, merged, deployed and verified are different states. Say which one is true.
- Leave the legacy V0 repository alone unless asked for V0 work.

## Public repository

Never commit PHI, Phius, PHPP, WUFI, client or other licensed data, even inside a test fixture or
copied into text. Public fixtures are synthetic. Real files stay in gitignored folders, and tests
that need them skip when they are absent. Outside contributions need the agreement in
[`LICENSING.md`](LICENSING.md); the CLA is a draft, not approved.

## Production

Treat the production database, object storage, accounts and drafts as real.

- Merging does not deploy. Agents may run the "Deploy Production" workflow, and set Render dashboard
  values on or rebuild `ph-navigator-api` and `ph-navigator-web`, without asking. Follow "Agent
  Deploys" in [`context/DEVELOPMENT_WORKFLOW.md`](context/DEVELOPMENT_WORKFLOW.md), then verify and
  report. Stop and ask when something is ambiguous or broken.
- That covers nothing else. Never push a release tag, apply production datasets, restore the
  production database, or take any other production operator action unless Ed asks for exactly that.
- Use the `phn-local` MCP server for development and tests. Production `phn` is for real project
  work and is never test data. Document writes land in the user's real draft: read first, use current
  etags, and never call `save_draft` or `save_draft_as` unless the user wants the change kept.
  Status-item, upload, weather-source and `update_project` tools (which can lock or switch versions)
  save directly, with no draft to discard. Use those, and creating, deleting or restoring a project,
  only when the user asks for exactly that. Never
  hard-delete a project on your own. Discarding a draft drops all of it, so check for the user's own
  edits before cleaning up after yourself. Details: [`docs/MCP_AGENT_SETUP.md`](docs/MCP_AGENT_SETUP.md).

## Shared checkout

Other agents and Ed work in this checkout at the same time, on the same index and branch. Check the
branch, then commit only your own paths; staging alone does not keep out files someone else staged:

```bash
git commit -m "<message>" -- <your paths>
```

Do not reset, amend or rewrite history to separate someone else's work. UI changes Ed is watching on
`:5173` must be made in the primary checkout. Never sign in as Ed or take over his running services,
and stop every process you start.

## Finishing

Run focused tests while editing. For a substantive change, run the `simplify` review and `docs-pass`,
then `make format` and `make ci`. Do not report done, commit or open a PR while a gate is red.
Browser, production and dataset changes have further gates in their own documents. Scratch files go
in gitignored `working/`.
