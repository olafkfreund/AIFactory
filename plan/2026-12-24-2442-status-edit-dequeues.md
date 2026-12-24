---
status: draft
issue: 2442
spec: spec/2026-12-24-2442-status-edit-dequeues.md
tiers:
  1: "heavy — concurrency between a status edit and the queue drain"
  2: "standard — Start on a queued task, with a regression test"
  3: "light — changelog and lifecycle guide"
reviewers:
  - agy   # plan review
  - agy   # diff review
files:
  - intent/2026-12-24-2442-status-edit-dequeues.md
  - spec/2026-12-24-2442-status-edit-dequeues.md
  - plan/2026-12-24-2442-status-edit-dequeues.md
  - apps/web-server/server/routes/tasks.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/routes/worktree_merge.py
  - apps/web-server/server/routes/plan_approval.py
  - tests/test_status_edit_queued.py
  - apps/web-server/tests/test_approve_delegated.py   # fake service
  - apps/web-server/tests/test_pause_copilot_guard.py   # fake service
  - apps/web-server/tests/test_scan_pause_delegation.py   # fake service
  - apps/web-server/tests/test_unreadable_control.py   # fake service
  - apps/web-server/tests/test_keep_local_work.py   # fake service
  - apps/web-server/tests/test_merge_paused_guard.py   # fake service
  - docs/docs/task-lifecycle.md
  - CHANGELOG.md
dependencies: []
---

# Plan: a queued card moved to another column leaves the queue (#2442)

**Needs #2434 merged into `dev` first.** This plan uses its `remove_queued`
and `is_queued_anywhere`. Line numbers are from the #2434
branch at `75d51ffa`. Decisions were decided by the manager on the owner's
pre-approval of 2026-12-23.

A queued card shows in Backlog. Editing its status writes the plan and control
status but leaves the queue entry, so the build still starts. Rule: a status
edit to anything but `in_progress`, a merge, a plan rejection and a hold for
plan review take the task out of the queue. A queued task's status stays
`queued`.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 An edit to any column but In Progress, a merge, a rejection and a review hold dequeue | test_moving_a_queued_card_dequeues_it, test_other_columns_dequeue_too, test_merge_dequeues, test_rejecting_the_plan_dequeues, test_start_that_needs_review_dequeues | pre-merge |
| O2 In Progress and Start keep the place, status stays queued | test_in_progress_keeps_the_place_and_stays_queued, test_recover_restart_at_the_cap_reads_as_queued, test_start_on_a_queued_task_says_queued | pre-merge |
| O3 Unreadable queue gives 503 and no write | test_unreadable_queue_refuses_the_edit | pre-merge |
| O4 A refused edit keeps the place | test_refused_done_keeps_the_place | pre-merge |

## Steps

1. Status writers dequeue. First add `tests/test_status_edit_queued.py` and see
   it fail. It reuses the fixtures of `tests/test_stop_queued_task.py` and also
   patches `execution.load_projects`.
   - `server/routes/tasks.py`, before `@router.patch("/{task_id}/status")`
     (line 411): add `async leave_queue_unless_in_progress(task_id, new_status)`.
     Return at once for `in_progress`. Import `get_agent_service` and
     `drop_delegation` locally. `removed = await
     get_agent_service().remove_queued(task_id)`; on any exception log a warning
     and raise 503 "Could not check the build queue; the status was not
     changed". If `removed`, call `drop_delegation(task_id)`.
   - Same file, `update_task_status`: call it with
     `f"{project_id}:{spec_id}"` just before `plan["status"] = update.status`
     (line 472), after the plan-read and `done` checks.
   - Same file, `update_task`: the same call inside `if update.status:`, just
     before its `plan["status"] = update.status` (line 597).
   - `server/routes/execution.py` `recover_task`: just before
     `plan["status"] = reset_status` (line 1260), import the helper locally from
     `server.routes.tasks` and call it with `task_id` and `reset_status`.
   - Same file, next to the first helper: `keep_queued(task_id, project_path,
     spec_id, new_status) -> bool`. Only for `in_progress`: if
     `is_queued_anywhere` (ask first) and not `is_running_anywhere`, call
     `_mark_task_queued` and return True. Log and return False on an error.
     Call it after `write_control` in both `tasks.py` writers.
   - `recover_task`: after its `write_control`, if `keep_queued(...)`, set
     `reset_status, auto_restart = "queued", False`. In the auto-restart, set
     `reset_status = "queued" if proc is None else "in_progress"`.
   - `server/routes/worktree_merge.py` `merge_worktree`: after the second
     `require_unpaused` (line 2056), before `merge_pull_request`, call the
     leave helper with `"done"`.
   - `server/routes/plan_approval.py` `reject_plan`: after
     `task_control.read_control(spec_dir)`, before `ReviewState.load`, call it
     with `"rejected"`.
   - `start_task`: first line of `if require_review:`, call it with
     `"human_review"`.
   - Fake services need `remove_queued=AsyncMock(return_value=False)`:
     `test_approve_delegated.py` `_post`, `test_pause_copilot_guard.py` `_run`,
     `test_scan_pause_delegation.py` `_approve`, `test_unreadable_control.py`
     `_dispatch_service` and `test_board_move_with_a_non_object_plan` (which
     would otherwise use the real singleton and depend on test order).
   - `test_keep_local_work.py` and `test_merge_paused_guard.py` call the merge
     route: add an autouse fixture that stubs `agent_service.get_agent_service`
     the same way. With the real singleton they pass alone and answer 503 in a
     full-directory run.
   → verify by `pytest tests/test_status_edit_queued.py tests/test_stop_queued_task.py`
   and `pytest apps/web-server/tests`
   Deps: none
   Traps: call the leave helper before the first write and after the refusals;
   `remove_queued` itself writes `backlog`, so the route's write must follow it.
   `keep_queued` goes after the write.
   Skills: none
2. `server/routes/execution.py` `start_task`: add `_queued_response(task_id)`
   next to `_durably_queued` (line 383) with today's "queued" dict, use it for
   `proc is None` (line 955), and in the `except Exception` around
   `start_task_execution` return it when
   `isinstance(e, ValueError) and "already queued" in str(e)`.
   → verify by `pytest tests/test_status_edit_queued.py -k start_on`
   Deps: 1
   Traps: keep the `BuildBackendUnavailableError, HTTPException` re-raise first.
   Skills: none
3. `CHANGELOG.md` `[Unreleased]` → `### Fixed`: one entry naming the routes,
   merge, reject, the 503 and the Start answer (#2442).
   `docs/docs/task-lifecycle.md`, after the "surfaced to the portal Kanban"
   bullet (line 27): what takes a queued build out, that In Progress keeps it,
   and that from the board Stop is the way (a drag to Backlog sends nothing).
   `openapi.yaml` does not change (no route or docstring changes).
   → verify by reading the diff
   Deps: 1, 2
   Traps: none
   Skills: none

## Tests

Run with a temporary `HOME`. `pytest tests/test_status_edit_queued.py`: all 29
pass. Also the `tests/` files for stop, start, recover, merge, kanban, kubejob,
job state, MCP and audit, and the whole `apps/web-server/tests` directory,
compared with the same run without the change. `ruff check` and
`ruff format --check` on the changed files. `graphify update .` after the code.

## Rollback

Revert the commit. No data or schema change.

## Deviations

None yet.

## Evidence

## Review triage
