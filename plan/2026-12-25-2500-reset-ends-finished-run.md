---
status: approved
issue: 2500
spec: spec/2026-12-25-2500-reset-ends-finished-run.md
tiers:
  1: "heavy — concurrency: a delete on the job table all replicas share, ordered against admit"
  2: "light — changelog and lifecycle guide"
reviewers:
  - agy   # plan review
  - agy   # diff review
files:
  - intent/2026-12-25-2500-reset-ends-finished-run.md
  - spec/2026-12-25-2500-reset-ends-finished-run.md
  - plan/2026-12-25-2500-reset-ends-finished-run.md
  - apps/web-server/server/services/job_state_store.py
  - apps/web-server/server/services/agent_queue.py
  - apps/web-server/server/routes/task_service.py
  - apps/web-server/server/routes/tasks.py
  - apps/web-server/server/routes/execution.py
  - tests/test_reset_ends_finished_run.py
  - tests/test_kanban_corrupt_plan_write.py
  - apps/web-server/tests/test_approve_delegated.py
  - apps/web-server/tests/test_queue_start_status.py
  - apps/web-server/tests/test_scan_pause_delegation.py
  - apps/web-server/tests/test_unreadable_control.py
  - docs/docs/task-lifecycle.md
  - CHANGELOG.md
dependencies: []
---

# Plan: a move to Backlog stays after a reload (#2500)

## Summary

The task list reads a finished job row over a task the files call Backlog
(`_overlay_lifecycle`, `routes/task_service.py`), so Recover, a board move and a
status edit are undone on reload.

One rule: **a move to Backlog ends the finished run.** The route removes the
task's `done` or `failed` job row. With no row, the list shows what is on disk.

- The delete is one conditional statement, so a `queued` or `running` row is
  never removed, also if a drain or a Start changes it at the same moment.
- It takes the admission advisory lock first. `admit` reads a finished row
  without a row lock and then updates it; a delete in between would make the
  Start fail with `StaleDataError`.
- `mark_terminal` and `set_worker_ref` read the row without that lock, so they
  now read it `FOR UPDATE`. A delete then waits for them, or they find no row
  and do nothing, as they do for a missing row today.
- It runs after every refusal of the route and before the route writes the task
  files. If it fails, the request answers 503 "Could not update the build
  record; try again". A queued task may already have left the queue by then.
- The next Start creates a new row (`admit` handles an absent row).
- No new column, state, setting or table. The overlay is not changed.

Rejected:

- Read side: skip the overlay when `task_control.json` says `backlog`. A
  Kubernetes Start writes no control status, so a later run would be hidden.
- Read side: compare `updatedAt` of the control file with `updated_at` of the
  row. It compares clocks of two writers, and a late terminal write after the
  reset brings the errors back.
- A new lifecycle state such as `recovered`: the states come from the shared
  job-state contract.

Accepted:

- The stored result, error, usage and attempt count of that finished run are
  dropped. A restart already overwrites result and error today. Task ids are not
  reused (`get_next_spec_id` keeps a counter), so delete needs no change.
- The Kubernetes Job log of that run is no longer shown: the log view finds the
  Job through the row (`routes/tasks_logs.py`, `_job_log_entries`). The guide
  says to read it first.
- With no row the abandoned-task reaper reads `unknown` and does not reap. A
  task moved to Backlog and then set to In Progress on the board without a Start
  stays there, as a never-built task does today.

Known limits:

- A row still `running` (a dead build, recovered with `force`) is kept, and the
  card follows it. When the reaper marks it `failed`, one more Recover removes
  it.
- A forced Recover of a live in-pod build keeps the `running` row too. The
  ending process then records `failed` or `done`, so one more Recover is needed.
  This is as today.
- A row can read `done` while a `/start` build is still dispatching its Job;
  `set_worker_ref` then sets it back to `running` (#1628). A move to Backlog in
  that window removes the row, and the Job then has none, so reconcile and the
  reaper do not see it. From the code, not reproduced.
- A task already stuck before the upgrade needs one more Recover or move.
- Stop (#2494) is not part of this.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a move to Backlog stays, on every replica | `test_reset_to_backlog_survives_a_refresh` | pre-merge |
| O2 an unmoved or refused task keeps its errors | `test_a_failure_nobody_reset_still_shows_errors`, `test_a_refused_move_keeps_the_finished_row` | pre-merge |
| O3 store off behaves as before | `test_store_off_still_resets` | pre-merge |
| O4 a live row is safe and a Start is not broken | `test_a_live_row_is_never_removed` (running and queued), the later `admit` in `test_reset_to_backlog_survives_a_refresh`, `test_reset_elsewhere_keeps_the_finished_row`, `test_the_delete_takes_the_admission_lock`, `test_a_late_writer_locks_the_row` | pre-merge |
| O5 a store failure answers 503 | `test_store_failure_changes_nothing` | pre-merge |

## Steps

1. The fix, with `tests/test_reset_ends_finished_run.py` (new; it reuses the
   fixtures of `test_status_edit_queued.py` and `test_stop_queued_task.py`).
   Write the test first and see it fail.
   - `services/job_state_store.py`, beside `is_running`:
     `remove_finished(job_id) -> bool`, a `delete(JobState)` where `job_id`
     matches and `lifecycle_state in ("done", "failed")`, `returning` the id,
     in one transaction. Same shape as `remove_queued`, but first
     `await self._maybe_advisory_lock(session)`. Its local model import carries
     `# noqa: PLC0415, TID252`, so `scripts/cq_ratchet.py` does not regress.
   - Same file, `mark_terminal` and `set_worker_ref`: the
     `session.get(JobState, job_id)` gets `with_for_update=True`, as
     `mark_running` has.
   - `services/agent_queue.py`, beside `remove_queued`:
     `remove_finished_run(task_id)`, which calls it only when
     `self._store_enabled`. A store failure raises.
   - `routes/task_service.py`, above `keeps_queued_place`:
     `drop_finished_run(task_id, new_status, service=None)`. Returns at once
     unless `new_status == "backlog"`. Any exception becomes
     `HTTPException(503, "Could not update the build record; try again")`
     with a logged warning.
   - `routes/tasks.py`, `update_task_status`: call it right after the
     `keeps_queued_place` early return, before `plan["status"]` is written.
   - `routes/tasks.py`, `update_task`: call it in an `else:` of
     `if await keeps_queued_place(...)`.
   - `routes/execution.py`, `recover_task`: call
     `drop_finished_run(task_id, map_backend_status_to_frontend(target),
     agent_service)` right after `refuse_while_fixing`. The second argument is
     the mapped status, not the raw `target`: `targetStatus` is free text, and
     `planning` or `cancelled` show as Backlog too.
   - Five test fakes need the new method: the `idle` `MagicMock` in
     `test_scan_pause_delegation.py` (`remove_finished_run=AsyncMock()`),
     `_dispatch_service` in `test_unreadable_control.py` and the service in
     `test_approve_delegated.py` (`remove_finished_run=AsyncMock()`), and the
     `SimpleNamespace` in `test_recover_does_not_say_queued_for_a_drained_build`
     of `test_queue_start_status.py` (`remove_finished_run=no`). Also add
     `"remove_finished_run"` to the names in `_empty_build_queue` of
     `tests/test_kanban_corrupt_plan_write.py`.
   → verify by the commands under Tests
   Deps: none
   Traps: do not remove the row inside `keeps_queued_place`: in Recover it runs
   before the running and fixer refusals. Tests use a SQLite store, never a real
   database.
   Skills: none
2. `CHANGELOG.md`, `[Unreleased]`, `### Fixed`, first entry: "A task moved back
   to Backlog (Recover, a board move or a status edit) now stays there. With the
   durable job store on, the next list read the finished run's record and put the
   task back in Human Review, with errors or as completed. That record is now
   removed by the move; if it cannot be, the request answers 503; try again. A
   task already stuck this way needs one more Recover or move after the upgrade.
   The finished run's Kubernetes Job log is no longer shown after the move
   (#2500)." `docs/docs/task-lifecycle.md`, section 1: add the bullet that says
   the same, and to read the Job log before the move, after the queued-build
   bullet. No OpenAPI change: no route,
   field or model changes.
   → verify by reading the diff
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

None.

## Tests

- `pytest tests/test_reset_ends_finished_run.py` → 24 passed (on the old code:
  16 failed, 8 passed).
- `pytest` over the test files that use recover, the status routes, the overlay
  or `JobStateStore` → all pass.
- `pytest apps/web-server/tests -q -o asyncio_mode=auto` (as CI runs it) → no
  failures.
- `ruff check` and `ruff format --check` on the changed Python files.
- `scripts/cq_ratchet.py` (ruff and mypy), as `cq-ratchet.yml` runs it, against
  `origin/dev` → no regressed file.

## Rollback

Revert the commit. No stored data needs repair; a removed row is written again by
the next Start.

## Deviations

## Evidence

- 1 red: `pytest` on the new tests on dev → 16 failed, 8 passed
- 1: `pytest` on the new tests → 24 passed
- 1: `pytest --asyncio-mode=auto -n 4 tests` in apps/web-server → 2855 passed
- 1: `pytest` on the related root tests → 967 passed, 4 skipped
- 2: CHANGELOG.md
- O1: `pytest` on the new tests → passed within the 24
- O2: `pytest` on the new tests → passed within the 24
- O3: `pytest` on the new tests → passed within the 24
- O4: `pytest` on the new tests → passed within the 24
- O5: `pytest` on the new tests → passed within the 24

## Review triage

- agy-plan r1: 2 findings
- agy-plan r1 F1 no test for a kept queued row or a later admit => fixed (tests/test_reset_ends_finished_run.py: test_a_live_row_is_never_removed[running|queued], and the later admit at the end of test_reset_to_backlog_survives_a_refresh; plan Done when O4 and spec Verification O4 name them)
- agy-plan r1 F2 step 1 wording could pass the raw target => fixed (plan/2026-12-25-2500-reset-ends-finished-run.md step 1 writes drop_finished_run(task_id, map_backend_status_to_frontend(target), agent_service); the code already did this)
- agy-diff r1: 0 findings
