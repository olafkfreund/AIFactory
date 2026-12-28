---
status: approved
issue: 2503
author: olafkfreund
---

# Intent: Request Changes starts the QA fixer and keeps the text on failure (#2503)

## Problem

The claim of #2503 holds on `origin/dev`. Request Changes in the task review
calls a route that does not exist, so the answer is 404. The portal ignores the
failure and clears the textbox. The person loses the text and nothing happens.

## Proposed outcome

- **O1.** Request Changes on a task under review with a local worktree starts the
  QA fixer with the typed text. Without one it is refused.
- **O2.** The text stays until the server accepts it. A refusal shows the
  server's message.
- **O3.** The fix lands on the task's branch, not on the main checkout, and
  reaches `origin` when the branch is already there.
- **O4.** A machine hand-back without triage is still refused.

## Affected users and systems

Portal users who review a task. The web server, the QA fixer (in the pod and as
a Job), the task's worktree and its branch on `origin`.

## Constraints

- A correction never runs in or commits to the main checkout.
- A change the assertion guard refuses, or could not check, is not committed or
  pushed.
- A paused task takes no note.
- Machine hand-backs and the pull request watcher behave as before.
- No new route, setting or dependency. Access rules do not change.

## Open questions

None.
