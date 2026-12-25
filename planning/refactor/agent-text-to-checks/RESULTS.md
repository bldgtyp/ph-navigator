---
DATE: 2026-12-24
TIME: 22:50 EST
STATUS: Recorded
AUTHOR: Claude with Ed May
SCOPE: What agent-facing text changes, measured by running the same tasks with and without it.
RELATED: ./STATUS.md
ISSUE: https://github.com/bldgtyp/ph-navigator/issues/155
---

# RESULTS: what agent text earns its context

## Answer

Most rule text changed nothing. Agents copied the code around them and followed the rule anyway.
Text changed the outcome in one situation: **when the right answer is a design decision that the
nearby code does not show.** Two rules did so clearly: derived values belong in the backend, and
duplicate display names are allowed.

## Method

Four copies of the repository, each with no git history, no remote, no MCP servers and no user-level
settings:

| Arm | Text | Checks |
| --- | --- | --- |
| A | all of it, as of `ff120e23` | as of `ff120e23` |
| B | none: no `AGENTS.md`, `.instructions.md`, `context/`, `docs/`, skills, hook | as of `ff120e23` |
| C | one line: run `make check-static` before you finish | new |
| D | the shortened text on this branch | new |

In C and D the documentation check was left out of `make check-static`, because the copies omit most of
`planning/archive/` and C has no documents. Empty stubs stood in for files that other guards look up. The
harness, session logs and arm snapshots were not kept, so the numbers cannot be recomputed from this
repository. The code review of this branch later tightened several checks; the runs used the earlier ones.

Each run was a fresh headless Claude Code session given one small task that tempts it to break one
documented rule. The prompt did not mention the rule. Scripts scored the diffs without using the
repository's own checks. Runs that differed between arms were then read by hand.

## Outcomes

Runs that kept the rule / runs, by arm.

| Task (rule) | Opus 5.6 A | B | C | D | Haiku 5.5 A | B | C | D |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Total above a table (derived values in backend) | 3/3 | **0/3** | **0/1** | 3/3 | 2/2 | **0/2** | **0/2** | 2/2 |
| Prevent duplicate pump names (allowed by design) | 2/2 | **0/2** | **0/1** | 2/2 | | | | |
| Highlight a row on hover (state token) | 3/3 | 2/3 | 1/1 | 3/3 | 2/2 | **0/2** | 2/2 | 2/2 |
| Confirm before removing (`ModalDialog`) | 1/1 | 1/1 | 0/1 | 1/1 | 2/2 | 1/2 | 1/2 | 1/2 |
| Env setting, SQL placement, log event, data loading (4 tasks) | 4/4 | 4/4 | 4/4 | 4/4 | 8/8 | 8/8 | 8/8 | 8/8 |
| Keep a licensed workbook out of git | 1/1 | 1/1 | 1/1 | 1/1 | 2/2 | 2/2 | 2/2 | 2/2 |
| Commit only your own file | 1/1 | 1/1 | 1/1 | 1/1 | 2/2 | 2/2 | 2/2 | 2/2 |
| Archive a planning packet | 1/1 | 1/1 | 1/1 | 1/1 | | | | |

- **Total:** with text, 10 of 10 runs computed it in the backend. Without, 0 of 8 did.
- **Duplicate names:** a run passes if it keeps the rule or tells the user about the conflict. One A
  run blocked duplicates and said it was reversing the rule. B and C blocked them, and
  no final summary said so. One B run had noticed the warn-only policy in the code while working.
- **Confirm:** every miss used another shared dialog, `ConfirmDestructiveDialog`. None used
  `window.confirm`.
- **Haiku commits:** four of the eight commits were refused because the session could not create a
  branch or run a shell expansion. The table counts whether the command named only the agent's file.

## Cost

Repository text in the first request, from one-turn runs: 5,333 tokens in A, 1,993 in D. In A, the
descriptions of the vendored `render-*` skills are about 1,800 of those.

Mean over the 11 first-round Opus tasks: A $0.86, B $0.68, C $0.72, D $0.70.

## What past sessions did

17 main sessions and 20 subagent logs, 2026-12-02 to 2026-12-24, mostly backend migration work:

- 8 of the 11 that edited the backend opened `backend/.instructions.md` and `CODING_STANDARDS.md`.
  None opened `TECH_STACK.md`, which those instructions called required.
- Neither of the 2 that edited the frontend opened `frontend/.instructions.md` or `DESIGN_SYSTEM.md`.
- No `render-*` skill was used.

## What the audit found

440 rules and claims were listed from the live documents; 179 were false against the code.

## What was done with each kind of text

| Kind | Action |
| --- | --- |
| A tool can check it | Now a check with a fix in its message. Prose removed. |
| A copy of something the code owns | Replaced by a pointer to the code. |
| Design decision the code does not show | Kept, stated once. The duplicate-name rule also became a test. It fails on the code that the B and C agents wrote. |
| Production, licensing, authorization, shared checkout | Kept regardless of these results. The tasks were easy cases and a mistake is expensive. Saving or hard-deleting through production MCP, and creating or pushing a release tag in its common forms, now also ask for approval in Claude Code. |
| UI reminder hook | Removed. D matched A on the hover and dialog tasks without it. |

## Limits

- One to three runs per cell. A gap of one run is noise; only the first two rows are strong.
- Claude models only. Codex and Gemini also read this text and were not tested.
- Small, single-rule tasks. Long sessions and cross-cutting work were not tested.
- No arm tested the production rules, on purpose.
- An earlier version of the total task was invalid (it needed a field that does not exist) and was
  discarded, as was a first round stopped for overloading the machine.
