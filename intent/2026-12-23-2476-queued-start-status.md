---
status: approved
issue: 2476
author: olafkfreund
---

# Intent: a queued build says on its card whether it started (#2476)

## Problem

Since #2448 both queue drains send `task:status in_progress` after a
successful start. Three points are left. All were reproduced with tests on
origin/dev.

- A queued task whose start fails is dropped with a log line (memory queue) or
  a `failed` store row (durable queue). The card says nothing.
- A card can stay on "Queued" for a build that already started. The answer
  `queued` of Start can arrive after `in_progress`. In the durable queue,
  another drain can also promote the row before the admitting request has
  marked it queued.
- A started queued build keeps the stored status `queued` until the build
  writes its own. After a reload the card sits in Backlog without "Queued".

The root cause of all three: the drains start the build but never write the
card's stored status, have nothing to write on failure, and the admitting side
stores `queued` after a drain can already see the parked build.

## Proposed outcome

- **O1.** A queued task whose start fails shows that on its card without a
  reload, with the memory queue and the durable queue.
- **O2.** A card does not end on "Queued" for a build that already started or
  already failed to start.
- **O3.** After a reload, the stored status of a drained task matches what
  happened.

## Affected users and systems

People who start builds at the concurrency cap. The web server queue code and
the task store of the web page.

## Constraints

- Decided by the manager on the owner's pre-approval of 2026-12-23: reuse the
  `queued` fields and the existing status and error display; no new event type.
- A spec that belongs to TFactory still goes to Backlog (#2474).
- `updateExecutionProgress` still ignores a queued task, and late events of an
  earlier run neither set nor clear "Queued".
- No second start of the same task may become possible.
- Recover with auto-restart is covered by O2.

## Open questions

None. Settled by the manager on the owner's pre-approval of 2026-12-23:

- A failed start moves the card to Human Review with review reason `errors`.
- A delegated planning build that fails to start in the durable queue goes to
  Backlog, because `continue_delegation` decides what happens next.
- After a reload, a delegated planner or a TFactory spec that failed to start
  is in Backlog, not shown as failed.
