---
status: approved
issue: 2442
author: olafkfreund
---

# Intent: a queued card moved to another column must not start later (#2442)

## Problem

A task that waits in the build queue shows in the Backlog column. A person can
change its column: `PATCH /api/tasks/{id}/status` (board drag),
`PUT`/`PATCH /api/tasks/{id}` with a `status`, or `POST /api/tasks/{id}/recover`.
All three write the plan and the control status. None takes the task out of the
queue, and neither drain reads the control status before it starts a task. So a
card in Done, Human Review or Backlog still builds when a slot frees.

Merging the task (`POST /api/tasks/{id}/worktree/merge`), rejecting its plan,
rejecting an approval question and `POST /api/tasks/{id}/dispatch-to-copilot`
have the same gap. Approving the plan (`POST /api/tasks/{id}/approve-plan`) of
a queued task moves the card to In Progress or Backlog, and can also assign
Copilot, while the queued build stays. Start on a
queued task answers 500 (or starts spec creation, when there is no plan yet).
The board then puts the card back, which is one more status edit.

#2434 is merged into `dev`. 62 of the 73 new tests fail on that code.

## Proposed outcome

No card sits outside the queued state while its build can still start by itself.

- **O1.** An edit to anything but `in_progress` or `queued`, a merge, a plan
  rejection, a rejected approval question and a hand-over to Copilot take the
  task out of the queue.
- **O2.** `in_progress`, `queued` and Start on a queued task keep the place and
  write no status. The answer shows the queued state.
- **O3.** If the queue cannot be read, the request answers 503 and writes
  nothing.
- **O4.** An edit that is refused before the queue step keeps the place.
- **O5.** Recover never resets a build that the queue drain has just started.
- **O6.** Approving the plan of a queued task records the approval. It writes no
  status, and starts and delegates nothing.

## Affected users and systems

Portal board users, API and MCP clients, the AIFactory web server.

## Constraints

- Uses `remove_queued` and `is_queued_anywhere` from #2434.
- No new dependency, setting, table or service.
- Editing the status of a running task keeps today's behaviour.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- `approve-plan` on a queued task answers `queued` after its permission and
  pause checks. An unreadable queue answers 503.
- It still records the approval. A queued task can wait for one: the review
  setting can be switched on after queueing, and Auto-Fix queues without
  `--force`. The build's own pre-flight reads that record.

- Only `in_progress` and `queued` keep the place. `backlog`, `ai_review`,
  `human_review`, `done` and the `copilot_*` values take the task out.
- `backlog` takes it out, although a queued card is drawn in Backlog: a person
  who sends that status is saying "do not start this".
- An edit or a Start that keeps the place writes no status. Writing `queued`
  again could land on top of a build that had just started.
- The queue read for that answer is strict: if it fails, the answer is 503.
  A guess of "queued" could hide a task that was never queued.
- Recover takes the task out of the queue first and checks for a running build
  second, as Delete and Archive do.
