---
status: approved
issue: 2491
author: olafkfreund
---

# Intent: actions on a task's worktree ask whether an agent works in it (#2491)

## Problem

#2489 lets only one build or fixer work in a task's worktree. Other actions
still change or remove that worktree without asking: merge, discard, delete,
archive, conflict resolution, abort-merge, the hand-over to TFactory and to
Copilot, and Start's spec creation (it asks early, then writes later without the
claim). Separately, the pull request watcher's fixer has no time limit, so a
hung one keeps its claim until the server restarts.

Confirmed on origin/dev: 25 of 27 new tests fail there (the other 2 are
controls).

## Proposed outcome

- **O1.** While a build or a fixer works, merge, discard, delete, conflict
  resolution and Start's spec creation are refused with 409 and change no
  worktree or spec folder.
- **O2.** While a fixer works, archive, abort-merge, the TFactory hand-over and
  the Copilot dispatch are refused with a reason.
- **O3.** A hung watcher fixer is cancelled after two hours, and its claim ends
  only after the fixer has stopped.
- **O4.** Deleting a queued task, the watcher's own merge, and stopping a task
  work as before.

## Affected users and systems

Users of the task page and the MCP tools (`aifactory.merge_pr`, archive), the
pull request watcher, and the CLI providers used by fixers.

## Constraints

- Reuse #2489's claim (`claim_fixer`, `refuse_while_fixing`). No new table,
  setting, service or dependency.
- A claim is never released while the thread may still write.
- A broken database must not block stop. Delete already needs the store (503).

## Open questions

None. Settled in the spec. Decided by the manager on the owner's pre-approval of
2026-12-23.
