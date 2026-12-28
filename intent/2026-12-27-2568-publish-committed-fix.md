---
status: approved
issue: 2568
author: olafkfreund
---

# Intent: a fix the fixer committed itself is published (#2568)

## Problem

The claim is true, reproduced with a real repository and a bare remote.

- `publish_correction` returns False when nothing is staged. A fixer that
  committed its own fix leaves nothing staged, so nothing is pushed and
  TFactory is not told.
- When something is left to stage, the fixer's commits are pushed with it, with
  no path check. A committed `.env` file goes out that way today.

## Proposed outcome

- **O1.** A committed fix is pushed and TFactory gets the new head, once.
- **O2.** A branch that is not ahead of its remote returns False without a push.
- **O3.** A remote that cannot be read or has moved on gets no forced push, and
  no local commit is lost.
- **O4.** An unpushed commit with a path the round must not publish is not
  pushed.
- **O5.** A retry after a failed push publishes the fix.

## Affected users and systems

Everyone who uses TFactory corrections: the correction run in the build process
and the one in a Kubernetes Job. Both call the same function.

## Constraints

- Never force a push, never lose a local commit.
- No path may be pushed that a normal round would not have staged.
- #2535 changes the same function and merges first.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23.
