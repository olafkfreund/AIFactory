---
status: approved
issue: 2480
author: olafkfreund
---

# Intent: an approval releases only the content-scan warning a person saw (#2480)

## Problem

Confirmed in the code. `ReviewState.releases_scan` answers yes for any warning
while `scan_seen` is empty, and it is empty after every approval that named none:

- an automatic approval (`auto`, `auto-simple`, `trusted-plan:<name>`): the web
  shows no hold, the coder's gate and the Job pause check pass;
- an approval given before the first scan: the coder's gate passes a warning
  that did not exist then.

## Proposed outcome

- **O1.** After an automatic approval a flagged task is held in the web, the
  coder's gate and the Job pause check.
- **O2.** An approval releases only a warning that existed when it was given.
  A warning a person named stays released through a later automatic approval.
- **O3.** An approval stored before the upgrade is read as today.
- **O4.** A task that is not flagged runs as before, also unattended.
- **O5.** A held task says why it waits and how a person releases it: portal,
  MCP and CLI. `python -m review.main` shows the warning and can approve it.
- **O6.** A held task is parked; nothing starts it again by itself.

## Affected users and systems

Unattended runs of a flagged task now wait for a person. Web server, coder, CLI.

## Constraints

- Not option D: no upgrade step, stored approvals stay valid.
- `AIFACTORY_INJECTION_SCAN=warn` and `off` behave as today.
- No new setting. Fixed texts only.

## Open questions

None. The owner approved B and C, not D, on the issue on 2026-12-28.
