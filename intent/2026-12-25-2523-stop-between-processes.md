---
status: approved
issue: 2523
author: olafkfreund
---

# Intent: Stop also works between two processes of a task

## Problem

Three gaps are left after #2494 and #2514. All three were reproduced with
fake processes on `dev` plus those two changes.

1. A Stop mark is stored under the task id, not the run. When a stopped
   run's monitor is still busy, the next run's monitor can find that mark,
   skip its own clean-up, and leave the task "already running".
2. After spec creation, and between two coding sessions, the monitor drops
   the old process before the next one is registered. A Stop then answers
   "Task is not running", and the next process starts.
3. A build start and a spec creation each leave one terminal descriptor
   open for the life of the portal.

## Proposed outcome

- **O1.** A Stop never changes what happens to a later run of the same task.
- **O2.** A Stop pressed between two processes is accepted. Nothing of the
  task is left running or starts after it: no process, no Kubernetes Job, no
  queued build, and no delegation step that has not already begun.
- **O3.** A finished build or spec creation leaves no terminal descriptor open.

## Affected users and systems

Anyone who presses Stop on a task. The portal web server (`apps/web-server`).

## Constraints

- Merge after #2494 and #2514, and build on their `stopped_by_user` mark.
- No new setting, table or dependency.
- A child process must see the same standard input as today while it runs.
- Tests use fake processes only.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:
a Stop during the *first* start of a task (before any process exists) is not
part of this issue and is filed as a follow-up.
