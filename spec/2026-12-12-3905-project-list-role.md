---
status: approved
issue: 3905
intent: intent/2026-12-12-3905-project-list-role.md
---

# Spec: the AIFactory project list shows the caller's role on each project

## Design

**Server.** `apps/web-server/server/routes/project_authz.py` gains one public helper:

```python
async def project_roles(
    request: Request, projects: Iterable[tuple[str, dict[str, Any]]], db: AsyncSession
) -> dict[str, str | None]:
```

It reads the principal from `request.state.user` exactly as `accessible_project_ids` does (a missing principal becomes `{"id": "default"}` only when auth is disabled; otherwise every role is `None` and the database is not touched). For each project it returns the first element of the existing `_effective_role(principal, project, db)`: the team grant from `_team_grant`, clamped by `scope_ceiling` of the token, and `owner` when auth is disabled or the legacy shared token has full access. This is the role `require_project_role` enforces, so the list and a later action cannot disagree. It ends the read transaction in a `finally` the way `accessible_project_ids` does. The helper is added to `__all__`.

`list_projects` (`routes/projects.py:523-535`) keeps `_visible_projects` for the set and adds the role to each item: `{**project_to_response(pid, pdata), "role": roles[pid]}`. `project_to_response` itself is not changed, because the stdio MCP route, the by-slug route and the create/update routes call it and are out of scope. `accessible_project_ids` is not changed.

The field is always present and normally non-null: visibility (`accessible_project_ids`) and the role use the same two inputs (`_team_grant`, `scope_ceiling`). It is `null` only under a concurrent membership change between the visibility read and the role read, or when a test replaces the visibility helper. The page shows no badge for `null`.

The route's docstring stays as it is: `apps/web-server/openapi.yaml` and `openapi-optin.yaml` embed it and the response schema is untyped (`{}`), so the generated API files do not change.

**Frontend.** `apps/frontend-web/src/shared/types/project.ts`: `export type ProjectRole = 'owner' | 'admin' | 'member' | 'viewer';` and `role?: ProjectRole | null` on `Project` (optional: older backends and the create response do not send it). The store passes list items through unchanged (`project-store.ts:272-280`), so no mapping change is needed.

`apps/frontend-web/src/pages/ProjectsPage.tsx` shows the role as a house `Badge` (`components/ui/badge.tsx`, `variant="outline"`) on the name line when `project.role` is set; nothing is rendered otherwise. Labels come from new keys `projectsPage.role.owner|admin|member|viewer` in `welcome.json` for `en`, `fr` and `pt-BR` (the locale-parity test requires all three).

## Alternatives rejected

- **Make `accessible_project_ids` return roles and derive the id set from it.** One loop instead of two, but it changes a security helper with eleven other callers for a display field. The extra cost here is up to four reads per visible project (usually three) on one route.
- **Add `role` inside `project_to_response` now.** Deferred, not rejected: step 2 of the Factory#3905 plan puts the role there for every route that returns a project. It has no request or database handle today, so this slice adds the field in the list route only and leaves the other routes as they are.
- **Compute the role in the frontend from org membership.** That is a second copy of the grant rule; Factory#3905 forbids it.
- **A new `GET /api/me/projects`.** Decided in the Factory#3905 spec as its own step with `binding` and `orgs`; not needed to show a role in the list.
- **Show the role in the header switcher now.** The switcher is vendored from the hub and has no role field until Factory#4006 merges.

## Risks

- The list makes more database reads: `_team_grant` runs twice per visible project, up to four reads each time (usually three). Acceptable at today's project counts; if it shows up, fold both into one pass later.
- A role string outside `ROLE_LEVELS` in a membership row yields `None` from `_effective_role`; such a project is already hidden by `accessible_project_ids`, so it never reaches the list.
- Frontend: an unknown role value from a newer backend would render a missing-translation key. The four roles are fixed in `server/utils/roles.py`.

## Verification

- O1: new `apps/web-server/tests/test_project_list_role.py` on the real app and database (the `world` fixture pattern of `tests/test_user_grants_read.py`): an org `member` sees a default-team project with `role == "member"`; a user with a `viewer` team membership on a non-default team's project sees `viewer` there; an org owner sees `owner`; an admin's API key with the `api` scope sees `member` where her session sees `admin` (the scope ceiling clamps). The cases fail before the change (`KeyError: 'role'`).
- O2: in the same file, the ids listed for each caller equal the ids before the change (a project of a team the user is not in stays absent), and `GET /api/projects/by-slug/{slug}` still answers 200 for a visible project. The existing `tests/test_tenancy.py`, `tests/test_projects_registry_api.py`, `tests/test_project_authz_route_table.py`, `tests/test_project_tenant_check.py` (all under `apps/web-server`) and root `tests/test_mcp_stdio_list_projects.py` pass unchanged.
- O3: `src/pages/__tests__/ProjectsPage.test.tsx` gains two cases: a project with `role: 'viewer'` renders the text `Viewer`; a project without a role renders none of the four labels. `npm run typecheck`, eslint on the touched files and the locale-parity test pass.
