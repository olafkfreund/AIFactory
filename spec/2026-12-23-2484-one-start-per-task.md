---
status: approved
issue: 2484
intent: intent/2026-12-23-2484-one-start-per-task.md
---

# Spec: one task must not be able to start twice

Decided by the manager on the owner's pre-approval of 2026-12-23. This covers
every decision below.

## Design

**Stop the process, then fail.** In `_spawn_task_execution`
(`services/agent_service.py`) every step between `running_tasks[task_id] = proc`
and the spawn of the monitor tasks is guarded. On any exception, cancellation
included, the process group gets SIGTERM. After at most 5 s the group always
gets SIGKILL, by its id (the launched pid): a child that ignores SIGTERM can
outlive a leader that asyncio has already reaped, and signalling through the
leader then does nothing. Each wait on the pipes is bounded, so the cleanup takes
10 s at most, also under the admission lock. Then the task is removed from `running_tasks`, its pooled credential returned and the
exception raised again. All callers (direct start, both drains, Recover,
auto-continue) are fixed in this one place, and their existing failure handling
becomes correct:

- the durable row is marked terminal only when nothing runs;
- `_show_start_failed` (#2476) no longer returns early for a queued build, so
  its card settles;
- a direct Start still answers 500 and writes no `in_progress`, as for any
  other failed start.

The first progress event moves after the phase status writes, so a start that
fails there announces no "planning" that never ends.

**Check again under the lock.** `start_task_execution` repeats the queued check,
and adds a running check, inside `_admission_lock` in the memory path. The
errors are the ones the service raises today.

**Start route.** When `start_task_execution` raises `ValueError` and the task is
queued, `POST .../start` returns `_queued_response`, the same answer as for a
task that was queued before the request. If the task is running instead, it
raises the same 409 "Task is already running" that a later Start gets. This also
covers the durable queue, where the second request answers 500 today.

## Alternatives rejected

- Keep the row running and attach the monitor. The monitor needs the log
  writers that may be what failed. The caller would get an error for a build
  that runs, and its card would not say so.
- Move the fallible steps before the process is launched. It works today, but a
  later step added after the launch would reopen the gap, and a failed launch
  would leave a "planning active" log behind.
- Reuse `stop_task`. It records "stopped by user", writes `failed` to the plan
  and marks the row, which would break the #2476 card rules.
- One lock around the whole Start. A larger change with no further gain.

## Risks

- A start that used to leave a working but unwatched build now fails. That is
  intended.
- A child that left the process group is not killed. The bounded wait stops it
  from blocking the cleanup. A build that has run for milliseconds has none.
- `stop_task` signals the group through the leader and waits without a bound
  after SIGKILL, so it has the same weakness. Not changed here.
- A durable start that is cancelled still leaves its row `running`, as today.
- A direct Start that is cancelled during its first progress event has already
  written the planning phase as active in `task_logs.json`. A card without a
  stored status can then read In Progress until it is started or moved again.
- Spec creation also registers its process before it attaches the monitor, with
  one progress event in between. Not changed here.

## Verification

- O1: `test_failed_start_leaves_no_process` (direct, drain, memory) with a real
  `sleep` process, a cancelled start included, and
  `test_failed_start_cleanup_is_bounded_and_kills_the_group` (a leader or child
  that ignores SIGTERM, with and without the pipes, and an escaped child).
- O2: `test_two_starts_at_once_take_one_place` (queued, running).
- O3: `test_start_route_answers_the_second_start` (queued, running).
