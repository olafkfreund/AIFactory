---
status: approved
issue: 3905
author: olafkfreund
---

# Intent: the AIFactory project list shows the caller's role on each project

Slice of olafkfreund/Factory#3905 (epic Factory#3857). The owner-approved design for the whole issue is `spec/2026-11-25-3905-project-access.md` on the Factory branch `feat/3905-access` (draft PR Factory#4006); this slice delivers one sentence of its D1: "`GET /api/projects` gains `role`".

## Problem

AIFactory already lists only the projects the caller may see (`list_projects` → `_visible_projects` → `accessible_project_ids`, `apps/web-server/server/routes/projects.py:509-535`). It does not say with which role. The response of `project_to_response` has no role field, the frontend `Project` type has none, and the My projects page (`apps/frontend-web/src/pages/ProjectsPage.tsx`) shows name, path and slug only. A user cannot tell whether they are a viewer or an admin on a project until an action is refused (AIFactory#2230 was such a case).

## Proposed outcome

- **O1.** `GET /api/projects` returns, for every listed project, `role`: the caller's effective role on it (`owner`, `admin`, `member` or `viewer`), the same role `require_project_role` would enforce (team grant, clamped by the token's scope ceiling).
- **O2.** The set of listed projects is unchanged, and no other route's response or access decision changes.
- **O3.** The My projects page shows that role next to each project's name.

## Affected users and systems

AIFactory web server (`routes/projects.py`, `routes/project_authz.py`) and web frontend (My projects page). Every signed-in AIFactory user. PFactory, TFactory, CFactory and the shared factory-ui are not touched.

## Constraints

- The grant model stays exactly as it is (Factory#3905 decision 1): default-team projects inherit the org role, other teams' projects need a team membership.
- Must not change which projects are visible, nor `accessible_project_ids`, which eleven other call sites use.
- No change to the vendored `src/components/factory-ui/` files (drift-checked). The switcher's role badge is the hub's change in Factory#4006 and is vendored after that merges.
- No schema change, no new dependency, no deploy needed to prove it.

## Open questions

None. Out of scope, each already decided in the Factory#3905 spec and delivered by its own step: `GET /api/me/projects` and `/api/access/resolve`, the `binding` field (the list already returns `repoIdentity` and `repositories`), the Access page, the switcher badge, and role-based hiding of the Delete button.
