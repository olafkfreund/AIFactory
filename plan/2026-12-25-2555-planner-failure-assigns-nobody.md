---
status: approved
issue: 2555
spec: spec/2026-12-25-2555-planner-failure-assigns-nobody.md
tiers:
  1: "heavy - money: decides whether a paid coding agent is assigned; includes the backend exit code and a process kill"
  2: "light - one changelog entry and one docs paragraph"
reviewers:
  - agy (plan)  # the success condition, the Job paths and the wait on the monitor
  - agy (diff)  # provider other than the implementer
files:
  - intent/2026-12-25-2555-planner-failure-assigns-nobody.md
  - spec/2026-12-25-2555-planner-failure-assigns-nobody.md
  - plan/2026-12-25-2555-planner-failure-assigns-nobody.md
  - CHANGELOG.md
  - apps/backend/agents/coder.py
  - apps/backend/cli/build_commands.py
  - apps/web-server/server/routes/auto_fix.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/routes/plan_approval.py
  - apps/web-server/server/services/agent_kubejob.py
  - apps/web-server/server/services/agent_queue.py
  - apps/web-server/server/services/agent_service.py
  - apps/web-server/server/services/auto_fix_service.py
  - apps/web-server/server/services/delegation_runner.py
  - apps/web-server/server/services/process_monitor.py
  - apps/web-server/tests/test_approve_delegated.py
  - apps/web-server/tests/test_delegation_queue.py
  - apps/web-server/tests/test_pause_copilot_guard.py
  - apps/web-server/tests/test_queue_start_status.py
  - apps/web-server/tests/test_unreadable_control.py
  - tests/test_build_backend_503.py
  - docs/docs/concepts/delegation.md
  - tests/test_delegation_planner_failure.py
  - tests/test_delegation_v1_gaps.py
  - tests/test_delegation_v1b.py
  - tests/test_kubejob_delegation.py
  - tests/test_plan_review_gate_snapshot.py
dependencies: []
---

# Plan: a planner that failed assigns no agent (#2555)

Decided by the manager on the owner's pre-approval of 2026-12-23.

The claim holds on `origin/dev` 0e7071c9. `_plan_first` never reads the exit
code and falls through after the timeout, `continue_delegation` posts after a
failed Job, `_delegate` posts without requiring a subtask, and
`agents/coder.py` returns (exit 0) after a failed planner session.

A tried patch is at
`/tmp/claude-1000/s/816111508701/scratchpad/wave4/aif2555.patch`. It is a
convenience; the steps below are complete without it.

Decisions:

- A delegation posts and assigns only when the spec folder's plan has at least
  one subtask. The check is in `_delegate`, after the pause check and before the
  dedupe and `claim_delegation`, so every path passes it.
- A delegation planner session that errors returns `planner_failed`; `run.py`
  exits 1. After a rate-limit wait the planner runs again.
- A failed planner's plan is set aside (`implementation_plan.failed.json`, then
  `phases: []`) in the spec folder and the worktree. The monitor does it for a
  non-zero or stopped `--stop-after-planning` run before any retry, because a
  retry that finds subtasks exits 0 at once. A failed Job does it too.
- A stop does not wait for the monitor: `stop_task` sets the plan aside before
  it drops a local planner run, and after it deletes a pending planning Job. A
  stopped planner fails also when it exits 0.
- A second click while a planner runs shares that run (`_planning`); while a
  planning Job is out, or another local run of the task is live (a planner the
  build queue started), it answers `planning`. The synced partial plan is never
  posted.
- Local planner: after `proc.wait()` wait at most 60 s until
  `running_tasks[task_id]` is no longer that process. If the monitor put a new
  process there, judge that one; each gets 300 s. On timeout set
  `_task_profiles[task_id]["attempt"] = 2`, then
  `kill_descendants(proc)` and `_kill_group(proc)` (#2494; by group id, because
  the leader may be reaped once its children die). Timeout or non-zero exit fails. If the
  run also paused the task, answer the pause (409).
- A start that returns `None` on the subprocess backend is a queued planner:
  hand nothing over and say to press Start when it has run. It stays queued.
- A failed planning Job (also time limit, vanished Job, planner that could not
  start from the queue) posts nothing, even with a plan. This reverses #2422.
- On failure: task log error "Not delegated: <reason>. Nothing was posted or
  assigned.", planning phase `failed`, board parked as today, `/start`,
  `/approve-plan` and the Auto-Fix start 502, Auto-Fix queue item `failed` with
  `error`, also for a Job that fails or is stopped later. No new status.
- No OpenAPI change: no signature or docstring changes.

Merge order: #2533 and #2494 are in `dev`. The patch applies on `dev` 0e7071c9.
#2545 and #2495 merge first and are behind `dev`. On `dev` merged with #2545
(committed and uncommitted work) it applies cleanly and the related tests and
#2545's changed tests pass. #2495 merged with `dev` conflicts on its own
(`routes/execution.py`, `services/agent_service.py` and two text files), so it
was not tested there. After they land, rebase and rerun the tests.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a failed, stopped, timed-out, empty or unrun planner posts and assigns nothing | `tests/test_delegation_planner_failure.py`, `tests/test_kubejob_delegation.py` | pre-merge |
| O2 the task says why and can be started again | `tests/test_delegation_planner_failure.py`, `apps/web-server/tests/test_approve_delegated.py` | pre-merge |
| O3 a good run is posted once and a second click starts no planner | `tests/test_delegation_planner_failure.py` | pre-merge |
| O4 a failed or stopped plan is not reused | `apps/web-server/tests/test_approve_delegated.py`, `tests/test_delegation_planner_failure.py` | pre-merge |

## Steps

1. Code and tests.
   `apps/backend/agents/coder.py`: in the `status == "error"` branch, with
   `stop_after_planning`, end the planning phase as failed and return
   `"planner_failed"`; before the rate-limit `continue`, set `first_run = True`.
   `apps/backend/cli/build_commands.py`: exit 1 on `"planner_failed"`.
   `services/delegation_runner.py`: add `PlannerFailedError`, `_planning`,
   `MONITOR_TIMEOUT_SECONDS = 60`, `_log_planner_failure` (task log and planning
   phase, never raises), `_wait_for_planner`, `discard_failed_plan(project_path,
   spec_id)` (never raises), `_planner_job_runs` (Kubernetes, delegation mark
   pending and job id active); use them in `_plan_first` and `_delegate`; add the
   subtask check; `continue_delegation(job_id, active, failed=None)` sets the
   plan aside, logs and returns when `failed` is set, and returns quietly on
   `PlannerFailedError`; `run_delegation` logs that error before it parks.
   `services/agent_service.py::stop_task`: call `discard_failed_plan` after
   `_stop_process` for a `planner_only` run, and `discard_stopped_job_plan` when
   `drop_delegation` found a pending planning Job.
   `services/auto_fix_service.py::mark_failed`, called by
   `_log_planner_failure`.
   `services/process_monitor.py`: mark the run `planner_only`; after the final sync and before the #2494
   stopped-run return, call `discard_failed_plan` for a `--stop-after-planning`
   run that exited non-zero or was stopped.
   `services/agent_kubejob.py::_on_kubejob_build_failed`: pass `failed=reason`.
   `services/agent_queue.py`: pass `failed="the planner could not be started"`.
   `routes/execution.py::start_task`, `routes/plan_approval.py`,
   `routes/auto_fix.py::start_auto_fix_one`: 502 for `PlannerFailedError`.
   `services/auto_fix_service.py::start_auto_fix`: queue item `failed`, re-raise.
   Tests: add `tests/test_delegation_planner_failure.py` (kept in
   `/tmp/claude-1000/s/816111508701/scratchpad/wave4/aif2555-tests/`). Backend
   tests in `tests/test_plan_review_gate_snapshot.py`; a real-monitor test in
   `test_approve_delegated.py` with the two stop tests; assert the `failed`
   argument in
   `test_queue_start_status.py`. Give planner stubs `returncode=0`,
   `running_tasks={}` and a plan with a subtask (`_planner_writes` in
   `test_unreadable_control.py`). Turn round the three Job tests that expect a
   post after a failure; the in-flight post test starts from a finished Job with
   a plan. `continue_delegation` stubs take `**_kw`; `_RefusingAgentService` in
   `test_build_backend_503.py` gets `running_tasks = {}`. Drop the old "timeout still
   posts" test. Add the route test (502 on `start` and `approve-plan`).
   Verify: the new tests fail on `dev` and pass after.
   Deps: none
   Traps: run tests with a temporary HOME; `tests` with `-n` needs
   `--ignore=tests/test_kubejob_build_ownership.py` (random ids)
   Skills: none
2. `CHANGELOG.md`: entry under Unreleased, Fixed, above "A merged pull request
   no longer marks a task done" (lower down, so it applies beside #2495).
   `docs/docs/concepts/delegation.md`: a paragraph under Status flow on a failed
   planner and the queued planner; rewrite the sentence that says a failed Job
   posts what was written.
   Verify: `git diff` shows both.
   Deps: 1
   Traps: none
   Skills: none

## Tests

- `pytest tests/test_delegation_planner_failure.py
  tests/test_delegation_v1b.py tests/test_delegation_v1_gaps.py
  tests/test_kubejob_delegation.py tests/test_auto_fix_pull_on_poll.py
  apps/web-server/tests/test_approve_delegated.py
  apps/web-server/tests/test_delegation_queue.py
  apps/web-server/tests/test_pause_copilot_guard.py
  apps/web-server/tests/test_scan_pause_delegation.py
  apps/web-server/tests/test_queue_start_status.py
  apps/web-server/tests/test_unreadable_control.py
  tests/test_plan_review_gate_snapshot.py
  tests/test_cli_build_push_on_exit.py tests/test_build_backend_503.py
  tests/test_stop_detached_process.py tests/test_watcher_fixer_worktree.py`
- `ruff check` and `ruff format --check` on the changed Python files.

## Rollback

Revert the merge commit. No data or schema change.

## Deviations
- Two tests failed once each in CI on a busy machine: `tests/test_stop_detached_process.py` now waits up to 2 s for a killed child, `tests/test_worktree_actions_ask_fixer.py` accepts asyncio's exit code 255 for an already reaped process.
- `PlannerFailedError` has a `reason`, so answers show no exception text (`plan_approval.py`, `execution.py`, `auto_fix.py`).

## Evidence

- 1 red: `pytest tests/test_delegation_planner_failure.py` with the new test on dev's code → 22 failed, 1 passed
- 1: `pytest tests/test_delegation_planner_failure.py` → 23 passed
- 1: `pytest` on the tests/ files that name delegat, correction, handback, process_monitor, auto_fix or spec_creation → 1074 passed
- 1: `pytest apps/web-server/tests` → 3000 passed, 1 skipped
- 1: `python scripts/cq_ratchet.py` with ruff and mypy → 0 regressed
- 2: CHANGELOG.md
- 2: docs/docs/concepts/delegation.md
- O1: `pytest tests/test_delegation_planner_failure.py` → 23 passed; test_kubejob_delegation.py passed in the run above
- O2: `pytest tests/test_delegation_planner_failure.py` → 23 passed; test_approve_delegated.py passed in the web-server run
- O3: `pytest tests/test_delegation_planner_failure.py` → 23 passed
- O4: `pytest tests/test_delegation_planner_failure.py` → 23 passed; test_approve_delegated.py passed in the web-server run

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] stopped local planner can post, or leave its partial plan => fixed (apps/web-server/server/services/delegation_runner.py, agent_service.py, process_monitor.py)
- agy-plan r1 F2 [blocker] stopped Kubernetes planning Job keeps its partial plan => fixed (apps/web-server/server/services/agent_service.py, delegation_runner.py)
- agy-plan r1 F3 failed planning Job leaves Auto-Fix item in planning => fixed (apps/web-server/server/services/delegation_runner.py, auto_fix_service.py)
- agy-plan r1 F4 no test for the group and setsid kill; the new test showed an orphan in the group surviving => fixed (tests/test_delegation_planner_failure.py, apps/web-server/server/services/delegation_runner.py)
- agy-plan r1 F5 discard_failed_plan can raise despite "Never raises" => fixed (apps/web-server/server/services/delegation_runner.py)
- agy-diff r1: 2 findings
- agy-diff r1 F1 [blocker] a review note was committed at the repository root => fixed (removed again)
- agy-diff r1 F2 the changelog entry is at the top of the list, not where step 2 puts it => rejected: the place was only chosen to avoid a conflict with #2495, which has merged
