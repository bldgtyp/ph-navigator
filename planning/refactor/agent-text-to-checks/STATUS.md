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
decisions below are made.
The experiment is finished; results and limits are in [`RESULTS.md`](RESULTS.md).

## Left for a decision

- **MCP scopes.** `bulk_attach` and `bulk_detach` check only `asset:write`
  (`backend/features/mcp/tools_assets.py`); `context/mcp.md` also requires `project:write`.
- **Asset audit log.** `context/technical-requirements/attachments.md` requires one; nothing in
  `backend/features/assets` writes it.
- **Vendored `render-*` skills.** Their descriptions are the largest single block of startup text.

## Follow-ups

- Debt recorded beside each exemption in `check_backend_boundaries.py` and `eslint.config.js`.
- `frontend/tests/e2e/_helpers.ts` still defaults to the `ed@example.com` login.
- The auth rate limit trusts the first `X-Forwarded-For` value; check how Render sets it.
- An expired session redirects to sign-in, so edits that have not synced may be lost.
