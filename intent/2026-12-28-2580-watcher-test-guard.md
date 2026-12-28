---
status: approved
issue: 2580
---

# Intent: the watcher's fixer may not weaken tests unnoticed (#2580)

## Problem

The pull request watcher's fixer runs in the task's worktree and its result is
landed and pushed. The before-and-after test check (#2535) runs for it only at
the very end, as a report nothing reads, so a fix that removes or weakens
assertions reaches the pull request.

## Outcomes

- **O1.** A review fix that removes or weakens assertions is not pushed; the
  work is kept and a person decides.
- **O2.** A conflict resolution that loses a test change of the base branch or
  of the pull request is not pushed.
- **O3.** A rebase or the pull request's own earlier test changes do not count
  against the fixer.
- **O4.** When the baseline cannot be told, no fixer runs and a person decides.

## Affected

The PR endgame of tasks built in a worktree: review findings and merge
conflicts.

## Constraints

Reuse the existing snapshot and guard; no new setting; no paid retry loop.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23.
