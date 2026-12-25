---
status: approved
issue: 2501
author: olafkfreund
---

# Intent: the stale sweep must not cancel a live task (#2501)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Problem

The stale-task sweep judges a task by the modified time of its spec folder.
Rewriting a file in place does not move that time, and a build in a worktree
writes to another folder. The sweep never asks whether anything is working on
the task. So a live build older than four hours can be listed as orphaned. With
`dry_run=false` it is marked `cancelled` while it keeps running, and the board
shows it under backlog. Confirmed by test on `dev` (d0d1580c).

## Proposed outcome

- **O1.** A task that a build or a fixer works on, here or on another replica that records it in the job store, is neither listed nor cancelled. Work with no job row is seen from elsewhere only through its file writes.
- **O2.** When liveness cannot be read, no task is cancelled.
- **O3.** A recent write to any file of the task, in its spec folder or its worktree copy, counts as activity.
- **O4.** A dead, quiet task is still listed and cancelled.

## Affected users and systems

Operators of `/api/maintenance/stale-tasks`, the in-process stale reaper (off by
default) and `python -m server.services.stale_reaper`.

## Constraints

No new setting, table, service or dependency. Board order and badges, which use
the task's `updated_at`, do not change. `cancelled` keeps showing as backlog.

## Open questions

None. Settled: `cancelled` stays mapped to backlog, because the board has five
columns and drops a card with any other status.
