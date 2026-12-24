---
status: approved
issue: 2399
spec: spec/2026-12-23-2399-delegated-approve.md
tiers:         # every implementation step
  1: "heavy - money: a run meant only to plan spends a full local build"
  2: "heavy - concurrency: the exit monitor decides whether a finished process is restarted or completed"
  3: "heavy - concurrency: the task status must not claim a process that does not exist"
  4: "heavy - money: a delegated task must not be both built and delegated"
  5: "heavy - security: an approval now sends the task to an outside agent"
  6: "standard - one message in one component, with a new test"
  7: "light - documentation"
reviewers:
  - agy (plan)   # an independent check of the local-build routes
  - agy (diff)   # the implementer's blind spots
files:
  - apps/backend/agents/coder.py
  - apps/web-server/server/services/process_monitor.py
  - apps/web-server/server/services/delegation_runner.py
  - apps/web-server/server/services/agent_spec_creation.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/routes/plan_approval.py
  - apps/frontend-web/src/components/task-detail/PlanReviewSection.tsx
  - apps/frontend-web/src/components/task-detail/PlanReviewSection.test.tsx   # new
  - apps/web-server/tests/test_approve_delegated.py     # new
  - tests/test_plan_review_gate_snapshot.py
  - tests/test_agent_spec_creation_mixin.py
  - docs/docs/concepts/delegation.md
  - CHANGELOG.md
  - intent/2026-12-23-2399-delegated-approve.md
  - spec/2026-12-23-2399-delegated-approve.md
  - plan/2026-12-23-2399-delegated-approve.md
dependencies: []
---

# Plan: an approved delegated task is delegated, not built here

`dev` already holds #2394, #2373, #2397 and #2400.

Approve-plan always starts a local build. It must delegate a delegated task, as
Start does. Other places also build a delegated task here: the coder loop with
an existing plan, the inline solo session, the monitor's auto-continuation,
Recover, and spec creation that chains into the build.

Decided by the manager on the owner's pre-approval of 2026-12-23:

1. After approval a delegated task is delegated and goes to `backlog`. It is not
   built locally.
2. Recover ignores `autoRestart` for a delegated task.
3. A declined or finished delegation is built locally, by the rule #2400 merged.
4. Planning-only jobs in kubejob mode are left to #2408.
5. A delegated task is never both built and delegated. Its spec creation stops
   before the build, in subprocess and kubejob mode. This is decided before the
   process starts. The monitor delegates only if the process stopped there.
6. If the delegation flags change while spec creation runs, exactly one of the
   two happens. The task log says which.
7. Approve checks everything that can fail before it writes `in_progress`. If
   delegation then fails, the task goes to `backlog` on disk and the live page
   is told. No path leaves `in_progress` without a process.
8. Every outcome has a check that fails on the old code.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Approving a delegated task delegates it and builds nothing | `test_approve_delegates` | pre-merge |
| O2 A delegation planning run writes no code | two new tests in `test_plan_review_gate_snapshot.py` | pre-merge |
| O3 A planner-only run is not restarted, completed or announced | the planner and retry tests | pre-merge |
| O4 The button says what happened | `PlanReviewSection.test.tsx` | pre-merge |
| O5 No stuck status; Recover and spec creation do not build | the park, recover and spec-creation tests | pre-merge |
| O6 Only a declined or finished delegation builds locally | `test_only_a_closed_delegation_is_built_locally` | pre-merge |

The `building` cases of the O6 test fail on the old code. The `declined` and
`in_review` cases pass there. They guard against delegating a closed task again.

## Steps

Paths under `server/` are in `apps/web-server/`. Run web-server tests from
`apps/web-server`. "web tests" means `tests/test_approve_delegated.py`. It uses
the helpers of `test_unreadable_control.py`. Write each step's tests first.

1. `apps/backend/agents/coder.py`, `run_autonomous_agent`:
   - after `first_run = is_first_run(spec_dir)`, return `None` when
     `stop_after_planning and not first_run`.
   - `solo_plans_inline = not stop_after_planning and
     solo_session_plans_inline(solo, parallel)`.
   - In `tests/test_plan_review_gate_snapshot.py`, give `_drive` a
     `stop_after_planning` argument and add two tests.
   red: `python -m pytest --asyncio-mode=auto tests/test_plan_review_gate_snapshot.py -k "delegation_with_a_plan or delegated_solo"` -> 2 fail before the change.
   Deps: none
   Traps: that file's autouse `_solo_off` sets `AIFACTORY_SOLO_MODE=off`. The
   solo test must delete it, or it passes on the old code.
   Skills: none
2. `server/services/process_monitor.py`, the end of a run:
   - `planned_only = return_code == 0 and "--stop-after-planning" in (cmd or ())`.
   - Add `not planned_only` to the auto-continuation condition.
   - `written = not planned_only`, and record status only when `written`.
   - Send the usage snapshot with status `backlog`.
   - Send no `task_failed` notification when `planned_only`. A plan with an old
     failed subtask would otherwise send one.
   - Both retry paths (model fallback, profile failover) pass `cmd=cmd` to the
     next monitor, still with `env=None`. So the flags of the run are kept.
   red: `python -m pytest --asyncio-mode=auto tests/test_approve_delegated.py -k "planner_only_run or retried_run or planner_run_on_a_failed"` -> 4 fail before the change.
   Deps: none
   Traps: `cmd` can be `None`. `env=None` is what stops a second retry.
   Skills: none
3. `server/services/delegation_runner.py`:
   - add `delegation_issue(project_id, project, spec_dir) -> int | None`. Read
     flags with `auto_fix_service._read_task_metadata`. Return `None` without
     `enableDelegation`, for a provider other than GitHub or GitLab, when
     `delegation_closed` is true, or without a numeric issue (log that one).
     Import both helpers inside the function (import cycle).
   - `run_delegation` wraps the old body, now `_delegate`. It always calls
     `_park`: `in_progress` with no review reason becomes `backlog`.
   - on an exception it calls `park_and_announce`, which parks and emits
     `backlog`. It also emits when the disk has no status, because spec
     creation can rewrite the plan without one.
   - `_delegate` starts no planner when the plan already has subtasks.
   red: `python -m pytest --asyncio-mode=auto tests/test_approve_delegated.py -k "delegation_issue or idle_in_progress or no_status"` -> 9 fail before the change.
   Deps: none
   Traps: keep the pause checks of #2394 and `mark_delegated` of #2400.
   Skills: none
4. Spec creation.
   - `server/services/agent_spec_creation.py`: read `delegation_issue` before
     the command is built. Call
     `build_chain_args(kubejob_enabled or delegated)`. Fix the log text.
     Update the source assertion in `tests/test_agent_spec_creation_mixin.py`.
   - `server/services/process_monitor.py`, auto-start after spec creation (a
     spec that needs no review). Take `project_id` from `task_id` before the
     `:`, and the project from `load_projects()`. Call `delegation_issue`.
     `stopped = cmd is None or "--no-build" in cmd` (`None` is a spec Job).
     Write one line to the task log, then:

     | issue | stopped | exit | result | log says |
     |---|---|---|---|---|
     | none | any | any | old auto-start | Not delegated |
     | number | no | any | old auto-start | turned on after the start |
     | number | yes | 0 | `run_delegation` | Delegating issue #N |
     | number | yes | not 0 | park, build nothing | Spec creation failed |

     A failed delegation, or a failed `_provider_for`, parks the task and
     announces it. An unknown project also ends there.
   - The line "Not delegated" is written for every task that reaches this
     point, also one that never asked for delegation.
   red: `python -m pytest --asyncio-mode=auto tests/test_approve_delegated.py -k "after_spec_creation or delegated_spec_run"` -> 7 fail before the change.
   Deps: 2, 3
   Traps: a failed subprocess run also reaches this branch (`proc.pid` is set).
   Skills: none
5. Routes.
   - `server/routes/execution.py::start_task`: replace the inline rule with
     `delegation_issue`.
   - `recover_task`: `auto_restart` is false when `delegation_issue` returns a
     number.
   - `server/routes/plan_approval.py::approve_plan`:
     - with `auto_restart`, call `delegation_issue` and then `_provider_for`
       before anything is written. A provider error answers 500 "the plan was
       not approved".
     - start the local build only when there is no issue number.
     - with no issue number and no started run, and nothing running anywhere,
       call `park_and_announce`. This covers a failed restart and
       `auto_restart: false`.
     - after `audit_task_action`, outside the block that swallows restart
       errors, await `run_delegation`. Re-raise `HTTPException` (409) and
       `BuildBackendUnavailableError` (503). Turn other errors into 500 "Plan
       approved, but delegation failed" with `client_error`.
     - add `delegated` and `copilotAssigned` to the response.
   red: `python -m pytest --asyncio-mode=auto tests/test_approve_delegated.py -k "approve_delegates or approve_of or approve_keeps or approve_leaves or approve_does or approve_reports or approve_writes or approve_without or approve_still or recover_does or closed_delegation"` -> 13 fail before the change.
   Deps: 1, 2, 3
   Traps: the restart block swallows every `Exception`.
   Skills: none
6. `PlanReviewSection.tsx`: keep the outcome in state. Show one of: delegated,
   no agent assigned, coding did not start (`autoRestarted` false), coding
   starts. Read the fields from `response` itself: `api-client` passes a body
   with `success` through unwrapped. Add `PlanReviewSection.test.tsx` (vitest,
   jsdom, stubbed `fetch`, four cases).
   Check: `cd apps/frontend-web && NODE_ENV=test npx vitest run src/components/task-detail/PlanReviewSection` -> 3 of 4 fail before the change.
   Deps: 5
   Traps: none
   Skills: none
7. `docs/docs/concepts/delegation.md`: a "With review before coding" section
   before "Provider differences". `CHANGELOG.md`: a `### Fixed` entry under
   `## [Unreleased]`.
   Deps: 1-5
   Traps: none
   Skills: none

## Tests

Run with a temporary `HOME`.

- `cd apps/web-server && python -m pytest --asyncio-mode=auto tests/test_approve_delegated.py`
  -> 45 pass (33 fail before the change).
- `python -m pytest --asyncio-mode=auto tests/test_plan_review_gate_snapshot.py tests/test_agent_spec_creation_mixin.py`
  -> 26 pass (3 fail before the change).
- `cd apps/web-server && python -m pytest --asyncio-mode=auto tests` -> all pass.
- `python -m pytest --asyncio-mode=auto $(grep -lE "agents\.coder|agents/coder|from coder|delegation|process_monitor|run_autonomous_agent|spec_creation" tests/test_*.py)`
  -> all pass.
- `cd apps/frontend-web && NODE_ENV=test npx vitest run src/components/task-detail/PlanReviewSection`
  -> 4 pass. `npx tsc --noEmit -p .` -> no errors.
- `ruff check` and `ruff format --check` on the changed Python files.

## Rollback

Revert the merge commit. No data or schema changes.

## Deviations

None yet.

Known limits are under the spec's Risks.

## Evidence

- 1 red: `pytest tests/test_plan_review_gate_snapshot.py tests/test_agent_spec_creation_mixin.py` on the old code → 3 failed, 23 passed
- 1: 102 root test files that touch these modules, the two above included → 1510 passed, 26 skipped
- 2 red: `pytest apps/web-server/tests/test_approve_delegated.py` on the old code → 33 failed, 12 passed
- 2: `pytest apps/web-server/tests/test_approve_delegated.py` with the related web-server test files → 742 passed
- 2: `pytest apps/web-server/tests/test_approve_delegated.py` after the review fix → 47 passed
- 3 red: `pytest apps/web-server/tests/test_approve_delegated.py` on the old code → 33 failed, 12 passed
- 3: `pytest apps/web-server/tests/test_approve_delegated.py` → passed
- 4 red: `pytest apps/web-server/tests/test_approve_delegated.py` on the old code → 33 failed, 12 passed
- 4: `pytest apps/web-server/tests/test_approve_delegated.py` → passed
- 5 red: `pytest apps/web-server/tests/test_approve_delegated.py` on the old code → 33 failed, 12 passed
- 5: `pytest apps/web-server/tests/test_approve_delegated.py` → passed
- 6: `npx vitest run src/components/task-detail/PlanReviewSection.test.tsx` → 4 passed; on the old component 3 failed
- 6: `npx tsc --noEmit -p .` → clean
- 7: docs/docs/concepts/delegation.md
- 7: CHANGELOG.md
- O1: `pytest apps/web-server/tests/test_approve_delegated.py -k test_approve_delegates` → passed
- O2: `pytest tests/test_plan_review_gate_snapshot.py` → passed
- O3: `pytest apps/web-server/tests/test_approve_delegated.py` → passed
- O4: `npx vitest run src/components/task-detail/PlanReviewSection.test.tsx` → 4 passed
- O5: `pytest apps/web-server/tests/test_approve_delegated.py` → passed
- O6: `pytest apps/web-server/tests/test_approve_delegated.py -k test_only_a_closed_delegation_is_built_locally` → passed

## Review triage

- agy-plan r1: 6 findings
- agy-plan r1 F1 a delegated task can be built locally and delegated in subprocess mode => fixed (e190584908)
- agy-plan r1 F2 approve writes in_progress before the provider can fail => fixed (e190584908)
- agy-plan r1 F3 the checks for the button and the closed delegation pass without the change => fixed (e190584908)
- agy-plan r1 F4 a planner-only exit on a plan with a failed subtask still announces a failure => fixed (e190584908)
- agy-plan r1 F5 the plan does not say how the monitor finds the project => fixed (e190584908)
- agy-plan r1 F6 start_auto_fix delegates again over a declined item => rejected: it never builds as well, and #2400 put it out of scope
- agy-diff r1: 1 finding
- agy-diff r1 F1 a boolean or a non-ASCII digit is taken as an issue number => fixed (apps/web-server/server/services/delegation_runner.py)
