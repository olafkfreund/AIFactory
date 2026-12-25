---
status: approved
issue: 2501
intent: intent/2026-12-25-2501-stale-sweep-liveness.md
---

# Spec: liveness and real activity for the stale sweep (#2501)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

In `apps/web-server/server/routes/stale.py`:

- Liveness: a quiet task is dropped from the result when
  `AgentService.is_running_anywhere(task_id)` or
  `AgentService.fixer_works(task_id)` is true. Both exist. They cover this
  replica's processes, the durable `running` row and the fixer claim, and both
  answer true when the store cannot be read. This runs for the report and for
  the reap.
- Copilot needs no check: `run_delegation` ends by parking an `in_progress`
  task in `backlog`, which the sweep never reaps.
- The reap asks again just before each cancel. The ids of quiet tasks left
  alone are logged.
- Activity: the sweep's own `updated_at` is the newest mtime of the spec folder,
  everything in it, and the worktree's copy of that folder. `spec_to_task` is
  not changed, so the board keeps its order and badges.
- `sweep` becomes `async`, because the store reads are async and the database
  engine belongs to the server's event loop. The folder walk and the status
  write stay in worker threads. `stale_reaper.sweep_once` becomes `async` too.
- `stale_reaper.main` (a separate process) exits 1 without sweeping when
  `DATABASE_URL` is unset: it cannot see the web server's processes.

No route signature or description changes, so `openapi.yaml` is unchanged. No
guide describes this sweep; `CHANGELOG.md` records the change.

## Alternatives rejected

- `_kubejob_liveness` (a missing row is "unknown"): without a store it answers
  "absent" only after `is_running`, and with a store it would keep every orphan
  that has no row forever, which the sweep exists to clear.
- A heartbeat column or file: new state for something two reads already answer.
- Changing `updated_at` in `spec_to_task`: moves board order and costs a folder
  walk on every task list.
- Walking the whole worktree: large, and the liveness reads already cover a
  quiet build.
- Keeping a task whose auto-fix queue item is `delegated` or `in_review`: a
  delegated task is already parked, and an `in_review` item stays after a later
  local Start, so it would hide a dead build for good.
- Mapping `cancelled` to another column: the board has five columns.

## Risks

- Spec creation writes no job row, and on the subprocess backend neither does
  the build it chains into (`spec_runner` execs `run.py`). On another replica,
  and for the `stale_reaper` command even in the same pod, they are protected
  only by their file writes: one silent for the whole threshold can be
  cancelled. A job row for that path is a possible follow-up.
- A dead owner's `running` row keeps the task out of the report until the
  orphan-row reaper fails the row (#1705, #671). Outside Kubernetes a row from
  another hostname is never failed, so the sweep leaves that task alone.
- A manual Copilot dispatch writes no status, so a task left `in_progress` by
  it can still be cancelled after the threshold, as before.
- Liveness is not a lock. The second read narrows the gap to the status write
  itself; the task must also have been quiet for the whole threshold.
- `python -m server.services.stale_reaper` with `DATABASE_URL` unset now exits 1.
  The chart runs the sweep in-process, so it is not affected.

## Verification

- O1: tests with a task in `running_tasks`, a `running` row, a fixer claim
  and a start during the sweep.
- O2: test with a store that raises; test of the command without a store.
- O3: tests with an in-place rewrite and with a worktree write.
- O4: tests with a dead, quiet task, with and without an `in_review` queue item.
