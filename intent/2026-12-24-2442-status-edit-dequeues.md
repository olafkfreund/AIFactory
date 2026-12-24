---
status: draft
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
and a Start that sends it to plan review have the same gap.

Checked against `origin/dev` plus the #2434 branch: still true. 28 of 29 new
tests fail there.

## Proposed outcome

- **O1.** A queued task whose status is edited to anything but `in_progress`
  leaves the queue and never starts by itself. So does a merge, a plan
  rejection, and a Start that holds it for plan review.
- **O2.** A move that only confirms the queued state (`in_progress`) keeps the
  place in the queue, and the card stays queued. Starting an already queued
  task does not remove it.
- **O3.** If the queue cannot be read, the request answers 503 and writes no
  status, merge or rejection.
- **O4.** A refused edit (for example `done` with open subtasks) keeps the place.

## Affected users and systems

Portal board users, API and MCP clients, the AIFactory web server.

## Constraints

- Needs #2434 (`remove_queued`, `is_queued_anywhere`) merged first.
- No new dependency, setting, table or service.
- Running tasks keep today's behaviour.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- Only `in_progress` keeps a queued task queued. `backlog`, `ai_review`,
  `human_review`, `done` and the `copilot_*` values take it out. Archive already
  does (#2434).
- `backlog` takes it out, although a queued card is drawn in Backlog: a person
  who sends that status is saying "do not start this".
- `recover` is covered too, because it sets a column the same way. Merge and
  plan rejection are covered because they end or refuse the work.
- An `in_progress` edit of a queued task is written back as `queued`. The board
  then does not show a stuck card, and the stale reaper leaves it alone.
- Start on a queued task answers `queued`. Today it answers 500, and the board
  then patches the card back to `backlog`, which would now dequeue it.
