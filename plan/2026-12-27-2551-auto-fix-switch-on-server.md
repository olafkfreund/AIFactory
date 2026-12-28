---
status: approved
issue: 2551
spec: spec/2026-12-27-2551-auto-fix-switch-on-server.md
tiers:
  1: "heavy - money: decides whether a poll starts paid runs"
  2: "light - changelog and one OpenAPI description"
reviewers:
  - agy (plan)  # the gate and what it does not cover, before approval
  - agy (diff)  # provider other than the implementer
files:
  - intent/2026-12-27-2551-auto-fix-switch-on-server.md
  - spec/2026-12-27-2551-auto-fix-switch-on-server.md
  - plan/2026-12-27-2551-auto-fix-switch-on-server.md
  - apps/web-server/server/services/auto_fix_service.py
  - apps/web-server/server/routes/auto_fix.py
  - tests/test_auto_fix_round_limit.py
  - apps/web-server/openapi.yaml
  - CHANGELOG.md
dependencies: []
---

# Plan: the server checks the Auto-Fix switch (#2551)

## Why

The GitHub Issues page reads the Auto-Fix switch only when it loads, and polls
`check-new` while its own copy says on. `check_new_and_start_all` and
`_run_round` check that a configuration exists, never `enabled`. A tab opened
before somebody switched Auto-Fix off goes on starting paid runs, and a round
already running goes on to its next start.

## Proposed outcome

- **O1.** A poll of a project with Auto-Fix off lists and starts no issue.
- **O2.** A running round stops before its next start once Auto-Fix is off.
- **O3.** A `check-new` call still advances tasks already handed over.

## Design

Ported from TFactory#1955.

- `_switched_on(project_id)` reads the saved `enabled` value on each call.
- `_run_round` lists issues only when it is on, else the list is empty.
- The start loop checks it before every start and stops when it is off. The
  start already running finishes.
- `waiting` is listed minus started minus failed, so issues left by a stopped
  round are counted. Otherwise it is the same number as before.
- The answer stays 200. The git pull and the delegation tracker run as before.
- One info log line when off at listing, one when a round is stopped.
- A direct `check-new` call obeys the switch, also on a project that never had
  it on. The one-issue start route does not: it is a manual action.
- No page change.

Alternatives rejected:

- Check in the route: does not stop a running round.
- Reload the switch in the page: an old tab keeps its old code and state.
- Answer 4xx when off: the page's timer would log errors.

Risks:

- A script that calls `check-new` with the switch off now gets an empty answer.
- A page loaded with Auto-Fix off does not poll, and `check-new` runs the
  delegation tracker here, so delegated tasks may keep their status until
  Auto-Fix is on again or `check-new` is called. Not new with this change.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a poll with Auto-Fix off lists and starts nothing | `test_a_poll_with_auto_fix_off_starts_none` | pre-merge |
| O2 a running round stops before its next start | `test_switching_auto_fix_off_stops_the_rest_of_a_round` | pre-merge |
| O3 a `check-new` call still advances handed-over tasks | the tracker assertion in `test_a_poll_with_auto_fix_off_starts_none` | pre-merge |

## Steps

1. In `tests/test_auto_fix_round_limit.py` give the `board` project
   `"autoFix": {"enabled": True}` and add the two tests above. In
   `auto_fix_service.py` add `_switched_on`; in `_run_round` call
   `check_new_issues` only when it is true, `break` the start loop when it is
   false, and return `waiting` as listed minus started minus failed.
   Verify: the new tests fail before and pass after.
   Deps: none
   Traps: the existing tests need the switch on in their fixture; run tests with a
   temporary HOME
   Skills: none
2. `CHANGELOG.md` (Unreleased, Fixed, first) and, in the #2538 entry, say that
   waiting issues start only while Auto-Fix New is on. Add one line to the
   `check-new` docstring and regenerate `apps/web-server/openapi.yaml`.
   Verify: the OpenAPI diff is that description only.
   Deps: 1
   Traps: the generator needs a temporary HOME and `APP_DISABLE_AUTH=true`
   Skills: none

## Tests

- `pytest` on the files in `tests/` that name `auto_fix` or `check-new`, and in
  `apps/web-server` (`--asyncio-mode=auto`) on those that name those or `openapi`.
- ruff check and ruff format on the changed Python files.

## Rollback

Revert the merge commit. No data, schema or setting change.

## Deviations

## Evidence

- 1 red: `pytest tests/test_auto_fix_round_limit.py` with the new tests on dev's code → 3 failed, 14 passed
- 1: `pytest` on the tests/ files that name auto_fix or check-new → 167 passed
- 1: `python scripts/cq_ratchet.py` with ruff and mypy → 0 regressed
- 2: CHANGELOG.md
- 2: apps/web-server/openapi.yaml
- O1: `pytest tests/test_auto_fix_round_limit.py -k auto_fix_off` → passed in the run above
- O2: `pytest tests/test_auto_fix_round_limit.py -k switching` → passed in the run above
- O3: `pytest tests/test_auto_fix_round_limit.py -k auto_fix_off` → passed in the run above (the tracker still runs)

## Review triage

- agy-plan r1: 0 findings
- agy-diff r1: 0 findings
