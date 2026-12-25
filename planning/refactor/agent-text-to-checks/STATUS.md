---
DATE: 2026-12-24
TIME: 22:35 EST
STATUS: Merged to main
AUTHOR: Claude with Ed May
SCOPE: Replace agent-facing prose with checks; measure what text is still needed.
RELATED: context/CODING_STANDARDS.md, AGENTS.md
ISSUE: https://github.com/bldgtyp/ph-navigator/issues/155
---

# STATUS: Agent text to checks

Merged in [PR #156](https://github.com/bldgtyp/ph-navigator/pull/156). Archive this packet once the
decision below is made.
The experiment is finished; results and limits are in [`RESULTS.md`](RESULTS.md).

## Left for a decision

- **Asset audit log.** `context/technical-requirements/attachments.md` requires one; nothing in
  `backend/features/assets` writes it.

## Decided by Ed, 2026-12-25

Both merged in [PR #157](https://github.com/bldgtyp/ph-navigator/pull/157).

- `bulk_attach` and `bulk_detach` now require `project:write` as well as `asset:write`.
- The vendored `render-*` skills and `skills-lock.json` are removed.

## Follow-ups

- Debt recorded beside each exemption in `check_backend_boundaries.py` and `eslint.config.js`.
- `frontend/tests/e2e/_helpers.ts` still defaults to the `ed@example.com` login.
- The auth rate limit trusts the first `X-Forwarded-For` value; check how Render sets it.
- `project_access_for_token` (`backend/features/mcp/service.py`) reports a deleted project before it
  checks access, so a user-scoped token that knows the project ID can see its deletion dates.
- An expired session redirects to sign-in, so edits that have not synced may be lost.
