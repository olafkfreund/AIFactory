---
status: draft
issue: 2476
spec: spec/2026-12-23-2476-queued-start-status.md
tiers:
  1: "heavy - concurrency between admission, two drains and the card status"
  2: "heavy - ordering of the Start answer against status events"
  3: "light - one changelog entry"
reviewers:
  - agy (plan)
  - agy (diff)
files:
  - intent/2026-12-23-2476-queued-start-status.md
  - spec/2026-12-23-2476-queued-start-status.md
  - plan/2026-12-23-2476-queued-start-status.md
  - apps/web-server/server/services/agent_queue.py
  - apps/web-server/server/services/agent_service.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/tests/test_queue_start_status.py
  - apps/frontend-web/src/stores/task-store.ts
  - apps/frontend-web/src/stores/task-store.queued.test.ts
  - CHANGELOG.md
dependencies: []
---

# Plan: a queued build says on its card whether it started (#2476)

Decided by the manager on the owner's pre-approval of 2026-12-23:

- A failed queued start stores and announces `human_review` with review reason
  `errors` and the sentence "The queued build could not be started. Press Start
  to try again." No exception text.
- A delegated planner that fails to start in the durable queue goes to
  `backlog`, also when it failed before the card was marked;
  `continue_delegation` runs as before.
- A started queued build stores `in_progress`.
- A stored status is replaced only while it reads `queued`. One exception: a
  drain whose spawn failed also replaces `in_progress`, because the re-check
  may have stored it while the spawn was still running. A refused TFactory
  spec goes to Backlog (#2474).
- Recover with auto-restart, when parked, answers and announces the status a
  drain has already stored instead of `queued`.
- The server looks again after marking `queued`. The page ignores a late
  `queued` answer. No lock change, no new event type, no new start path.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A failed queued start shows on the card, memory and durable queue | `test_failed_start_shows_on_the_card`, `test_failed_planner_goes_to_backlog`, `test_spawn_fails_after_the_recheck`, `test_planner_that_failed_before_the_mark`, `test_refused_tfactory_spec_goes_to_backlog` | pre-merge |
| O2 A card does not end on Queued for a started or failed build | `test_drain_that_beats_the_queued_mark`, `test_memory_drain_during_the_queued_event`, `test_a_stale_running_row_does_not_undo_a_shown_failure`, `test_recover_does_not_say_queued_for_a_drained_build`, `task-store.queued.test.ts` | pre-merge |
| O3 The stored status after a reload matches | `test_start_is_stored` and the stored-status assertions | pre-merge |

## Steps

1. `apps/web-server/server/services/agent_queue.py`, with new
   `apps/web-server/tests/test_queue_start_status.py`:
   - Add `_START_FAILED`, `_UNSTARTED = ("queued", "in_progress")` and
     `_settle_queued(task_id, project_path, spec_id, status, review_reason=None,
     review_detail=None, replaces=("queued",)) -> bool`: write with
     `updated_by="web_server"` only if the control status is in `replaces`; log
     and return False on any error.
   - Add `QueueMixin._show_started` (settle `in_progress`, always announce
     `in_progress`) and `_show_start_failed(..., planning=False,
     replaces=("queued",))`: do nothing if the task is in `running_tasks`;
     treat a spec that `coder_allowed` refuses like planning; planning: settle
     `backlog`; else settle `human_review` / `errors`; announce only if
     settled.
   - `_announce(task_id, status, *reason)` passes the reason to
     `emit_task_status`.
   - `_mark_task_queued(..., planning=False)`, after announcing `queued`: if
     the task is in `running_tasks`, `_show_started`; elif the store is on, read
     `get_state` (ignore a read failure): `running` → settle `in_progress` and
     announce it only if the card then reads `in_progress`; `failed` →
     `_show_start_failed(..., planning)`.
   - `_drain_queue`: `_show_started` replaces the announce;
     `_show_start_failed(..., replaces=_UNSTARTED)` after the drop log.
   - `_drain_queue_durable`: the same; on failure call it after
     `mark_terminal` and before `continue_delegation`, with
     `planning=spawn_args.stop_after_planning`.
   - `services/agent_service.py`, `_start_task_execution_durable`: pass
     `planning=stop_after_planning` to `_mark_task_queued`.
   - `routes/execution.py`, `recover_task`, parked branch: read the control
     status; if it is `in_progress` or `human_review`, use it as
     `reset_status`.
   Verify by `pytest tests/test_queue_start_status.py`.
   Deps: none
   Traps: run tests with a temporary HOME; async tests need
   `pytest.mark.asyncio`; `_show_start_failed` must never start anything.
   Skills: none
2. `apps/frontend-web/src/stores/task-store.ts`, `startTask`, with new
   `apps/frontend-web/src/stores/task-store.queued.test.ts`: subscribe with
   `window.API.onTaskStatusChange?.` just before `window.API.startTask`, keep
   the last status for this task, apply the answer `queued` only when that is
   undefined or `queued`, and unsubscribe in `finally`. Subscribe after the
   status PATCH, not before. Leave `updateExecutionProgress` alone. The test
   also checks that another task's event is ignored.
   Verify by `vitest run src/stores/task-store.queued.test.ts`.
   Deps: none
   Traps: some tests mock `window.API` without `onTaskStatusChange`.
   Skills: none
3. `CHANGELOG.md`, `[Unreleased]` / `Fixed`: one entry for the three points.
   Verify by reading the diff.
   Deps: 1 2
   Traps: none
   Skills: none

## Tests

- `cd apps/web-server && pytest -o asyncio_mode=auto tests` passes. The new
  file also passes with
  `DATABASE_URL=postgresql+asyncpg://nobody@127.0.0.1:1/none`.
- In `apps/frontend-web`: `vitest run` and `tsc --noEmit` pass.
- `ruff check` and `ruff format --check` pass on the changed Python files.

## Rollback

Revert the commit. No data or schema change.

## Deviations

None yet.

## Evidence

## Review triage
