---
status: approved
issue: 3905
spec: spec/2026-12-12-3905-project-list-role.md
tiers:
  1: "heavy — authz: reads the effective project role on a list route (manager-executed, small)"
  2: "standard — frontend type, one page, three locale files, with a new vitest check"
reviewers:
  - claude (plan) # step 1 is heavy, so the plan gets a review (manager, Opus)
  - claude (diff) # manager's diff review against this plan
files:
  - apps/web-server/server/routes/project_authz.py
  - apps/web-server/server/routes/projects.py
  - apps/web-server/tests/test_project_list_role.py
  - apps/frontend-web/src/shared/types/project.ts
  - apps/frontend-web/src/pages/ProjectsPage.tsx
  - apps/frontend-web/src/pages/__tests__/ProjectsPage.test.tsx
  - apps/frontend-web/src/shared/i18n/locales/en/welcome.json
  - apps/frontend-web/src/shared/i18n/locales/fr/welcome.json
  - apps/frontend-web/src/shared/i18n/locales/pt-BR/welcome.json
  - plan/2026-12-12-3905-project-list-role.md
dependencies: []
---

# Plan: the AIFactory project list shows the caller's role on each project

AIFactory, branch `feat/3905-project-list-role` off `dev`. A slice of olafkfreund/Factory#3905, so the PR says `Refs olafkfreund/Factory#3905`, never `Closes`. Lines read at `a1ec74a6`.

## Decisions carried from the spec

- **New helper** in `apps/web-server/server/routes/project_authz.py`, placed after `accessible_project_ids` (line 267) and added to `__all__` (line 24):
  `async def project_roles(request: Request, projects: Iterable[tuple[str, dict[str, Any]]], db: AsyncSession) -> dict[str, str | None]`.
  - Principal: `getattr(request.state, "user", None)`. Not a dict and `_auth_disabled()` → `{"id": "default"}`. Not a dict otherwise → return `{pid: None ...}` without touching `db`.
  - Role per project: `(await _effective_role(principal, project, db))[0]`. That is the `_team_grant` role clamped by `scope_ceiling`, and `owner` when auth is disabled or the legacy shared token has full access: the role `require_project_role` enforces.
  - End the read transaction in a `finally` as `accessible_project_ids` does (lines 295-306), guarded for `db is None`.
- **`list_projects`** (`routes/projects.py:523-535`): keep `items = await _visible_projects(request, db)`; then `roles = await project_roles(request, items, db)` and return `[{**project_to_response(pid, pdata), "role": roles[pid]} for pid, pdata in items]`. Import `project_roles` next to `accessible_project_ids` (line 97).
- **Not changed:** `accessible_project_ids`, `_visible_projects`, `project_to_response`, the by-slug route, the stdio MCP projects route, the route's docstring (so `openapi.yaml` and `openapi-optin.yaml` stay byte-identical).
- **The field is always present** and normally non-null; `null` only under a concurrent membership change between the visibility and role reads, or a mocked visibility helper. The page shows no badge for `null`.
- **Frontend type** (`apps/frontend-web/src/shared/types/project.ts`): `export type ProjectRole = 'owner' | 'admin' | 'member' | 'viewer';` and `role?: ProjectRole | null;` on `Project`, with the comment `/** Caller's effective role; only the project list sends it */`.
- **My projects page** (`apps/frontend-web/src/pages/ProjectsPage.tsx:46`): the name line becomes a flex row with the name and, when `project.role` is set, `<Badge variant="outline">{t(`projectsPage.role.${project.role}`)}</Badge>` from `../components/ui/badge`. Nothing is rendered without a role.
- **Labels:** `projectsPage.role` in `welcome.json`: en `Owner`, `Admin`, `Member`, `Viewer`; fr `Propriétaire`, `Administrateur`, `Membre`, `Lecteur`; pt-BR `Proprietário`, `Administrador`, `Membro`, `Leitor`.
- **Out of scope:** `GET /api/me/projects`, `/api/access/resolve`, `binding`, the Access page, the switcher badge (hub, Factory#4006), hiding Delete by role.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 GET /api/projects returns the caller's effective role on every listed project | new test_project_list_role.py role cases (session, team grant, owner, clamped API key) | pre-merge |
| O2 The listed set and every other route are unchanged | the same file's id-set and by-slug 200 cases, plus the five existing list and authz test files | pre-merge |
| O3 The My projects page shows the role next to the name | two new ProjectsPage.test.tsx cases, typecheck, eslint and locale parity | pre-merge |

## Steps

1. Server: role in the list. First write `apps/web-server/tests/test_project_list_role.py` and run it red, then apply the two server decisions.
   - Fixture: import `world`, `_projects`, `_bearer` and `USER_KEY` from `test_user_grants_read` if the import is clean under pytest's rootdir; otherwise copy the `world` fixture (lines 49-153) and `_projects` (155-177). Its world: org-a default-team projects `p-a`, `p-z`; `p-team` on non-default `team-x`; `p-other` in org-b; `p-archived` archived. `alice` is org admin and `team-x` member, `mel` org member, `vera` org viewer, `bob` org-b owner; `USER_KEY` is alice's key with scope `api`.
   - Cases, each `GET /api/projects` mapped to `{p["id"]: p["role"]}`:
     - `world.jwt("vera")` → `{"p-a": "viewer", "p-z": "viewer"}`;
     - `world.jwt("mel")` → `{"p-a": "member", "p-z": "member"}` (`p-team` absent: O2);
     - `world.jwt("alice")` → `{"p-a": "admin", "p-team": "member", "p-z": "admin"}`;
     - `world.jwt("bob")` → `{"p-other": "owner"}`;
     - `_bearer(USER_KEY)` → `{"p-a": "member", "p-team": "member", "p-z": "member"}` (ceiling `member` clamps admin);
     - after `world.db` adds `TeamMembership(team_id="team-x", user_id="vera", role="viewer")`, vera also gets `"p-team": "viewer"`;
     - `GET /api/projects/by-slug/<slug of p-a>` with alice's session: 200.
   - Every test function is typed (`-> None`, typed arguments).
   → verify by (repo root):
   ```bash
   V=/mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider -o asyncio_mode=auto \
     apps/web-server/tests/test_project_list_role.py apps/web-server/tests/test_user_grants_read.py \
     apps/web-server/tests/test_tenancy.py apps/web-server/tests/test_projects_registry_api.py \
     apps/web-server/tests/test_project_authz_route_table.py apps/web-server/tests/test_project_tenant_check.py \
     tests/test_mcp_stdio_list_projects.py
   $V/python scripts/cq_ratchet.py --base origin/dev --ruff $V/ruff --config standards/ruff.toml --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   $V/python scripts/cq_ratchet.py --tool mypy --base origin/dev --mypy $V/mypy --config standards/mypy.ini --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   git diff --stat origin/dev -- apps/web-server/openapi.yaml apps/web-server/openapi-optin.yaml
   ```
   The last command prints nothing.
   Red run: the new file before the server change fails with `KeyError: 'role'`.
   Deps: none
   Traps:
   - `tests/test_tenancy.py:165-175` calls `list_projects(request=_Req(headers), db=None)` with `accessible_project_ids` mocked: `project_roles` must not dereference `db` when it is `None`, and must tolerate that request object.
   - `tests/test_mcp_stdio_list_projects.py` and `test_tenancy.py` patch `accessible_project_ids` on the importing module; do not move or rename it.
   - Do not edit the `list_projects` docstring: the OpenAPI snapshots embed it and CI (`techdocs.yml`) diffs them.
   - `_team_grant` accepts a surviving `TeamMembership` without an `OrgMember` row; that is today's visibility rule and stays.
   - If `_bearer(USER_KEY)` gets 401/403 on this route, do not widen auth: stop and report (the plan goes back to the spec).

2. Frontend: type, badge and labels, per the three frontend decisions. Add to `apps/frontend-web/src/pages/__tests__/ProjectsPage.test.tsx`:
   - a project `{...project, role: 'viewer'}` renders `screen.getByText('Viewer')`;
   - the existing role-less `project` renders none of `Owner`, `Admin`, `Member`, `Viewer` (`queryByText` is null for each).
   → verify by (from `apps/frontend-web`):
   ```bash
   npx vitest run src/pages/__tests__/ProjectsPage.test.tsx src/shared/i18n/locales/locale-parity.test.ts
   npx tsc --noEmit -p .
   npx eslint src/pages/ProjectsPage.tsx src/pages/__tests__/ProjectsPage.test.tsx src/shared/types/project.ts
   ```
   Red run: the `Viewer` case before the page change fails (text not found).
   Deps: 1 (the field exists; the frontend check itself is independent)
   Traps:
   - The worktree has no `node_modules`: symlink `/mnt/code/Source-home/GitHub/AIFactory/apps/frontend-web/node_modules` into `apps/frontend-web` and do not stage it.
   - Do not touch `src/components/factory-ui/` (vendored, drift-checked).
   - All three locale files need the same four keys, or the parity test fails.
   - `Project` is re-exported through `src/shared/types/index.ts`; export `ProjectRole` the same way only if the barrel lists names explicitly.

## Post-merge

None. The role reaches prod with the next AIFactory release; the switcher badge follows Factory#4006.

## Tests

The commands under steps 1 and 2, all green; the ratchet says PASSED for ruff and mypy.

## Rollback

Revert the merge commit. No schema, config or API-snapshot change; an older frontend ignores the extra field, and the new frontend renders no badge against an older server.

## Deviations

- Step 1: `project_roles` is imported in `routes/projects.py` as `from server.routes.project_authz import project_roles` in the absolute import block, not next to `accessible_project_ids`: one more name in the relative import adds a strict-ruff violation (TID252) and the ratchet must stay flat. `db` is typed `AsyncSession | None` because `test_tenancy.py` passes `None`.
- Step 1: `apps/web-server/tests/test_project_tenant_check.py` cannot be collected with the backend venv (it has `mcp` 1.30; the file needs `mcp>=2.0`). It was run with `apps/web-server/.venv` instead. Root `tests/test_mcp_stdio_list_projects.py` was run on its own for the same reason (mixing it with the web-server files loads the root conftest).
- Step 1: the evidence lines were written in the step 2 commit, not in the commit that finished step 1.
- Step 2: the name line keeps `className="font-medium"` and the badge sits inline with `className="ml-2"`, not in a flex row: `src/__tests__/project-routing.test.tsx:328` finds the project row with `closest('div.flex')` from the name, and a flex name line broke it.
- Step 2: `npm ci` was run in the worktree instead of symlinking `node_modules` (the main clone's copy is stale).

## Evidence

- 1: `pytest apps/web-server/tests/test_project_list_role.py apps/web-server/tests/test_user_grants_read.py apps/web-server/tests/test_tenancy.py apps/web-server/tests/test_projects_registry_api.py apps/web-server/tests/test_project_authz_route_table.py` → 126 passed
- 1: `pytest apps/web-server/tests/test_project_tenant_check.py` (web-server venv) → 22 passed
- 1: `pytest tests/test_mcp_stdio_list_projects.py` → 1 passed
- 1: `scripts/cq_ratchet.py --base origin/dev` (ruff) → 3 changed files, 0 regressed; (mypy) → 3 changed files, 0 regressed
- 1: `git diff --stat origin/dev -- apps/web-server/openapi.yaml apps/web-server/openapi-optin.yaml` → no output
- 1 red: `pytest apps/web-server/tests/test_project_list_role.py` (before the server change) → 6 failed, 1 passed: KeyError: 'role'
- 2: `npx vitest run src/pages/__tests__/ProjectsPage.test.tsx src/shared/i18n/locales/locale-parity.test.ts` → 6 passed
- 2: `npx tsc --noEmit -p .` → exit 0; `npx eslint` on the three files → 0 errors, 4 warnings, all on lines this change did not touch; `npx vitest run` → 432 passed, 6 skipped
- 2 red: `npx vitest run src/pages/__tests__/ProjectsPage.test.tsx` (before the page change) → 1 failed: unable to find an element with the text Viewer
- O1: `pytest apps/web-server/tests/test_project_list_role.py` → 7 passed: session, team grant, owner and clamped API key cases
- O2: `pytest apps/web-server/tests/test_tenancy.py apps/web-server/tests/test_projects_registry_api.py apps/web-server/tests/test_project_authz_route_table.py` → passed unchanged; mel's list has no p-team; by-slug answers 200
- O3: `npx vitest run src/pages/__tests__/ProjectsPage.test.tsx` → 4 passed, the Viewer badge and the no-role case included

## Review triage

- claude-diff r1: 4 findings
- claude-diff r1 F1 the list route reads team grants per project twice (visibility plus role), an N+1 the spec accepted => deferred: #2336
- claude-diff r1 F2 project_roles accepts db None but _team_grant would call db.execute on None when auth is on => deferred: #2336
- claude-diff r1 F3 test and server code landed in one commit, so the red run is only in plan Evidence => rejected: the red output is recorded in Evidence; history shape is not a plan outcome
- claude-diff r1 F4 the badge has no "your role" context for screen readers => rejected: it is text, not colour only; wording is optional polish
- claude-plan r1: 4 findings
- claude-plan r1 F1 the by-slug case asserts no role key, which contradicts Factory#3905 plan step 2 (role in project_to_response) => fixed (plan)
- claude-plan r1 F2 'always non-null' is too strong: null under a concurrent membership change or a mocked visibility helper => fixed (plan)
- claude-plan r1 F3 the query cost is up to four reads per visible project, not two or three => fixed (spec/2026-12-12-3905-project-list-role.md)
- claude-plan r1 F4 the list returns full settings while by-slug strips tokens for viewers (projects.py:535) => rejected: out of scope, tracked separately
