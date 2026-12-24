---
status: draft
issue: 2442
intent: intent/2026-12-24-2442-status-edit-dequeues.md
---

# Spec: status edits take a queued task out of the queue (#2442)

## Design

Two helpers in `server/routes/tasks.py`.

`leave_queue_unless_in_progress(task_id, new_status)`: for any status other
than `in_progress` it calls `AgentService.remove_queued` (#2434). A failure
becomes 503. When something was removed it calls `drop_delegation`. It is
called after the checks that can refuse and before the first write, by:

- the three status writers (`PATCH .../status`, `PUT`/`PATCH`, `recover`);
- `merge_worktree`, once, before the PR merge and the local merge;
- `reject_plan`;
- `start_task`, when it holds an unapproved task for plan review.

`keep_queued(task_id, project_path, spec_id, new_status)`: after an
`in_progress` write, if the task is queued and not running, it writes `queued`
again. So a queued task's status stays `queued`: the board shows no stuck card
and the stale reaper, which never reaps `queued`, leaves it alone. `recover`
then skips its auto-restart. A `recover` restart that parks at the cap also
ends as `queued`, not `in_progress`.

`start_task` turns the "already queued" `ValueError` (raised by both the memory
queue and the store) into the normal `queued` answer.

## Alternatives rejected

- Have the drain read the control status before a start: two drains to change,
  and the queue entry would stay and block a later Start with "already queued".
- Do it inside `task_control.write_control`: synchronous, and also used by the
  queue and the build itself.
- Refuse the move with 409: the person would have to Stop first; the issue asks
  for the dequeue.
- Leave `in_progress` on a queued card and teach the reaper about the queue: the
  sweep is synchronous and the card would still read as stuck.
- Ask `is_queued_anywhere` at the top of `start_task`: needs a new call on every
  Start and changes many test fakes.

## Risks

- The drain may promote the task just before the removal. Then it is already
  running and the edit behaves as for any running task today.
- With the job store down, every board move except to `in_progress` answers 503,
  also for tasks that were never queued. So do merge and reject. Delete and
  Archive already do this.
- A merge that is refused after the removal (GitHub refuses, merge conflict, no
  worktree) leaves the task out of the queue, in Backlog. Removing later would
  let the build start during the merge.
- If the board's Start fails on a queued task for another reason, the board
  patches the old column back (`backlog`), which takes the task out.
- From the board, dragging a queued card to Backlog sends nothing, because the
  card is already drawn there. Stop takes it out.
- Recover with `autoRestart` to `backlog` queues the task again at the end.
- `start_task` matches the text "already queued". A reworded error would bring
  back the 500; a test fails then.
- Not covered, read from code only: approve-plan on a task that is already
  queued writes `in_progress` and keeps the entry. It is not a status edit.

## Verification

- O1: `test_moving_a_queued_card_dequeues_it` (3 routes, memory and store),
  `test_other_columns_dequeue_too`, `test_merge_dequeues` (PR and local path,
  also the delegation), `test_rejecting_the_plan_dequeues`,
  `test_start_that_needs_review_dequeues`.
- O2: `test_in_progress_keeps_the_place_and_stays_queued`,
  `test_recover_restart_at_the_cap_reads_as_queued`,
  `test_start_on_a_queued_task_says_queued`.
- O3: `test_unreadable_queue_refuses_the_edit`.
- O4: `test_refused_done_keeps_the_place`.
