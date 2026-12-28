---
status: approved
issue: 2585
author: olafkfreund
---

# Intent: delegated tasks are followed with no page open (#2585)

## Problem

The claim is true. `scan_delegated_tasks` has one caller, `_run_round`, which
only `check_new_and_start_all` calls, and that only `POST .../auto-fix/check-new`
calls. The page sends it while it is open and Auto-Fix is on. No other code
looks at a delegated queue item.

## Proposed outcome

- **O1.** The server follows delegated tasks at an interval, with Auto-Fix off
  and no page open. `0` turns it off.
- **O2.** The provider is asked only for projects with a delegated item.
- **O3.** One replica at a time per project, and no transition is sent twice.
- **O4.** A project that fails does not stop the others.
- **O5.** Nothing is started and nothing is paid for.
- **O6.** An item is not declined when the agent delivered a pull request, merged
  or closed ones included, or when the server could not tell.

## Affected users and systems

Everyone who hands tasks to Copilot or GitLab Duo. The web server.

## Constraints

- No blocking git, gh or file work added to the event loop.
- The intake poller and the stale reaper are not touched.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23.
