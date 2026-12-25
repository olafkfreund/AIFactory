---
status: approved
issue: 2500
intent: intent/2026-12-25-2500-reset-ends-finished-run.md
---

# Spec: a move to Backlog ends the finished run (#2500)

## Design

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

The delete is `JobStateStore.remove_finished`
(`services/job_state_store.py`), reached through
`AgentService.remove_finished_run` and `drop_finished_run`
(`routes/task_service.py`). Callers: `update_task_status` and `update_task`
(`routes/tasks.py`) and `recover_task` (`routes/execution.py`). Recover's
`targetStatus` is free text, so it passes the status the board will show
(`map_backend_status_to_frontend`): `planning` or `cancelled` show as Backlog
too.

## Alternatives rejected

- Read side: skip the overlay when `task_control.json` says `backlog`. A
  Kubernetes Start writes no control status, so a later run would be hidden.
- Read side: compare `updatedAt` of the control file with `updated_at` of the
  row. It compares clocks of two writers, and a late terminal write after the
  reset brings the errors back.
- A new lifecycle state such as `recovered`: the states come from the shared
  job-state contract.

## Risks

This is a delete on the job table that all replicas share, so it is concurrency
work (tier heavy). The lock is a no-op on SQLite, so tests can only show that it
is taken, not that Postgres serialises the two.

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

## Verification

All in `tests/test_reset_ends_finished_run.py` unless named.

- O1: `test_reset_to_backlog_survives_a_refresh`
- O2: `test_a_failure_nobody_reset_still_shows_errors`,
  `test_a_refused_move_keeps_the_finished_row`,
  `apps/web-server/tests/test_overlay_durable_status.py`
- O3: `test_store_off_still_resets`
- O4: `test_a_live_row_is_never_removed` (running and queued), the later
  `admit` in `test_reset_to_backlog_survives_a_refresh`,
  `test_reset_elsewhere_keeps_the_finished_row`,
  `test_the_delete_takes_the_admission_lock`, `test_a_late_writer_locks_the_row`
- O5: `test_store_failure_changes_nothing`
