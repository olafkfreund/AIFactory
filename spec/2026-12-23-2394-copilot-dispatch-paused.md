---
status: approved
issue: 2394
intent: intent/2026-12-23-2394-copilot-dispatch-paused.md
---

# Spec: a paused task is not handed to GitHub Copilot

## What the code does with review-before-coding

- `/start` on an unapproved task with `requireReviewBeforeCoding` writes
  `plan_review` and returns before the delegation branch
  (`routes/execution.py`, about lines 800-880). No planner runs.
- `approve-plan` records `planApproved`, but clears `reviewReason` only inside
  `if plan_file.exists():` (`routes/plan_approval.py:146-182`). With no plan
  file the reason stays `plan_review`. Today `/start` then delegates. With a
  pause check alone it would answer 409 for ever.
- A delegation planning run returns before the coder's plan-review gate
  (`agents/coder.py`, `if stop_after_planning`), so it does not end in
  `plan_review` by itself.
- After a planner exit the process monitor writes `plan_review` only when
  `review_state.json` says not approved (`services/process_monitor.py:431-482`).
  Approve-plan marks it approved. Its other exit writes are not a pause. So an
  approved delegated task is not refused by its own planning run. Read in the
  code; the tests fake the agent service, so the monitor does not run.

So the answer is: yes, the guard alone would strand a delegated task whose plan
was approved while it had no plan file. Design point 4 removes that.

## Design

1. Dispatch route: call `require_unpaused(spec_dir)` right after
   `require_approval_clear`. Nothing is awaited before `service.dispatch`.
2. Delegation runner: one helper, `_require_not_paused`. It calls
   `require_unpaused`, then refuses on a question the agent has written but the
   monitor has not yet recorded (`local_pause_claimed` and `confirm_local`, the
   same test the monitor uses). It runs at entry (in place of `read_control`),
   after the planner wait, and directly before `assign_to_user`.
   Exception (O6): answer delivery restarts the task through `/start` while the
   control state still says `needs_input`, and clears it only after the start
   succeeds. So the helper lets `needs_input` pass while
   `question_answers.answers_resuming` is true: a claimed, undelivered answer
   and no question that still blocks. A new question blocks again at the next
   check. Delivery also counts the result `delegated` as started, so the pause
   is cleared (today it does not).
3. Auto-Fix: for a delegated task, call `require_unpaused` before the queue item
   is recorded.
4. Approve-plan: move the control write out of the plan-file block, so an
   approval always clears the reason.

Why the second test in the helper: the agent writes the claim into the source
spec folder before it exits. The monitor writes the control state only after its
own wait and a file sync, so the runner usually wakes first. `confirm_local`
needs an open question of this attempt, so an old claim left in the plan file
does not block.

## Alternatives rejected

- Guard inside `CopilotDispatchService` or `assign_to_user`: they know nothing
  about specs.
- Let the guard pass `plan_review` when `planApproved` is set: it treats a stale
  value as normal in one caller. Clearing it at the source is one block.
- Refuse delegation whenever there is no planner process to wait for: it would
  stop all delegation on the kubejob backend.
- Pass a "resuming" flag through `/start`: it changes the route's signature and
  would not help a manual Start after a failed delivery.
- Clear the pause before `/start`: a failed start would lose the pause.
- Return a result from the runner instead of raising: callers would mark the
  task `delegated`.

### A second question on a resumed task

The resumed planner may ask again. The run then stops with 409 after the planner
has already used the first answer. That answer must count as delivered: left
claimed, it would block the answer to the second question. The two checks after
the planner therefore raise `PausedAfterPlanningError`, and answer delivery
treats it as started. A question file that cannot be read keeps the pause (409).

## Risks

- A task approved before this change with no plan file still says
  `plan_review`. Approving it again clears it.
- A task approved only through `review_state.json` (CLI) while the control state
  says `plan_review` is now refused. Approving in the portal clears it.
- An Auto-Fix run refused mid-way leaves its queue item at `planning`. A later
  resume goes through `/start`, which does not update the queue, so the PR
  tracker (it follows only `delegated` items) does not track Copilot's PR.
  Needs its own issue.
- While an answer delivery is pending, a manual Start also passes
  `needs_input`. Every question is answered at that point.

## Known faults, not changed here (each needs its own issue)

Read in the code, not reproduced.

- Kubejob backend or queued build: `start_task_execution` returns `None`, and
  delegation comments and assigns without waiting for the planner.
- The coder honours `stop_after_planning` only when it planned in the same run.
  Delegating a spec that already has subtasks starts local coding until the
  300 s timeout kills it.
- Approving a delegated task's plan with auto-restart starts a local build. The
  portal's Approve button sends `auto_restart: true`
  (`PlanReviewSection.tsx`), so from the portal it is not delegated.
- A delegation planning run that exits with pending subtasks is auto-continued
  by the process monitor, without `stop_after_planning`: a local build.
- Auto-Fix delegates a new task that requires review without any approval.

## Verification

All in `apps/web-server/tests/test_pause_copilot_guard.py`, with a fake GitHub.

- O1: `test_route_refuses_a_paused_task` (three reasons); unreadable state is
  covered by `test_unreadable_control.py`.
- O2: `test_delegation_does_not_plan_a_paused_task`,
  `test_auto_fix_records_no_admission_for_a_paused_spec`.
- O3: `test_delegation_stops_when_the_planner_pauses`,
  `test_delegation_stops_on_a_question_the_monitor_has_not_recorded`,
  `test_delegation_stops_when_paused_during_the_comment`.
- O4: `test_an_approved_task_is_delegated` (with and without a plan file).
- O6: `test_an_answer_resumes_a_delegated_task` (real `/start`; with and
  without a new question).
- O5: `test_route_dispatches_an_unpaused_task`,
  `test_delegation_ignores_a_stale_claim`, the existing delegation tests.
