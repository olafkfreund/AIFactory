---
status: approved
issue: 2551
author: olafkfreund
---

# Intent: the server checks the Auto-Fix switch (#2551)

## Problem

The GitHub Issues page reads the "Auto-Fix New" switch when it loads, and polls
`POST /api/projects/{id}/auto-fix/check-new` every 5 minutes while its own copy
says on. The server checks only that the project has a configuration
(`check_new_and_start_all`), not that the switch is on. A tab opened before
somebody switched Auto-Fix off goes on starting new issues. A round that is
already running also goes on to its next start. With delegation each start
costs money.

Confirmed on current `dev`: with the switch off, one poll starts three issues.

## Proposed outcome

- **O1.** A poll of a project with Auto-Fix off lists and starts no issue.
- **O2.** A running round stops before its next start once Auto-Fix is off.
- **O3.** A `check-new` call still advances tasks already handed over.

Not covered: a page loaded with Auto-Fix off does not poll (as before), and
`check-new` is the only trigger of the delegation tracker. Delegated tasks then
keep their status until Auto-Fix is on again, an older tab polls, or something
calls `check-new`.

## Affected users and systems

Portal users who switch Auto-Fix off; anyone calling `check-new` directly; the
AIFactory web server. No data or settings change.

## Constraints

- No new setting or dependency.
- #2538 (at most three starts per poll) is already on dev and stays as it is.

## Open questions

None. Settled by the manager on the owner's pre-approval of 2026-12-23:

- A direct `check-new` call on a project with the switch off (also one that was
  never switched on) starts nothing. The one-issue start route stays as it is.
- The start that is running when the switch goes off finishes.
