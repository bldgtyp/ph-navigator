# Frontend

Vite, React and TypeScript.

```bash
cd frontend
pnpm install          # first time, or when pnpm-lock.yaml changes
pnpm run dev          # http://localhost:5173, proxies /api to the backend
pnpm test             # Vitest
pnpm run lint
pnpm run check:all    # repository guards in scripts/
pnpm run format
pnpm run test:e2e     # Playwright; the dev servers must be running
```

From the repo root: `make frontend`, `make test-frontend`, `make e2e`.

- `src/main.tsx` starts the app; `src/app/` holds providers and the router.
- `src/features/` holds one folder per feature; `src/shared/` holds the API client, hooks and UI.
- `src/lib/units/` holds unit conversion; `src/styles/` holds the design tokens.
- `tests/e2e/` holds the Playwright specs.

Coding rules: `frontend/.instructions.md`. Browser work: `context/USING_A_WEB_BROWSER.md`.
