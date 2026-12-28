---
status: approved
issue: 2533
author: olafkfreund
---

# Intent: a task is not worked on by a local build and by Copilot at once (#2533)

## Problem

`POST /api/tasks/{id}/dispatch-to-copilot` does not look for a local build of
the same task. A running build keeps working while Copilot works on the same
issue, so two pull requests are opened. The reverse also happens: Start on a
task that was sent to Copilot begins a local build. A queued build is taken out
of the queue by the hand-over (#2442). Confirmed by tests on `origin/dev`.

## Proposed outcome

- **O1.** Sending a task to Copilot while its build is queued, starting or
  running, on any backend or replica, answers 409 and hands nothing over. Not
  covered: a spec-creation run on another replica.
- **O2.** A task whose build has finished or was stopped can be sent.
- **O3.** While the Copilot session may still be working, no path starts a local
  build of the task. Start answers 409.

## Affected users and systems

Users of the dispatch and Start routes (portal, MCP, API) in the web server.

## Constraints

No new setting, table, service or dependency. A store that cannot be read must
refuse, not start a second worker.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23. A queued task is refused too, and "may still be working" means 59
minutes after the hand-over.
