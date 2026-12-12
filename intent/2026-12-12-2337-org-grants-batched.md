---
status: approved
issue: 2337
author: olafkfreund
---

# Intent: the org grants read reads team grants once, not per project

## Problem

`POST /api/orgs/{org_id}/grants` (`read_grants` in `apps/web-server/server/routes/organizations.py`) answers a service key with one user's role on every project of the org. It calls `_team_grant` once per project, and each call runs up to three queries here (team check, team membership, org membership). Measured with the shared test world: 6 grant reads for 2 projects, 24 for 8. The cost grows with the number of projects (N+1).

#2336 added `_team_grants`, a batched form of the same rules that needs at most three queries for any number of projects, and moved the project lists to it. The plan review for #2336 found this route as the remaining loop.

## Proposed outcome

- **O1.** The number of team-grant queries behind the grants read does not depend on the number of projects: the same count for 2 and for 8 projects, more than 0 and at most 3.
- **O2.** The response is the same as before: for every case in `test_user_grants_read.py`, unchanged, and equal to what `_team_grant` gives per project.

## Affected users and systems

AIFactory web-server, the grants read that CFactory calls with a `grants:read` service key. No other route changes.

## Constraints

- The response body, the tenant filter, the audit event and the status codes do not change.
- `_team_grant` and `_team_grants` are not changed.
- No schema change, no cache, no new setting.
- Builds on PR #2339 (#2336), which adds `_team_grants`; it merges after it.

## Open questions

None.
