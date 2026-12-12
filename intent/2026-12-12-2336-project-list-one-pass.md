---
status: approved
issue: 2336
author: olafkfreund
---

# Intent: the project list reads team grants once, not per project

## Problem

`GET /api/projects` decides what the caller may see and which role to show in two passes, and each pass reads the database per project:

- `accessible_project_ids` (`apps/web-server/server/routes/project_authz.py`) calls `_team_grant` for every registered project.
- `project_roles`, added by PR #2335 (Factory#3905), calls `_effective_role` → `_team_grant` again for every visible project.

`_team_grant` runs up to four queries (default team, team check, team membership, org membership). Measured on the #2335 branch with the shared test world: a caller with 2 visible projects causes 12 grant reads, with 8 projects 48. The cost grows with the number of projects (N+1). The #3905 spec accepted this under Risks and #2336 is its follow-up.

Also, `project_roles` is typed `db: AsyncSession | None` and passes `db` on to `_team_grant` with a `type: ignore`. With auth on and a project that has an `org_id`, a `None` there would fail on `db.execute`. Real routes always pass a session.

## Proposed outcome

- **O1.** The number of team-grant queries behind `GET /api/projects` does not depend on the number of projects: the same count for 2 and for 8 visible projects, and at most 3.
- **O2.** The listed projects and the `role` of each are the same as before for every case in `test_project_list_role.py`, unchanged.
- **O3.** No function on this path accepts `db: AsyncSession | None` and then uses it: the `type: ignore[arg-type]` in `project_roles` is gone.

## Affected users and systems

AIFactory web-server: `GET /api/projects`, and every other caller of `accessible_project_ids` (task, execution, stale, files and GitHub lists, MCP stdio and remote), which get the same batched read. Per-project authorization (`require_project_role`) is not changed.

## Constraints

- Authorization results must not change: same visible set, same roles, same tenant filter, same answers for auth-disabled mode, the legacy shared token, scoped service keys and API-key scope ceilings.
- `require_project_role` and `_team_grant` (the single-project path every request uses) stay as they are.
- No schema change, no cache, no new setting.
- Builds on PR #2335 (`feat/3905-project-list-role`); it merges after it.

## Open questions

None.
