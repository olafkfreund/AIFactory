---
status: approved
issue: 2488
spec: spec/2026-12-23-2488-correction-running-task.md
tiers:
  1: "heavy — concurrency between a correction fixer and a running build"
  2: "light — one changelog line and the regenerated OpenAPI text"
reviewers:
  - agy   # plan review: heavy concurrency change
  - agy   # diff review: a provider other than the implementer
files:
  - intent/2026-12-23-2488-correction-running-task.md
  - spec/2026-12-23-2488-correction-running-task.md
  - plan/2026-12-23-2488-correction-running-task.md
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/services/pr_endgame.py
  - apps/web-server/server/services/completion_orchestration.py
  - apps/web-server/openapi.yaml
  - tests/test_running_task_correction.py
  - tests/audit/test_task_action_audit.py
  - apps/web-server/tests/test_correction_job_backend.py
  - apps/web-server/tests/test_inpod_slice_d.py
  - apps/web-server/tests/test_w2_approved_branch_handoff.py
  - CHANGELOG.md
dependencies: []
---

# Plan: no correction next to a running build (#2488)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Decisions

- The route refuses. A confirmed correction for a queued or running task is
  409 and writes nothing. A preview is unchanged.
- Queued first, then `is_running_anywhere`.
- One message: "The task is running or waits in the build queue; nothing was
  changed. Stop it, or send the correction after its build." TFactory retries a
  409 only when it holds "waits in the build queue".
- The PR verdict watcher waits while a build of its task runs. It is a
  background task that polls after its build has ended, so a later build can run.
  `watch_and_finish` gets a `busy` hook next to `_paused`; it holds verdict,
  fixer, rebase, push and merge, and uses no fix cycle.
- Two corrections at once, and a Start while a fixer works, stay possible:
  follow-up.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Correction on a running task is 409, nothing changed, retried | the three refusal tests in tests/test_running_task_correction.py | pre-merge |
| O2 Preview and idle task unchanged | test_correction_on_an_idle_task_still_starts and tests/test_queued_second_worker.py | pre-merge |
| O3 Watcher leaves a building worktree alone, works on an idle task | test_endgame_leaves_a_building_worktree_alone (hook taken from the real completion) | pre-merge |

## Steps

The tried change is `aif2488.patch` in the manager's wave4 folder.

1. Code and tests.
   - `routes/execution.py`, `apply_task_correction`, the second
     `if request.confirm:` block: take `service = get_agent_service()`; raise the
     409 above when `await keeps_queued_place(task_id, "in_progress", service)
     or await service.is_running_anywhere(task_id)`. Comment that the phrase is
     TFactory's retry marker. Docstring: "A confirmed correction for a task that
     is running or waits in the build queue is a 409."
   - `services/pr_endgame.py`: `watch_and_finish` and `run_pr_endgame` take
     `busy: Callable[[], Awaitable[bool]] | None = None`; the poll loop waits
     when `_paused(spec_dir) or (busy is not None and await busy())`.
   - `services/completion_orchestration.py`: pass
     `busy=lambda: _task_has_build(task_id)` to `run_pr_endgame`. The new
     module function asks `is_queued_anywhere`, then `is_running_anywhere`. It
     imports `get_agent_service` inside, because of the import cycle with
     `agent_service.py`.
   - The watcher's log line says "paused or building".
   - New `tests/test_running_task_correction.py` with a fake fixer and runner.
   - Stub `execution.get_agent_service` with an idle `is_running_anywhere` next to
     the existing `keeps_queued_place` stubs in
     `tests/audit/test_task_action_audit.py`, `test_correction_job_backend.py`,
     `test_inpod_slice_d.py` and `test_w2_approved_branch_handoff.py`.
   -> verify: the Tests section.
   Deps: none
   Traps: temporary HOME, no real database, never a real agent.
   Skills: none
2. `CHANGELOG.md` under Unreleased / Fixed. Regenerate the OpenAPI text:
   `APP_DISABLE_AUTH=true <web-server venv>/bin/python scripts/generate-openapi-spec.py`.
   -> verify: the only change in `openapi.yaml` is that operation's description.
   Deps: 1
   Traps: do not edit `openapi.yaml` by hand.
   Skills: none

## Post-merge

1. File a follow-up: two corrections at once, and a Start while a correction
   or endgame fixer works, still put two agents on one task.
2. Otherwise only the normal release.

## Tests

`pytest tests/test_running_task_correction.py`: 5 fail and 3 pass before the
change, 8 pass after it. The related set is every test file that names the PR
endgame or terminal completion, plus `tests/test_queued_second_worker.py`,
`tests/test_stop_queued_task.py`, `apps/web-server/tests/test_question_guards.py`,
`tests/test_mcp_task_control.py`, `tests/test_mcp_stdio_task_access.py` and the
four stubbed files: 1318 passed, 1 skipped. Run the queue tests also with
`DATABASE_URL=postgresql+asyncpg://nobody@127.0.0.1:1/none`. With that
address, `test_paused_task_can_be_archived` and
`test_copilot_dispatch_requires_approval_clear[None]` already fail on `dev`.

## Rollback

Revert the commit. No data or schema changes.

## Deviations

- `apps/web-server/tests/test_investigations_switch.py` also changes. It left a
  shared agent service with a database behind for later tests. On dev, running
  it before `test_worktree_merge_abort.py` fails too; the new stubs removed an
  earlier test that hid this.
- The new test file has 13 cases, not 8: two tests were added in the reviews.

## Evidence

- 1 red: `pytest tests/test_running_task_correction.py` with the code of dev → 10 failed, 3 passed
- 1: 68881ced
- 1: `pytest tests/test_running_task_correction.py` → 13 passed
- 1: `pytest tests` in apps/web-server → 2837 passed, 1 skipped
- 1: `pytest` on 156 related root test files with an unreachable database → 2423 passed, 26 skipped, 1 xpassed, 2 failed (test_merger_lifespan_wiring.py, which needs a database setting it can use: the same 2 fail on dev and pass without that setting)
- 2: CHANGELOG.md
- 2: apps/web-server/openapi.yaml
- O1: `pytest tests/test_running_task_correction.py` → 13 passed
- O2: `pytest tests/test_running_task_correction.py` → 13 passed
- O3: `pytest tests/test_running_task_correction.py` → 13 passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 a build that waits in the queue does not hold the watcher => fixed (6d251e9c)
- agy-plan r1 F2 a later build does not run its own endgame => fixed (6d251e9c)
- agy-plan r1 F3 a test file is named with the wrong folder => fixed (6d251e9c)
- agy-plan r1 F4 the import cycle and the log line are not mentioned => fixed (6d251e9c)
- agy-diff r1: 3 findings
- agy-diff r1 F1 a changed test file is not in the files list => rejected: it is listed under Deviations, as the workflow asks
- agy-diff r1 F2 no test that the endgame hands the check to its watcher => fixed (tests/test_running_task_correction.py)
- agy-diff r1 F3 the Tests section gives old counts => fixed (plan/2026-12-23-2488-correction-running-task.md)
