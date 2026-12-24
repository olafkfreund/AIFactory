---
status: approved
issue: 2442
intent: intent/2026-12-24-2442-status-edit-dequeues.md
---

# Spec: status edits take a queued task out of the queue (#2442)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

One helper in `server/routes/task_service.py` (not `tasks.py`, which imports
the sub-routers that call it):
`keeps_queued_place(task_id, new_status, service=None) -> bool`.

- `in_progress` or `queued`: ask `is_queued_anywhere(task_id, strict=True)`.
  True means the task is queued. The caller then writes no status and answers
  with the queued state. No write, so nothing can land on a build that the
  drain starts a moment later.
- Any other status: `remove_queued` (#2434). If something was removed, call
  `drop_delegation`. Return False.
- A failed read or removal becomes 503 "nothing was changed".

`strict` is new on `AgentService.is_queued_anywhere`. Without it a store error
reads as queued, which Stop needs. With it the error is raised.

Callers, each after the refusals it can check first and before the first write:

| Caller | Status passed | When it answers True |
|---|---|---|
| `PATCH .../status` | the new status | returns the task, writes no status |
| `PUT`/`PATCH /api/tasks/{id}` | the new status | saves title and the rest, writes no status |
| `recover` | `targetStatus` or `backlog` | answers `newStatus: queued` |
| `start_task` | `in_progress` | answers `status: queued` |
| `merge_worktree` | `done` | not possible |
| `reject_plan` | `rejected` | not possible |
| `dispatch_task_to_copilot` | `copilot_running` | not possible |
| `approve_plan` | `in_progress` | records the approval, answers `status: queued` |
| `answer_question`, approval rejected | `human_review` | not possible |

- `start_task` asks once, after the approval check and before the first write.
  So it covers every path below: no plan yet, delegation, plan review.
- `recover` asks before `_refuse_recovery_while_running`. A drain that wins the
  race makes the removal fail, and the running check then answers 409.
- A `recover` restart that parks at the cap ends as `queued`. It no longer
  writes `in_progress` over the queue's own `queued`.
- `update_task` checks the plan and `done` before it writes `spec.md`.
- `approve_plan` asks after its permission and pause checks and before any
  write. It covers `auto_restart` true and false, delegated or not: no plan or
  control status, no start, no delegation.
- It still records the approval (`ReviewState` and `record_plan_approval`). A
  queued task has usually passed it, but not always: the review setting can be
  switched on after queueing, and Auto-Fix queues without `--force`. The build's
  pre-flight then needs the record.
- A rejected approval question leaves the queue before the answer is saved.

## Every other writer of a task's status

| Writer | Can it meet a queued task? What happens |
|---|---|
| `stop`, delete, archive | Yes. Dequeue since #2434. |
| merge, including `approval.approved` | Yes. Leaves the queue first. |
| MCP start, recover, approve, reject, answer, apply-correction | Yes. They call the routes above. |
| Answers that do not reject | Yes. They write `in_progress` only over `human_review`, so not over `queued`. The delivery starts the task, which answers `queued`. |
| `close_approval_rejection`, `_restore_pause` | No status over `queued`: one clears a reason, the other needs a `plan_review` reason, which queueing clears. |
| `apply-correction` (route, MCP, automatic) | Yes. Writes no task status. See Risks. |
| Auto-Fix run again for the same issue | Yes. Writes no status over `queued`. See Risks. |
| Create, create-and-run, from-plan, from-issue | No. New task, or nothing is started for an existing one. |
| Stale reaper | No. `backlog` and `queued` are not reaped. |
| Merger sweep | No. Writes only over `human_review`. |
| Process monitor, Job reconcile, completion, delegation park, plan-status updates | They report the unit that just ran. A second entry is refused while it runs. See Risks. |
| Agent tools (`update_qa_status`, `update_subtask_status`) | They write the plan only. The control status `queued` wins. |

## Alternatives rejected

- Write `queued` again after an `in_progress` edit (the first draft): it could
  overwrite a build that had just started, and a failed queue read made it mark
  a task that was never queued.
- Have the drain read the control status before a start: two drains to change,
  and the queue entry would stay.
- Do it inside `task_control.write_control`: synchronous, and also used by the
  queue and the build.
- Refuse the move with 409: the person would have to Stop first; the issue asks
  for the dequeue.
- Turn the "already queued" error of `start_task` into a `queued` answer: it
  misses the spec creation and delegation paths.

## Risks

- The drain may start the task just before the removal. It is then running, and
  the edit behaves as for any running task today. `recover` refuses it.
- `apply-correction` on a queued task runs the fixer in the worktree while the
  build waits. The card does not move. It is not a status change, so a dequeue
  would be a new rule; not changed.
- Auto-Fix on a queued task: the build path swallows "already queued" and
  answers `started`. The delegation path hands the issue to Copilot while the
  local build stays queued. The card stays queued, but two agents would work.
  Not changed: it needs its own decision on which one wins.
- A restart queued between a build's exit and its late status write can get
  that write over `queued`. Closing it needs a compare-and-write in each monitor
  writer; not a one-line call.
- Two approvals at once: the second can queue the task between the first one's
  check and its start. Same size of window, not changed.
- From-issue and from-plan send an `in_progress` live event when their own start
  parks at the cap. Disk says `queued`. Older behaviour, not changed.
- With the job store down, the routes above and Start answer 503, also for tasks
  that were never queued. Start and Recover answered 409 there before.
- A refusal after the removal leaves the card in Backlog, out of the queue. The
  person sees the error and presses Start again:
  - merge: GitHub refuses, stale verification, conflict, no worktree, unreadable
    merge drivers, a pause written meanwhile;
  - question rejection: the answer is refused (already answered);
  - dispatch: the GitHub call fails (502, or the `fallback` answer);
  - recover: 409 when the store fails right after the removal; an auto-restart
    that fails answers 200 with `autoRestartError`;
  - any route: the control file is damaged in between (409) or a file write
    fails (500).
- A queued task that reads as queued is shown as `pending`, in Backlog.
- From the board, dragging a queued card to Backlog sends nothing. Stop takes it
  out. (Read from the code in the first draft.)
- Start on a queued task keeps the options of the first Start. A review setting
  switched on after queueing does not hold the queued build.

## Verification

All in `tests/test_status_edit_queued.py`, 73 tests.

- O1: `test_moving_a_queued_card_dequeues_it`, `test_other_columns_dequeue_too`,
  `test_merge_dequeues`, `test_rejecting_the_plan_dequeues`,
  `test_dispatch_to_copilot_dequeues`, `test_edit_on_another_replica_dequeues`,
  `test_a_failed_dispatch_leaves_the_card_in_backlog`.
- O2: `test_in_progress_keeps_the_place_and_stays_queued`,
  `test_recover_to_queued_keeps_the_place`,
  `test_recover_restart_at_the_cap_reads_as_queued`,
  `test_start_on_a_queued_task_says_queued`,
  `test_in_progress_never_writes_over_a_drained_build`.
- O3: `test_unreadable_queue_refuses_the_edit` (patch, put, recover, reject,
  merge, dispatch), `test_an_unreadable_queue_writes_nothing_for_in_progress`,
  `test_start_with_an_unreadable_queue_writes_nothing`.
- O4: `test_refused_done_keeps_the_place`.
- O5: `test_recover_while_the_drain_is_starting_it_is_refused` (one replica),
  `test_recover_while_another_replica_drains_it_is_refused` (two services on
  one job store).
- O6: `test_approving_a_queued_task_keeps_it_queued` (`auto_restart` true and
  false, delegated and not, memory queue and job store),
  `test_approval_a_queued_task_waits_for_is_recorded`,
  `test_approving_with_an_unreadable_queue_writes_nothing`.
- Questions: `test_rejecting_an_approval_question_dequeues`,
  `test_approving_an_approval_question_keeps_the_place`,
  `test_a_refused_decision_on_a_factual_question_keeps_the_place`.
- Imports: `test_each_sub_router_imports_on_its_own`, a fresh interpreter for
  each module.
