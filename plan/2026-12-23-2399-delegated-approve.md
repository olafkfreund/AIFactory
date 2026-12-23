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

**Needs #2394 (PR #2402) merged first.** It changes `plan_approval.py`,
`execution.py` and `delegation_runner.py`. Rebase onto `dev` with it before
step 1. Line numbers below are from that branch at `a03c0df4`.

Approve-plan always starts a local build. It must delegate a delegated task, as
Start does. Three other places also build locally on a delegation planning run:
the coder loop with an existing plan, the inline solo session, and the monitor's
auto-continuation (which also records `completed` for a planner-only run).

Decided by the manager on the owner's pre-approval of 2026-12-23:

- Delegate after approval through `run_delegation`, the path Start uses.
- A delegation failure answers 409 or 500; the approval stays; Start retries.
- A planner-only exit 0 records and announces no task status.
- No new status, setting or endpoint.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Approving a delegated task delegates it and builds nothing | `tests/test_approve_delegated.py` | pre-merge |
| O2 A delegation planning run writes no code | the two new tests in `tests/test_plan_review_gate_snapshot.py` | pre-merge |
| O3 A planner-only run is not restarted or completed | `test_a_planner_only_run_is_not_continued_or_completed` | pre-merge |
| O4 The button says what happened | `tsc --noEmit` and diff review | pre-merge |

## Steps

1. `apps/backend/agents/coder.py`, `run_autonomous_agent`:
   - after `first_run = is_first_run(spec_dir)` (line 537), return `None` when
     `stop_after_planning and not first_run`.
   - line 557: `solo_plans_inline = not stop_after_planning and
     solo_session_plans_inline(solo, parallel)`.
   - Tests in `tests/test_plan_review_gate_snapshot.py`: give `_drive` a
     `stop_after_planning` argument; assert no session with an existing plan, and
     the planner prompt for a solo task.
   Deps: none
   Traps: that file's autouse `_solo_off` sets `AIFACTORY_SOLO_MODE=off`; the
   solo test must delete it or it passes on the old code.
   Skills: none
2. `apps/web-server/server/services/process_monitor.py` (about line 703):
   `planned_only = return_code == 0 and "--stop-after-planning" in (cmd or ())`.
   Add `not planned_only` to the auto-continuation condition. At the status block
   (about line 823) use `written = not planned_only` and record only when
   `written`, so no status is written, emitted or notified. Cleanup still runs.
   Test: the parametrised monitor test in the new test file.
   Deps: none
   Traps: `cmd` can be `None`.
   Skills: none
3. Delegate on approval.
   - `services/delegation_runner.py`: add `delegation_issue(project: dict,
     task_metadata: dict) -> int | None` before `run_delegation`, with the rule
     now inline in `start_task` (flag, GitHub or GitLab, numeric issue).
   - `routes/execution.py` (lines 891-936): use it; keep the "no
     githubIssueNumber" warning.
   - `routes/plan_approval.py`: initialise `delegated = False` and
     `issue_number = None` before the auto-restart block; initialise
     `metadata = {}` beside `mode`; call the local start only when
     `delegation_issue(projects[project_id], metadata)` is `None`. After
     `audit_task_action`, when there is an issue number, await `run_delegation`
     with `_provider_for(project_id)`; re-raise `HTTPException`, turn other
     errors into 500 with `client_error(logger, "Plan approved, but delegation
     failed", e)`. Add `delegated` to the response. Import inside the function,
     as the file does.
   - Tests: `apps/web-server/tests/test_approve_delegated.py` (new), using the
     helpers of `test_unreadable_control.py`.
   Deps: 1, 2 (without them the delegation still builds locally)
   Traps: the restart block swallows every `Exception`, so the delegation must be
   outside it. Keep #2394's pause checks untouched.
   Skills: none
4. `PlanReviewSection.tsx`: keep `delegated` in state and show "Plan approved!
   Delegated to GitHub Copilot." `api-client` passes a body with `success` through
   unwrapped, so read `delegated` and
   `copilotAssigned` from `response` itself, not `response.data`.
   Deps: 3
   Traps: none
   Skills: none
5. `docs/docs/concepts/delegation.md`: a "With review before coding" section
   before "Provider differences". `CHANGELOG.md`: a `### Fixed` entry under
   `## [Unreleased]`.
   Deps: 1, 2, 3
   Traps: none
   Skills: none

## Tests

Run with a temporary `HOME`.

- `cd apps/web-server && python -m pytest --asyncio-mode=auto tests` -> all pass.
- `python -m pytest --asyncio-mode=auto $(grep -lE "agents\.coder|agents/coder|from coder|delegation|process_monitor|run_autonomous_agent" tests/test_*.py)`
  -> all pass (includes `test_plan_review_gate_snapshot.py`).
- `cd apps/frontend-web && npx tsc --noEmit -p .` -> no errors (types only).
- `ruff check` and `ruff format --check` on the changed Python files.

## Rollback

Revert the merge commit. No data or schema changes.

## Deviations

None yet.

Known limits are listed under the spec's Risks. Kubejob first-run planning,
recorded completed by reconcile, needs a follow-up issue.

## Evidence

## Review triage
