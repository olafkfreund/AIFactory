---
status: approved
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
  - apps/web-server/server/services/job_state_store.py
  - apps/web-server/tests/test_unreadable_control.py
  - tests/test_status_edit_queued.py
  - apps/web-server/tests/test_queue_start_status.py
  - apps/frontend-web/src/stores/task-store.ts
  - apps/frontend-web/src/stores/task-store.queued.test.ts
  - CHANGELOG.md
dependencies: []
---

# Plan: a queued build says on its card whether it started (#2476)

Decided by the manager on the owner's pre-approval of 2026-12-23:

- Store `queued` before any drain can see the parked build: under the
  admission lock for the memory queue, inside the admission transaction
  (`admit(..., on_park=...)`) for the durable queue. No look-again, no repair.
- After the commit, announce what the card reads, with its `reviewReason`.
- A started queued build stores `in_progress`.
- A failed queued start stores and announces `human_review`, review reason
  `errors`, and "The queued build could not be started. Press Start to try
  again." No exception text.
- A delegated planner or a TFactory spec (#2474) that fails to start goes to
  `backlog`. Its durable row is `stuck`, so a reload keeps Backlog.
- A drain replaces only `queued`; a failed start also replaces `in_progress`.
- Recover with auto-restart, when parked, answers and announces the stored
  status and reason.
- The page does not apply a late `queued` answer, for Start and for Recover,
  through one shared helper.
- Rare windows that heal on the next event or reload stay open. The spec lists
  them under Risks.
- No lock change, no new event type, no new start path, no second start.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A failed queued start shows on the card, memory and durable | `test_failed_start_shows_on_the_card`, `test_failed_planner_goes_to_backlog`, `test_failure_keeps_a_status_the_start_already_set`, `test_failure_replaces_an_in_progress_stored_during_the_spawn`, `test_refused_tfactory_spec_goes_to_backlog`, `test_a_task_that_runs_is_not_shown_as_failed` | pre-merge |
| O2 A card does not end on Queued for a started or failed build | `test_queued_is_stored_before_a_drain_can_see_the_row`, `test_memory_queue_stores_queued_before_the_entry`, `test_another_replica_drains_right_after_admission`, `test_a_granted_slot_is_not_stored_as_queued`, `test_unreadable_control_admits_nothing`, `test_recover_does_not_say_queued_for_a_drained_build`, `task-store.queued.test.ts` | pre-merge |
| O3 The card after a reload matches | `test_start_is_stored`, `test_reload_keeps_backlog` and the stored-status assertions | pre-merge |

## Steps

1. Server.
   - `services/job_state_store.py`, `admit`: add `on_park`. Call it for a
     queued row after the row is added or reset, inside `session.begin()`, with
     `asyncio.to_thread`.
   - `services/agent_queue.py`: add `_store_queued` (write `queued`, clear the
     reason; every error comes out, so nothing is parked),
     `_settle_queued` (write only if the stored status is in `replaces`; never
     raises), `_only_left_queue` (planner, or `coder_allowed` refuses),
     `_show_started`, `_show_start_failed(..., to_backlog)` (nothing if the
     task runs; replaces `queued` and `in_progress`), `_announce` with a
     reason.
   - `_mark_task_queued` now only reads the card and announces its status and
     reason.
   - Both drains call `_show_started` after a start and `_show_start_failed`
     after a failure. The durable drain marks the row `stuck` when
     `_only_left_queue`, else `failed`, before it writes the card and before
     `continue_delegation`.
   - `services/agent_service.py`: memory path calls `_store_queued` before the
     append, inside the lock, and drops the un-park code. Durable path passes
     `on_park` to `admit` and drops `remove_queued` on unreadable control.
   - `routes/execution.py`, `recover_task`, parked branch: take status and
     reason from the control file when its status is no longer the one Recover
     wrote; otherwise answer `queued` as today (also for a Kubernetes Job).
   - Tests: new `apps/web-server/tests/test_queue_start_status.py`; update
     `tests/test_unreadable_control.py` (web-server) and
     `tests/test_status_edit_queued.py` (repository root).
   red: `cd apps/web-server && pytest -o asyncio_mode=auto tests/test_queue_start_status.py`
   (on dev: 17 of 21 fail).
   Verify by the same command: 21 pass.
   Deps: none
   Traps: temporary HOME; `_show_start_failed` must never start anything; the
   file write in `on_park` must stay before the commit.
   Skills: none
2. Page: `apps/frontend-web/src/stores/task-store.ts`, with new
   `task-store.queued.test.ts`. Add `watchStatus(taskId, task)`: it keeps the
   last `task:status` for this task and says whether the answer `queued` is
   outdated. `startTask` subscribes after the status PATCH, just before
   `startTask` of the API. `recoverStuckTask` subscribes before its request
   and passes the `reviewReason` of the answer on.
   Both unsubscribe in `finally`.
   red: `cd apps/frontend-web && npx vitest run src/stores/task-store.queued.test.ts`
   (on dev: 6 of 7 fail).
   Verify by the same command: 7 pass; and `npx tsc --noEmit`.
   Deps: none
   Traps: some tests mock `window.API` without `onTaskStatusChange`.
   Skills: none
3. `CHANGELOG.md`, `[Unreleased]` / `Fixed`: one entry.
   Verify by reading the diff.
   Deps: 1 2
   Traps: none
   Skills: none

## Tests

- `cd apps/web-server && pytest -o asyncio_mode=auto tests` and
  `pytest tests` at the root: no failure that dev does not have. Also with
  `DATABASE_URL=postgresql+asyncpg://nobody@127.0.0.1:1/none`.
- In `apps/frontend-web`: `vitest run` and `tsc --noEmit` pass.
- `ruff check` and `ruff format --check` pass on the changed Python files.

## Rollback

Revert the commit. No data or schema change. Rows already marked `stuck` are
terminal and need nothing.

## Deviations

- `apps/frontend-web/src/shared/types/task.ts` is changed as well: the answer of
  Recover now carries `reviewReason`, without which the page would clear the
  reason it had just received (second plan review, F5).
- `test_unreadable_control_admits_nothing` is now
  `test_a_card_that_cannot_be_written_admits_nothing` and covers a failed write
  too (F4).

- Known limit found in the code review: a second tab that sets the card to In
  Progress in the instant between the file write and the commit leaves a parked
  build that reads In Progress until its turn comes.

## Evidence

- 1 red: `pytest --asyncio-mode=auto tests/test_queue_start_status.py` in apps/web-server with the code of dev → 19 failed, 3 passed
- 1: 1310fd40
- 1: `pytest --asyncio-mode=auto tests` in apps/web-server → 2823 passed, 1 skipped
- 1: `pytest` over the files in tests/ about the queue, admission, recover and start → 1341 passed, 4 skipped
- 1: the same files and tests/audit with an unreachable DATABASE_URL: `pytest` → 1420 passed, 4 skipped, 2 failed (test_security_event_coverage: order-dependent, the same two fail on dev in a large run)
- 2 red: `npx vitest run src/stores/task-store.queued.test.ts` with the code of dev → 7 failed, 1 passed
- 2: 1310fd40
- 2: `npx vitest run` → 519 passed, 6 skipped
- 2: `npx tsc --noEmit -p .` and `npm run lint` → 0 errors
- 3: CHANGELOG.md
- O1: `pytest --asyncio-mode=auto tests/test_queue_start_status.py` → 22 passed
- O2: `pytest --asyncio-mode=auto tests/test_queue_start_status.py` → 22 passed
- O3: `pytest --asyncio-mode=auto tests/test_queue_start_status.py` → 22 passed

## Review triage

- agy-plan r1: 6 findings
- agy-plan r1 F1 [blocker] a reload shows a refused spec or planner as failed => fixed (bde60328)
- agy-plan r1 F2 [blocker] Recover applies a late queued answer over a newer status => fixed (bde60328)
- agy-plan r1 F3 [blocker] marking queued after the admission can overwrite a newer status => fixed (bde60328)
- agy-plan r1 F4 Recover announces Human Review without its reason => fixed (bde60328)
- agy-plan r1 F5 the look-again step can leave In Progress for a build that never started => fixed (bde60328)
- agy-plan r1 F6 the outcome table leaves out a test => fixed (bde60328)
- agy-plan r2: 6 findings
- agy-plan r2 F1 [blocker] Recover would answer Backlog for a running Kubernetes Job => fixed (apps/web-server/server/routes/execution.py)
- agy-plan r2 F2 [blocker] a row is marked terminal although the process was registered => rejected: dev does the same and this change does not touch it; filed as AIFactory#2484
- agy-plan r2 F3 the file write in the transaction stops the event loop => fixed (apps/web-server/server/services/job_state_store.py)
- agy-plan r2 F4 a failed file write parks a build that reads In Progress, and a rollback clears a stored detail => fixed (apps/web-server/server/services/agent_queue.py)
- agy-plan r2 F5 the page drops the review reason of a Recover answer => fixed (apps/frontend-web/src/stores/task-store.ts)
- agy-plan r2 F6 two Starts at once can park a task twice in memory => rejected: dev does the same and this change does not touch it; filed as AIFactory#2484
- agy-diff r1: 2 findings
- agy-diff r1 F1 a second tab can write In Progress between the file write and the commit => rejected: a very short window that ends when the build starts or fails; written down under Deviations
- agy-diff r1 F2 Recover to In Progress with a restart may answer Queued for a build that already started => rejected: the page never sends both a target status and a restart; dev answers the same
