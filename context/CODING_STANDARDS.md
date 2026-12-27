# PH-Navigator Coding Standards

The rules live in checks; run `make check-static`. This file gives the reasons behind them and the
judgement calls a tool cannot make. If the two disagree, the check is right and this file has a bug.

| Rules | Enforced by |
| --- | --- |
| Backend feature layers, layer imports, SQL placement, 1000-line limit, log event names and fields, route paths | `backend/scripts/check_backend_boundaries.py` |
| Env access, SQLAlchemy, stdlib logging, Pydantic v1, `print` | Ruff `banned-api` and `T20` in `backend/pyproject.toml` |
| Frontend import boundaries, direct fetching in effects and components, modals, native dialogs, second UI or state libraries, identifier labels | `frontend/eslint.config.js` |
| Feature folder shape, 500-line limit, colour, z-index, typography, state colours, DataTable affordances, Node version | `frontend/scripts/`, run by `pnpm run check:all` |
| Dead references, always-loaded text size, licensed file types | `backend/scripts/check_agent_docs.py` |

To add a rule, add a check with a message that says how to fix the finding, plus a test that plants a
violation. Write prose only when no check can hold the rule. An exemption needs a reason next to it.

## Backend

- **Every feature has the same four layers, even when one is thin.** Predictable boundaries are worth
  a few near-empty files. Add `access.py`, `validators.py` or `mapping.py` when it makes a boundary
  clearer. Never add `utils.py`.
- **Routes** unpack dependencies and make one service call. **Services** own authorization,
  transactions, conflicts, audit and orchestration, and raise the API errors. **Repositories** run one
  statement per function and return rows; they know nothing about HTTP. **Services** turn rows into
  Pydantic models, so untyped data stops there. Do not hide SQL behind a repository class.
- Shared lower-level helpers (`mcp`, `climate`, catalog import/export) stay HTTP-agnostic, and the
  service translates their exceptions.
- When a module grows, split by workflow first (`sessions`, `documents`), then by policy (`access`,
  `audit`). Review its shape well before the limit.
- Avoid `Any`. At a boundary that needs it, validate into a model straight away.
- **Docstrings explain why:** security policy, session behaviour, transaction and retry rules,
  document-version invariants, Passive House constraints, odd-looking fallbacks. A docstring that
  repeats the signature is noise. Comments follow the same rule.
- Prefer the simplest thing that works. Do not build for a need nobody has yet.

Logging design and privacy rules: `context/LOGGING.md`.

## Frontend

- **Organize by feature.** Move code to `shared/` only when two features use it, and keep it
  domain-neutral: it takes slots or props, not feature registries.
- **`App.tsx` and `router.tsx` compose.** They hold no data loading, forms or column definitions.
- **TanStack Query owns server state.** `useEffect` is for subscriptions, timers, focus, measurement
  and imperative viewers. Wrap debounced server validation in a query or mutation too, so
  cancellation and stale responses are handled in one place.
- **Zustand is for client state that crosses components.** Keep everything else in `useState`.
- Endpoint types live in the feature's `types.ts` and are matched to the backend models by hand, so
  change both sides together. Query keys live in `query-keys.ts`.
- The backend sends SI units. Convert only for display and input, in the unit modules.
- A component past about 200 lines probably has two jobs. Separate route from presentation, form from
  payload builder, and column definitions from both.

### DataTable

- `row.id` is the only unique identity. **Never add a uniqueness constraint to a label people type**,
  in either half of the app: real projects have duplicate names. A duplicate Display Name shows a
  warning chip and never blocks a write.
- Each table has one pinned identifier, its descriptive name, labelled "Display Name". A short code is
  an ordinary "Tag" column. Rooms is the exception: Number and Name are real inputs that build its
  Display Name.
- Render every field type through the shared cells and column builders in
  `frontend/src/shared/ui/data-table`. Store option ids, not labels. A synthetic read-only column
  still needs matching `FieldDef` metadata, added only where the key is missing.

## Before you finish

`make check-static` while iterating, plus the focused tests. `make format` and `make ci` before you
report done; hosted CI runs the same steps, and a test keeps the two lists equal.
