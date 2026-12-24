---
status: draft
issue: 2399
spec: spec/2026-12-23-2399-delegated-approve.md
tiers:         # every implementation step
  1: "heavy - money: a run meant only to plan spends a full local build"
  2: "heavy - concurrency: the exit monitor decides whether a finished process is restarted or completed"
  3: "heavy - security: an approval now sends the task to an outside agent"
  4: "light - one message in one component, checked by tsc"
  5: "light - documentation"
reviewers:
  - agy (plan)   # an independent check of the three local-build routes
  - agy (diff)   # the implementer's blind spots
files:
  - apps/backend/agents/coder.py
  - apps/web-server/server/services/process_monitor.py
  - apps/web-server/server/services/delegation_runner.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/routes/plan_approval.py
  - apps/frontend-web/src/components/task-detail/PlanReviewSection.tsx
  - apps/web-server/tests/test_approve_delegated.py     # new
  - tests/test_plan_review_gate_snapshot.py
  - docs/docs/concepts/delegation.md
  - CHANGELOG.md
  - intent/2026-12-23-2399-delegated-approve.md
  - spec/2026-12-23-2399-delegated-approve.md
  - plan/2026-12-23-2399-delegated-approve.md
dependencies: []
---

# Plan: an approved delegated task is delegated, not built here

`dev` already holds #2394, #2373, #2397 and #2400. Line numbers below are from
`dev` at `c60adf21`, before this change.

Approve-plan always starts a local build. It must delegate a delegated task, as
Start does. Three other places also build locally on a delegation planning run:
the coder loop with an existing plan, the inline solo session, and the monitor's
auto-continuation (which also records `completed` for a planner-only run).
Recover with auto-restart and the start after spec creation build locally too.

Decided by the manager on the owner's pre-approval of 2026-12-23:

1. After approval a delegated task is delegated and goes to `backlog`. It is not
   built locally.
2. Recover ignores `autoRestart` for a delegated task.
3. A declined or finished delegation is built locally, by the rule #2400 merged.
4. Planning-only jobs in kubejob mode are left to #2408.
5. All other decisions in the spec stay: delegate through `run_delegation`; a
   failure answers 409, 503 or 500 and the approval stays; a planner-only exit 0
   records no task status; no new status, setting or endpoint.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Approving a delegated task delegates it and builds nothing | `tests/test_approve_delegated.py` | pre-merge |
| O2 A delegation planning run writes no code | the two new tests in `tests/test_plan_review_gate_snapshot.py` | pre-merge |
| O3 A planner-only run is not restarted or completed | the two planner tests in `test_approve_delegated.py` | pre-merge |
| O4 The button says what happened | `tsc --noEmit` and diff review | pre-merge |
| O5 A delegated task is not stuck, and Recover and spec creation do not build it | `tests/test_approve_delegated.py` | pre-merge |
| O6 A declined or finished delegation builds locally | `test_a_closed_delegation_is_built_locally` | pre-merge |

## Steps

1. `apps/backend/agents/coder.py`, `run_autonomous_agent`:
   - after `first_run = is_first_run(spec_dir)` (line 537), return `None` when
     `stop_after_planning and not first_run`.
   - line 557: `solo_plans_inline = not stop_after_planning and
     solo_session_plans_inline(solo, parallel)`.
   - Tests in `tests/test_plan_review_gate_snapshot.py`: give `_drive` a
     `stop_after_planning` argument. Assert no session with an existing plan, and
     the planner prompt for a solo task.
   red: `python -m pytest --asyncio-mode=auto tests/test_plan_review_gate_snapshot.py -k "delegation_with_a_plan or delegated_solo"` -> 2 fail before the change.
   Deps: none
   Traps: that file's autouse `_solo_off` sets `AIFACTORY_SOLO_MODE=off`. The
   solo test must delete it, or it passes on the old code.
   Skills: none
2. `apps/web-server/server/services/process_monitor.py` (about line 703):
   `planned_only = return_code == 0 and "--stop-after-planning" in (cmd or ())`.
   Add `not planned_only` to the auto-continuation condition. At the status block
   (line 812) use `written = not planned_only` and record only when `written`, so
   no status is written, emitted or notified. Send the usage snapshot with status
   `backlog`. Cleanup still runs. A non-zero exit is still recorded.
   red: `cd apps/web-server && python -m pytest --asyncio-mode=auto tests/test_approve_delegated.py -k planner_only_run` -> the `True` case fails before the change.
   Deps: none
   Traps: `cmd` can be `None`.
   Skills: none
3. Delegate on approval, and use one rule everywhere.
   - `services/delegation_runner.py`:
     - add `delegation_issue(project_id: str, project: dict, spec_dir: Path) ->
       int | None`. Read flags with `auto_fix_service._read_task_metadata`. Add
       no second reader. Return `None` without the flag, for a provider other
       than GitHub or GitLab, when `delegation_closed(project_id, spec_dir.name)`
       is true, or without a numeric issue (log that one). Import both helpers
       inside the function (import cycle).
     - `run_delegation` wraps the old body, now `_delegate`, and always calls
       `_park`: `in_progress` with no review reason becomes `backlog`.
     - `_delegate` starts no planner when the plan already has subtasks.
   - `routes/execution.py::start_task` (line 892): replace the inline rule with
     `delegation_issue`.
   - `routes/execution.py::recover_task` (line 1246): `auto_restart` is false when
     `delegation_issue` returns a number.
   - `services/process_monitor.py`, auto-start after spec creation: when
     `delegation_issue` returns a number, call `run_delegation`, log a failure,
     and return.
   - `routes/plan_approval.py::approve_plan` (line 191): initialise `delegated`,
     `copilot_assigned` and `issue_number`. Call `delegation_issue` under
     `request.auto_restart`, before the `try`. Start locally only when it is
     `None`. After `audit_task_action`, when there is a number, await
     `run_delegation` with `_provider_for(project_id)`. Re-raise `HTTPException`
     and `BuildBackendUnavailableError`. Turn other errors into 500 with
     `client_error(logger, "Plan approved, but delegation failed", e)`. Add
     `delegated` and `copilotAssigned` to the response.
   - Tests: `apps/web-server/tests/test_approve_delegated.py` (new), with the
     helpers of `test_unreadable_control.py`.
   red: `cd apps/web-server && python -m pytest --asyncio-mode=auto tests/test_approve_delegated.py` -> with step 2 missing too, 17 of 27 fail before the change.
   Deps: 1, 2 (without them the delegation still builds locally)
   Traps: the restart block swallows every `Exception`, so the delegation must be
   outside it. Keep the pause checks of #2394 and `mark_delegated` of #2400
   untouched.
   Skills: none
4. `PlanReviewSection.tsx`: keep the outcome in state. Show one of: delegated, no
   agent assigned, coding did not start (`autoRestarted` false), coding starts.
   Read `delegated`, `copilotAssigned` and `autoRestarted` from `response`
   itself: `api-client` passes a body with `success` through unwrapped.
   Deps: 3
   Traps: none
   Skills: none
5. `docs/docs/concepts/delegation.md`: a "With review before coding" section
   before "Provider differences". It says a closed delegation runs locally.
   `CHANGELOG.md`: a `### Fixed` entry under `## [Unreleased]`.
   Deps: 1, 2, 3
   Traps: none
   Skills: none

## Tests

Run with a temporary `HOME`.

- `cd apps/web-server && python -m pytest --asyncio-mode=auto tests/test_approve_delegated.py`
  -> 27 pass.
- `python -m pytest --asyncio-mode=auto tests/test_plan_review_gate_snapshot.py`
  -> 20 pass (2 new).
- `cd apps/web-server && python -m pytest --asyncio-mode=auto tests` -> all pass.
- `python -m pytest --asyncio-mode=auto $(grep -lE "agents\.coder|agents/coder|from coder|delegation|process_monitor|run_autonomous_agent" tests/test_*.py)`
  -> all pass.
- `cd apps/frontend-web && npx tsc --noEmit -p .` -> no errors (types only).
- `ruff check` and `ruff format --check` on the changed Python files.

## Rollback

Revert the merge commit. No data or schema changes.

## Deviations

None yet.

Known limits are under the spec's Risks. Kubejob first-run planning is left to
#2408.

## Evidence

## Review triage
