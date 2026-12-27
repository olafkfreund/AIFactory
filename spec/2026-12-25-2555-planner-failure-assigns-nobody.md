---
status: approved
issue: 2555
intent: intent/2026-12-25-2555-planner-failure-assigns-nobody.md
---

# Spec: a planner that failed assigns no agent

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

Mostly `services/delegation_runner.py`, plus the callers that must say why.

- **The backend says it failed.** With `--stop-after-planning`, a planner session
  that ends in `error` returns `planner_failed` and `run.py` exits 1. Before,
  the next loop turn reported "Plan created" and exited 0. After a rate-limit
  wait the planner runs again (before, it was also reported as done).
- **A failed plan is set aside.** `discard_failed_plan` copies it to
  `implementation_plan.failed.json` and empties `phases`, in the spec folder and
  the task worktree. The process monitor does this for a planner-only run that
  exits non-zero or is stopped by the user, before any retry and before the
  #2494 stopped-run return. A failed Job does the same.
- **Stop.** `stop_task` sets the plan aside itself, before it drops the run (the
  monitor may be slower than the next Start): for a local run the monitor marked
  `planner_only`, and on Kubernetes when a planning Job was pending
  (`drop_delegation` returns its spec folder), after the Job is deleted. A
  stopped planner that exits 0 still fails.
- **Proof of a plan.** `_delegate` posts only when the plan in the control
  plane's spec folder has at least one subtask. The check comes after the pause
  check, so a planner that stopped to ask stays a pause (409).
- **A running planner's plan is not a plan.** The monitor copies the worktree
  plan back every few seconds. A second call shares the first call's planner run
  (`_planning`). While a planning Job is out, or another local run of the task
  is live (a planner the build queue started), it answers `planning`.
- **Local planner.** `_wait_for_planner` (ported from TFactory's `_run_planner`)
  waits for the process and then, at most 60 s, for the monitor. A retry the
  monitor starts is the run that is judged. On timeout it sets `attempt` to 2,
  then kills any `setsid` child and the whole process group, by group id: the
  leader may be reaped by then. Timeout or non-zero exit fails. A start
  that returns no process means the planner is queued: hand nothing over.
- **Planning Job.** `continue_delegation` takes `failed`. The failed-Job handler
  (also the time limit and a vanished Job) and the queue drain pass it; then
  nothing is posted.
- **What the user sees.** One `PlannerFailedError`. Task log "Not delegated:
  <reason>. Nothing was posted or assigned.", planning phase `failed`, board as
  today (`park_and_announce`). `/start`, `/approve-plan` and the Auto-Fix start
  answer 502. The Auto-Fix queue item becomes `failed` with `error`, also when
  a planning Job fails or is stopped later (`mark_failed`).

## Alternatives rejected

- TFactory's `status.json` `planned`: AIFactory writes no such state. Setting the
  failed plan aside does the job of TFactory's `_forget_planned`.
- TFactory's `human_review`/`errors` status: AIFactory parks a failed delegation
  in Backlog since #2399, so Start works. Keep that.
- Judging the run by the plan alone, with no backend change: a session that
  fails after writing subtasks still passes.

## Risks

- This reverses #2422's "a failed Job posts like a failed local planner". Three
  tests that fixed that behaviour are turned round.
- A Kubernetes Job whose plan upload fails is now refused instead of posted
  without a plan. Start runs the planner again.
- A retry that starts and ends within one 0.1 s poll would be missed and the
  delegation refused. A real model run takes longer. Refusal is the safe side.
- A process that left the group and lost its parent before the timeout is not
  found (the known limit of `kill_descendants`).
- A Job's plan upload already running when the Job is stopped could land after
  the plan was set aside. The log stream is cancelled and the Job deleted first.
- Not covered: the web server dies while a local planner runs. Nothing then sets
  its partial plan aside, and the next Start posts it.
- Not changed: a plan with subtasks that no failed run left needs no planner
  (#2399).
- Not changed: a queued planner stays queued, runs when a slot frees, and is not
  followed up. Start after it has run posts its plan. A second `/start` while it
  is queued answers `queued`.

## Verification

- O1, O2: `tests/test_delegation_planner_failure.py`,
  `tests/test_kubejob_delegation.py`, the route test in
  `apps/web-server/tests/test_approve_delegated.py`, the backend tests in
  `tests/test_plan_review_gate_snapshot.py`.
- O3: the same new file (copy-back after exit, monitor retry, second click) and
  the existing delegation tests.
- O4: `test_a_failed_planners_plan_is_not_reused` (real monitor) and the Job test
  in the new file.
