---
status: approved
issue: 2518
author: olafkfreund
---

# Intent: the completion event names a branch that is on the remote

## Problem

On a co-mounted (local) build, `run_terminal_completion` sends the completion
event first. The branch is pushed afterwards, by the TFactory hand-over or the
PR endgame. The event carries no branch, commit or pull request. A test stage
started from it can find no branch. A cluster build Job pushes before it exits,
so its branch is there, but the event does not name it either.

## Proposed outcome

For a task that pushes: the branch is on the remote when the event is sent, and
the event carries the branch, the source commit and the pull request when known.
A task that does not push behaves as before. A failed push is reported as today.

## Affected users and systems

AIFactory's completion path, and consumers of the event (CFactory stores it;
it reads none of the new fields today).

## Constraints

- Only fields the hub contract allows (`CorrelationBlock`, `extra="allow"`).
- A paused or content-scan-held task, and a build the QA gate holds, publish
  nothing they do not publish today.
- Lands after #2499 and #2502.

## Open questions

None. Each was settled; see the spec.
Decided by the manager on the owner's pre-approval of 2026-12-23.
