---
status: draft
issue: 2336
spec: spec/2026-12-12-2336-project-list-one-pass.md
tiers:
  1: "heavy — authz: replaces the per-project grant read behind every project-scoped list with a batched one"
reviewers:
  - claude (plan) # the step is heavy, so the plan gets a review (manager, Opus)
  - claude (diff) # manager's diff review against this plan
files:
  - apps/web-server/server/routes/project_authz.py
  - apps/web-server/server/routes/projects.py
  - apps/web-server/tests/test_project_list_role.py
  - plan/2026-12-12-2336-project-list-one-pass.md
dependencies: []
---

# Plan: the project list reads team grants once, not per project

AIFactory, branch `perf/2336-project-list-one-pass`, stacked on PR #2335 (`feat/3905-project-list-role`, head `b789a783`). It merges after #2335; rebase on `dev` once that is in. The PR says `Closes #2336`.

## Decisions carried from the spec

- Problem: `GET /api/projects` reads team grants per project, twice: `accessible_project_ids` loops `_team_grant` over every registered project, then `project_roles` loops `_effective_role` → `_team_grant` over the visible ones. Measured on this branch's base: 12 grant reads for 2 visible projects, 48 for 8.
- **D1 `_team_grants`** (new, `apps/web-server/server/routes/project_authz.py`, next to `_team_grant`):
  `async def _team_grants(principal: dict[str, object], projects: dict[str, dict[str, object]], db: AsyncSession) -> dict[str, tuple[str | None, str | None]]`.
  For every project id it returns what `_team_grant(principal, project, db)` returns, with at most three queries in total:
  1. `select(Team.id, Team.org_id, Team.is_default).where(Team.org_id.in_(org_ids))`, where `org_ids` are the `org_id`s of the projects that pass the org filter (has an `org_id`, and the principal is not bound to a different org). Skipped, with every result `(None, None)`, when `org_ids` is empty.
  2. `select(TeamMembership.team_id, TeamMembership.role).where(TeamMembership.user_id == user_id, TeamMembership.team_id.in_(team_ids))`, where `team_ids` are the resolved teams of those projects. Skipped when the principal has no `id` or `team_ids` is empty.
  3. `select(OrgMember.org_id, OrgMember.role).where(OrgMember.user_id == user_id, OrgMember.org_id.in_(org_ids))`, only when the principal has an `id` and at least one project on a default team has no membership row from query 2.
  Per project, in `_team_grant`'s order:
  - no `org_id`, or `principal.get("org_id")` set and different → `(None, None)`;
  - `team_id = project.get("team_id")`; when `None`, the org's default team from query 1; when falsy → `(None, None)`;
  - the team must be a row of query 1 with the project's `org_id`, else `(None, None)`; `default_team` is its `is_default`;
  - `principal.get("scoped_service")` and `principal.get("org_id") == org_id` and `default_team` and `scope_ceiling(principal.get("scopes")) is not None` → `("admin", team_id)`;
  - no `principal.get("id")` → `(None, team_id)`;
  - role = the team membership role; when `None` and `default_team`, the org membership role; → `(role, team_id)`.
  An org with more than one default team counts as having none (fail closed) and logs one warning naming the org id; `_team_grant` raises there today.
- `_team_grant` stays unchanged, for `require_project_role`. Put one comment line on each naming the other: "Keep in step with `_team_grants` / `_team_grant`".
- **D2 `visible_project_roles`** (new, same file, before `accessible_project_ids`; add to `__all__`):
  `async def visible_project_roles(request: Request, db: AsyncSession) -> dict[str, str]`.
  It takes the body of today's `accessible_project_ids` up to its loop, unchanged in order: principal from `request.state.user`; load the registry; the tenant filter; the `{"id": "default"}` default when auth is disabled; not a dict → `{}`.
  - Auth disabled, or the legacy shared token with `LEGACY_SHARED_TOKEN_FULL_ACCESS` → `dict.fromkeys(projects, "owner")`, no query.
  - Legacy shared token otherwise → `{}`. `scope_ceiling(principal.get("scopes"))` is `None` → `{}`.
  - Otherwise, inside `try` / `finally` (rollback when `db.in_transaction()`, as today): `grants = await _team_grants(principal, projects, db)`; for each project, when the grant role is in `ROLE_LEVELS`, the effective role is `min((role, ceiling), key=lambda r: ROLE_LEVELS[r])`; keep it (every `ROLE_LEVELS` role is at least `viewer`).
- `accessible_project_ids(request, db, minimum_role="viewer")` keeps its signature and docstring and becomes: `roles = await visible_project_roles(request, db)`; return `{pid for pid, role in roles.items() if ROLE_LEVELS[role] >= ROLE_LEVELS[minimum_role]}`. Same set as today: "grant ≥ minimum and ceiling ≥ minimum" equals "min(grant, ceiling) ≥ minimum".
- **D3 list route** (`apps/web-server/server/routes/projects.py`, `_visible_projects` at about lines 510-521 and `list_projects` at 524-539):
  - new `async def _visible_project_roles(request: Request, db: AsyncSession) -> list[tuple[str, dict[str, Any], str]]`: `projects = await aload_projects()`, `roles = await visible_project_roles(request, db)`, return `(pid, p, roles[pid])` for `pid, p in projects.items()` when `pid in roles` and `project_in_tenant(p.get("tenant_id"), request)`. Keep the #925 comment with the tenant filter.
  - `_visible_projects` returns `[(pid, p) for pid, p, _ in await _visible_project_roles(request, db)]`; `get_project_by_slug` is untouched.
  - `list_projects` returns `[{**project_to_response(pid, pdata), "role": role} for pid, pdata, role in await _visible_project_roles(request, db)]`.
  - Import `visible_project_roles` where `project_roles` is imported today (line 50, the absolute import; see Traps). `accessible_project_ids` stays imported: `scan_projects` (about line 658) still uses it.
- **D4** Delete `project_roles` from `project_authz.py` and from `__all__`. With it go `db: AsyncSession | None` and the `type: ignore[arg-type]`. Remove the `Iterable` import if nothing else uses it.
- Not in this task: a cache, a change to `require_project_role` or `_effective_role`, a schema change.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 The number of team-grant queries behind GET /api/projects does not depend on the number of projects: the same count for 2 and for 8 visible projects, and at most 3 | new test test_grant_reads_do_not_grow_with_the_project_count | pre-merge |
| O2 The listed projects and the role of each are the same as before for every case in test_project_list_role.py, unchanged | the existing seven cases of test_project_list_role.py unedited, plus new test test_batched_grants_match_the_single_project_grant | pre-merge |
| O3 No function on this path accepts db: AsyncSession or None and then uses it: the type: ignore in project_roles is gone | grep finds no project_roles under apps/web-server/server, and the mypy ratchet passes | pre-merge |

## Steps

1. Red first, then D1 to D4.
   - `apps/web-server/tests/test_project_list_role.py`: add two tests after the existing ones. Do not edit the existing cases.
     - `test_grant_reads_do_not_grow_with_the_project_count(world: Any) -> None`. A local helper `_grant_reads(world, n) -> int`:
       - `project_registry.save_projects({f"p-{i:02d}": {"path": f"/srv/p{i}", "name": f"p{i}", "org_id": "org-a"} for i in range(n)})` (import `project_registry` from `server`);
       - register a listener with `sqlalchemy.event.listen(Engine, "before_cursor_execute", fn)` (`from sqlalchemy.engine import Engine`) that counts statements containing `FROM teams`, `FROM team_memberships` or `FROM org_members`; remove it in a `finally` with `event.remove`;
       - `GET /api/projects` as `world.jwt("alice")`; assert status 200 and `len(response.json()) == n`; return the count.
       The test: `few, many = _grant_reads(world, 2), _grant_reads(world, 8)`; assert `few == many` and `many <= 3`.
       The listener counts cursor executions, not `db.execute` calls, so it also sees a read made through another session; the filter keeps the login and registry queries out.
     - `test_batched_grants_match_the_single_project_grant(world: Any) -> None`: `_projects()`, then through `world.db(work)` with `projects = project_registry.load_projects()`, for each principal in `{"id": "alice"}`, `{"id": "mel"}`, `{"id": "vera"}`, `{"id": "bob"}`, `{"id": "alice", "org_id": "org-a", "scopes": ["api"]}` (a key bound to its org), `{"scoped_service": True, "org_id": "org-a", "scopes": ["project:read"]}`, `{"scoped_service": True, "org_id": "org-a", "scopes": []}` and `{}`: assert `await _team_grants(principal, projects, s) == {pid: await _team_grant(principal, p, s) for pid, p in projects.items()}`. Import both from `server.routes.project_authz`.
   - Run the file before the server change and record the failure for the `- 1 red:` Evidence line. Expected: the count test fails with 12 against 48; the equivalence test fails on the import of `_team_grants`. To get the count failure on its own, run `-k grant_reads` first.
   - `apps/web-server/server/routes/project_authz.py`: D1, D2, the `accessible_project_ids` body and D4 from the decisions above.
   - `apps/web-server/server/routes/projects.py`: D3.
   → verify by (from the worktree root):
   ```bash
   V=/mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider -o asyncio_mode=auto \
     apps/web-server/tests/test_project_list_role.py apps/web-server/tests/test_user_grants_read.py \
     apps/web-server/tests/test_tenancy.py apps/web-server/tests/test_projects_registry_api.py \
     apps/web-server/tests/test_project_authz_route_table.py tests/test_mcp_stdio_list_projects.py
   $V/python scripts/cq_ratchet.py --base origin/dev --ruff $V/ruff --config standards/ruff.toml --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   $V/python scripts/cq_ratchet.py --tool mypy --base origin/dev --mypy $V/mypy --config standards/mypy.ini --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   $V/ruff format --check apps/web-server/server/routes/project_authz.py apps/web-server/server/routes/projects.py apps/web-server/tests/test_project_list_role.py
   grep -rn "project_roles" apps/web-server/server
   ```
   Expected: all tests pass, both ratchets report no regressed file, the format check is clean, and the last `grep` prints only `visible_project_roles` lines (no bare `project_roles`).
   Deps: none
   Traps:
   - The machine is loaded: run only the files above, not the whole suite. Set `TMPDIR=/tmp/claude-1000/s/923992629301/scratchpad` if tmp space complains.
   - `apps/web-server/tests/test_project_tenant_check.py` needs the web-server venv (the #3905 plan ran it separately); run it only if that venv is present, and say so in Evidence either way.
   - `test_tenancy.py` calls `list_projects(request=..., db=None)` with auth disabled. `visible_project_roles` must return before any use of `db` in the modes that need no query; the `try` / `finally` with `db.in_transaction()` starts only where `_team_grants` is called.
   - `routes/projects.py`: adding a name to the relative `from .project_authz import (...)` block adds a strict-ruff TID252 violation and fails the ratchet (#3905 deviation). Swap the name in the existing absolute import on line 50.
   - The ratchet compares against `origin/dev`, so it also sees #2335's changes to the same files; a count that #2335 already brought is not ours, but it must not rise.
   - `test_user_grants_read.py` has its own `noqa` conventions for the shared `world` fixture (`# noqa: F811` on parameters); copy them from the existing tests in `test_project_list_role.py`.
   - New test functions and helpers need full annotations (mypy strict in the ratchet).
   - Commit with `--no-verify`; stage only the files in `files:` and check `git status` first.

## Post-merge

None. No deploy or configuration is part of this plan.

## Tests

The commands under step 1: tests green, both ratchets clean, format clean, no `project_roles` left.

## Rollback

Revert the merge commit. No data or schema is touched.

## Deviations

None yet.

## Evidence

## Review triage
