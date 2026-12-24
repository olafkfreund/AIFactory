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
  - apps/web-server/server/services/agent_queue.py
  - tests/test_status_edit_queued.py
  - apps/web-server/tests/test_approve_delegated.py
  - apps/web-server/tests/test_delegation_queue.py
  - apps/web-server/tests/test_keep_local_work.py
  - apps/web-server/tests/test_merge_paused_guard.py
  - apps/web-server/tests/test_pause_copilot_guard.py
  - apps/web-server/tests/test_plan_approval_resume.py
  - apps/web-server/tests/test_question_guards.py
  - apps/web-server/tests/test_scan_pause_delegation.py
  - apps/web-server/tests/test_unreadable_control.py
  - tests/test_build_backend_503.py
  - tests/test_is_running_anywhere.py
  - tests/test_kubejob_build_ownership.py
  - tests/test_recover_refuses_live_build.py
  - docs/docs/task-lifecycle.md
  - CHANGELOG.md
dependencies: []
---

# Plan: a queued card moved to another column leaves the queue (#2442)

#2434 is merged into `dev`. This plan uses its `remove_queued` and
`is_queued_anywhere`. Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

A queued card shows in Backlog. Editing its status writes the plan and control
status but leaves the queue entry. Neither drain reads the status, so the build
still starts.

## Proposed outcome

No card sits outside the queued state while its build can still start by itself.

## Design

- An edit to `in_progress` or `queued`, and Start, on a queued task write no
  status and answer with the queued state. The queue read is strict: 503, never
  a guess.
- Every other status change takes the task out of the queue first.
- Recover takes it out first and checks for a running build second.
- Writing `queued` back was dropped: it could land on a build that had just
  started.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Other columns, merge, reject and Copilot dequeue | test_moving_a_queued_card_dequeues_it, test_other_columns_dequeue_too, test_merge_dequeues, test_rejecting_the_plan_dequeues, test_dispatch_to_copilot_dequeues, test_edit_on_another_replica_dequeues | pre-merge |
| O2 In Progress, queued and Start keep the place and write no status | test_in_progress_keeps_the_place_and_stays_queued, test_recover_to_queued_keeps_the_place, test_recover_restart_at_the_cap_reads_as_queued, test_start_on_a_queued_task_says_queued | pre-merge |
| O3 Unreadable queue gives 503 and writes nothing | test_unreadable_queue_refuses_the_edit, test_an_unreadable_queue_writes_nothing_for_in_progress, test_start_with_an_unreadable_queue_writes_nothing | pre-merge |
| O4 A refused edit keeps the place | test_refused_done_keeps_the_place | pre-merge |
| O5 Recover never resets a build the drain just started | test_recover_while_the_drain_is_starting_it_is_refused, test_recover_while_another_replica_drains_it_is_refused | pre-merge |

## Steps

1. Status changes settle the queue. First add `tests/test_status_edit_queued.py`
   and see it fail. It reuses the fixtures of `tests/test_stop_queued_task.py`.
   It also patches `load_projects` in `execution`, `plan_approval`,
   `task_service` and `worktree_merge`.
   - `services/agent_queue.py` `is_queued_anywhere`: add `strict: bool = False`.
     On a store read error, `if strict: raise`.
   - `routes/tasks.py`, above `@router.patch("/{task_id}/status")`: add
     `async keeps_queued_place(task_id, new_status, service=None) -> bool`.
     Default the service to `get_agent_service()` (local import). For
     `in_progress` and `queued` return
     `is_queued_anywhere(task_id, strict=True)`. Otherwise call `remove_queued`
     and, if it removed something, `drop_delegation`. Any read or removal error:
     log a warning and raise 503 "Could not check the build queue; nothing was
     changed". Import `Any`.
   - `update_task_status`: after the plan-read and `done` checks, if the helper
     is True, `return spec_to_task(project_id, spec_dir)`.
   - `update_task`: move the plan sync, the unreadable-plan refusal, the `done`
     check and the helper call above the `spec.md` write. Keep
     `new_status = update.status`; set it to None when the helper is True. Write
     plan and control only `if new_status`.
   - `routes/execution.py`: import the helper with the other `.tasks` names.
     Pass `get_agent_service()` or `agent_service`, so tests that patch this
     module stay off the real service.
   - `recover_task`, before `_refuse_recovery_while_running`: call the helper
     with `request.targetStatus or "backlog"`. If True, return success with
     `newStatus: "queued"`, `autoRestarted: false`.
   - `recover_task` auto-restart: keep the result of `start_task_execution`. If
     it is None, set `reset_status = "queued"` and write nothing.
   - `dispatch_task_to_copilot`: after the approval, pause and repository
     checks, before `drop_delegation`, call it with `"copilot_running"`.
   - `worktree_merge.py` `merge_worktree`: after the second `require_unpaused`,
     before `merge_pull_request`, call it with `"done"`.
   - `plan_approval.py` `reject_plan`: after `task_control.read_control`, before
     `ReviewState.load`, call it with `"rejected"`.
   - Fake services need the new calls. `remove_queued=AsyncMock(return_value=False)`
     or `is_queued_anywhere=AsyncMock(return_value=False)`, as each route asks,
     in the nine `apps/web-server/tests` files and in `tests/`
     `test_build_backend_503.py`, `test_is_running_anywhere.py`,
     `test_recover_refuses_live_build.py`. The two merge test files get an
     autouse stub of `agent_service.get_agent_service`.
   - `tests/test_kubejob_build_ownership.py`
     `test_start_refuses_when_store_read_fails`: the answer is now 503, not 409.
   red: `HOME=$(mktemp -d) pytest tests/test_status_edit_queued.py` — 50 of 54 fail before the code.
   → verify by `pytest tests/test_status_edit_queued.py tests/test_stop_queued_task.py`
   (74 pass) and `pytest -o asyncio_mode=auto apps/web-server/tests`
   Deps: none
   Traps: the helper comes after the refusals and before the first write.
   `remove_queued` itself writes `backlog`, so the route's write must follow it.
   Recover: helper first, running check second.
   Skills: none
2. `routes/execution.py` `start_task`: add `_queued_response(task_id)` next to
   `_durably_queued` with today's `queued` answer, and use it where `proc` is
   None. Right after `require_approval_clear(spec_dir)`, if
   `keeps_queued_place(task_id, "in_progress", get_agent_service())`, return it.
   red: `HOME=$(mktemp -d) pytest tests/test_status_edit_queued.py -k "start_on or start_with"` — 9 fail before the code.
   → verify by the same command
   Deps: 1
   Traps: ask before the TFactory routing, spec creation and delegation blocks.
   Skills: none
3. `CHANGELOG.md` `[Unreleased]` → `### Fixed`: one entry (#2442).
   `docs/docs/task-lifecycle.md`, after the "surfaced to the portal Kanban"
   bullet: what takes a queued build out, what keeps it, the 503 and Stop.
   `openapi.yaml` does not change.
   → verify by reading the diff
   Deps: 1, 2
   Traps: none
   Skills: none

## Tests

Run with a temporary `HOME`.

- `tests/test_status_edit_queued.py`: 54 pass. On the old code 50 fail. The four
  that pass there are `test_refused_done_keeps_the_place[_patch]` and the three
  `test_in_progress_never_writes_over_a_drained_build`, which guard against
  writing `queued` back.
- The related `tests/` files (start, stop, recover, merge, kubejob, job state,
  MCP, audit) with the new file: 841 pass, 16 skipped.
- `apps/web-server/tests` with `-o asyncio_mode=auto`: 2666 pass, 1 skipped,
  with and without the change. Without that option the async tests fail.
- `ruff check` and `ruff format --check` on the changed files.
  `graphify update .` after the code.

## Rollback

Revert the commit. No data or schema change.

## Deviations

None yet.

## Evidence

Trial run on a copy of `dev`: the counts above. Removing any one guard alone
(each caller, the recover order, the `queued` result of a parked restart, the
strict flag, the 503, `in_progress`, `queued`, `drop_delegation`, the order of
checks in both writers) makes at least one test fail.

## Review triage

- agy-plan r1: 8 findings
- agy-plan r1 F1 [blocker] HIGH [execution.py:1221-1260], [plan/2026-12-24-2442-status-edit-dequeues.md:62-64]: In `recover_task`, calling `leave_queue_unless_in_progress` at line 1260 puts it afte => fixed (445640ec97)
- agy-plan r1 F2 [blocker] HIGH [plan/2026-12-24-2442-status-edit-dequeues.md:65-72], [agent_queue.py:64-112], [agent_kubejob.py:1244-1261]: `keep_queued` has two concurrency/error bugs on `in_prog => fixed (445640ec97)
- agy-plan r1 F3 MEDIUM [execution.py:1895-2025]: `POST /api/tasks/{task_id}/dispatch-to-copilot` (`dispatch_task_to_copilot`) hands the task to GitHub Copilot, calls `drop_delegation(tas => fixed (445640ec97)
- agy-plan r1 F4 MEDIUM [execution.py:592-730,895-930], [delegation_runner.py:276-281], [plan/2026-12-24-2442-status-edit-dequeues.md:93-99]: Step 2 only converts `"already queued"` aroun => fixed (445640ec97)
- agy-plan r1 F5 MEDIUM [plan/2026-12-24-2442-status-edit-dequeues.md:41-48,111-116], [spec/2026-12-24-2442-status-edit-dequeues.md:65-76]: Verification gaps in the plan: => fixed (445640ec97)
- agy-plan r1 F6 LOW [test_unreadable_control.py:258], [test_scan_pause_delegation.py:185], [plan/2026-12-24-2442-status-edit-dequeues.md:54-64,80-86]: Because `leave_queue_unless_in_prog => fixed (445640ec97)
- agy-plan r1 F7 LOW [tasks.py:556-597], [execution.py:763,1239]: Partial non-status writes happen before the 503 queue check: `update_task` writes `spec.md` (line 578) before `if update. => fixed (445640ec97)
- agy-plan r1 F8 LOW [plan/2026-12-24-2442-status-edit-dequeues.md:65]: Bullet 5 says "Same file, next to the first helper: `keep_queued(...)`" directly after bullet 4 (`execution.py`), w => fixed (445640ec97)
