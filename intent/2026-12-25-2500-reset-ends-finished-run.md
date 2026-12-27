---
status: approved
issue: 2500
author: olafkfreund
---

# Intent: a move to Backlog stays after a reload (#2500)

## Problem

With the durable job store on, the task list reads the job record of every task
the files on disk call Backlog. A `failed` record shows as Human Review with
errors, a `done` record as Human Review completed. Recover, a board move and a
status edit write the files but never the record. So the move is undone on the
next reload, and doing it again changes nothing. Confirmed on the current `dev`
with a SQLite store.

## Proposed outcome

- **O1.** A task with a `failed` or `done` record that is moved to Backlog
  (Recover, `PATCH .../status`, `PUT`/`PATCH` task) stays in Backlog on the next
  list, on every replica.
- **O2.** A finished task that nobody moved, or whose move was refused, still
  shows errors or completed.
- **O3.** With the durable job store off, the three requests behave as before.
- **O4.** A `queued` or `running` record is never removed, and a Start at the
  same moment as a move does not fail because of the removal.
- **O5.** If the record cannot be removed, the move answers 503 and does not put
  the task in Backlog.

## Affected users and systems

Portal users who move a finished task back to Backlog. The web server, its
replicas and its job state table.

## Constraints

No new column. Tests use a SQLite store, never a real database. Stop (#2494) is
fixed on another branch and is not part of this.

## Open questions

None.
