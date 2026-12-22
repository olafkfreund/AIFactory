---
status: approved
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
  - apps/web-server/tests/test_questions_mcp.py # its fixture stubs _team_grant; the list path now calls _team_grants
  - apps/web-server/tests/test_tenancy.py # deviation: its list helper patched the name the route no longer calls
  - apps/web-server/tests/test_project_authz_route_table.py # deviation: the guard table must know the new primitive
  - tests/test_mcp_stdio_task_access.py # deviation: its fake sessions answer only _team_grant's single-row queries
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
  Corrupt data, an org with more than one default team: this affects only default-team resolution. A project without `team_id` in that org gets `(None, None)` (fail closed) and one warning naming the org id is logged; `_team_grant` raises there today. A project with an explicit `team_id` is resolved as usual, also when that team is one of the defaults.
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
- Why `_team_grant` is not made a wrapper around `_team_grants`: the corrupt-data rule above would then reach `require_project_role`, which would answer 404 where it raises (a 500) today, hiding corrupt data on the check that guards every request.
- Not in this task: a cache, a change to `require_project_role` or `_effective_role`, a schema change, and the same per-project loop in `apps/web-server/server/routes/organizations.py` (about line 1182; deferred: #2337).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 The number of team-grant queries behind GET /api/projects does not depend on the number of projects: the same count for 2 and for 8 visible projects, and at most 3 | new test test_grant_reads_do_not_grow_with_the_project_count | pre-merge |
| O2 The listed projects and the role of each are the same as before for every case in test_project_list_role.py, unchanged | the existing seven cases of test_project_list_role.py unedited, plus new tests test_batched_grants_match_the_single_project_grant and test_two_default_teams_only_hide_projects_without_a_team | pre-merge |
| O3 No function on this path accepts db: AsyncSession or None and then uses it: the type: ignore in project_roles is gone | grep -rnw project_roles finds nothing under apps/web-server/server, and the mypy ratchet passes | pre-merge |

## Steps

1. Red first, then D1 to D4.
   - `apps/web-server/tests/test_project_list_role.py`: add three tests after the existing ones. Do not edit the existing cases.
     - `test_grant_reads_do_not_grow_with_the_project_count(world: Any) -> None`. A local helper `_grant_reads(world, n) -> int`:
       - `project_registry.save_projects({f"p-{i:02d}": {"path": f"/srv/p{i}", "name": f"p{i}", "org_id": "org-a"} for i in range(n)})` (import `project_registry` from `server`);
       - take the test world's engine, not the global `Engine` class: `engine = db_engine.async_session_factory.kw["bind"].sync_engine` (`from server.database import engine as db_engine`; the `world` fixture sets that factory). Register `sqlalchemy.event.listen(engine, "before_cursor_execute", fn)` with a listener that counts statements containing `FROM teams`, `FROM team_memberships` or `FROM org_members`; remove it in a `finally` with `event.remove`;
       - `GET /api/projects` as `world.jwt("alice")`; assert status 200 and `len(response.json()) == n`; return the count.
       The test: `few, many = _grant_reads(world, 2), _grant_reads(world, 8)`; assert `few == many` and `many <= 3`.
       The listener counts cursor executions on that engine, not `db.execute` calls, so every read of the request's session is seen; the filter keeps the login queries out.
     - `test_batched_grants_match_the_single_project_grant(world: Any) -> None`: `_projects()`, then through `world.db(work)`:
       - seed one extra row first: `TeamMembership(team_id="team-org-a", user_id="alice", role="viewer")`, so a default-team membership lower than the org role (admin) is covered;
       - projects: `project_registry.load_projects()` plus hand-built dicts that reach every branch: `{"org_id": "org-a"}` (no `team_id`, default-team path), `{"team_id": "team-x"}` (no `org_id`), `{"org_id": "org-a", "team_id": ""}`, `{"org_id": "org-a", "team_id": "no-such-team"}`, and `{"org_id": "org-a", "team_id": "team-org-b"}` (a team of another org, the anti-widening case);
       - principals: `{"id": "alice"}`, `{"id": "mel"}`, `{"id": "vera"}`, `{"id": "bob"}`, `{"id": "removed"}` (team-x membership, no org membership), `{"id": "inactive"}`, `{"id": "alice", "org_id": "org-a", "scopes": ["api"]}` (a key bound to its org), `{"id": "alice", "org_id": "org-b"}` (bound to another org), `{"scoped_service": True, "org_id": "org-a", "scopes": ["project:read"]}`, `{"scoped_service": True, "org_id": "org-b", "scopes": ["project:read"]}` (a scoped service of another org), `{"scoped_service": True, "org_id": "org-a", "scopes": []}` and `{}`;
       - for each principal assert `await _team_grants(principal, projects, s) == {pid: await _team_grant(principal, p, s) for pid, p in projects.items()}`, and assert once that the expected side is not all `(None, None)` so the comparison is not vacuous. Import both from `server.routes.project_authz`.
     - `test_two_default_teams_only_hide_projects_without_a_team(world: Any, caplog: pytest.LogCaptureFixture) -> None`: through `world.db`, add a second default team to org-a (`Team(id="team-dup", org_id="org-a", name="Dup", slug="dup", is_default=True)`), then call `_team_grants({"id": "alice"}, {"none": {"org_id": "org-a"}, "explicit": {"org_id": "org-a", "team_id": "team-x"}, "default": {"org_id": "org-a", "team_id": "team-org-a"}}, s)`. Assert `none` is `(None, None)`, `explicit` is `("member", "team-x")`, `default` is `("admin", "team-org-a")`, and that `caplog` holds a warning that names `org-a`.
   - `apps/web-server/tests/test_questions_mcp.py`, the fixture at about lines 61-68: keep the `_team_grant` stub (single-project checks still use it) and add a `_team_grants` stub beside it that returns, for every project id, what the existing stub returns for that project: `{pid: await team_grant(principal, project, _db) for pid, project in projects.items()}`; `monkeypatch.setattr(project_authz, "_team_grants", team_grants)`. Its db is a mock, so the real batch cannot run there.
   - Run the file before the server change and record the failure for the `- 1 red:` Evidence line. Expected: the count test fails with 12 against 48; the two grant tests fail on the import of `_team_grants`. To get the count failure on its own, run `-k grant_reads` first.
   - `apps/web-server/server/routes/project_authz.py`: D1, D2, the `accessible_project_ids` body and D4 from the decisions above.
   - `apps/web-server/server/routes/projects.py`: D3.
   → verify by (from the worktree root):
   ```bash
   V=/mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider -o asyncio_mode=auto \
     apps/web-server/tests/test_project_list_role.py apps/web-server/tests/test_user_grants_read.py \
     apps/web-server/tests/test_tenancy.py apps/web-server/tests/test_projects_registry_api.py \
     apps/web-server/tests/test_project_authz_route_table.py apps/web-server/tests/test_project_tenant_check.py \
     apps/web-server/tests/test_questions_mcp.py tests/test_mcp_stdio_list_projects.py
   $V/python scripts/cq_ratchet.py --base origin/dev --ruff $V/ruff --config standards/ruff.toml --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   $V/python scripts/cq_ratchet.py --tool mypy --base origin/dev --mypy $V/mypy --config standards/mypy.ini --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   $V/ruff format --check apps/web-server/server/routes/project_authz.py apps/web-server/server/routes/projects.py apps/web-server/tests/test_project_list_role.py
   grep -rnw project_roles apps/web-server/server
   ```
   Expected: all tests pass, both ratchets report no regressed file, the format check is clean, and the last `grep` prints nothing (`-w` does not match `visible_project_roles`).
   Deps: none
   Traps:
   - The machine is loaded: run only the files above, not the whole suite. Set `TMPDIR=/tmp/claude-1000/s/923992629301/scratchpad` if tmp space complains.
   - Use the backend venv (`$V`) with `-o asyncio_mode=auto` for every test file, `test_project_tenant_check.py` included.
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

- Step 1: two existing tests named the function the list route used to call, so they could not pass unchanged as the plan expected. `test_tenancy.py` patched `server.routes.projects.accessible_project_ids`; its helper now patches `visible_project_roles` with every project as `owner` (the same "all visible" stub). `test_project_authz_route_table.py` lists the symbols that count as a project guard; `visible_project_roles` is added to `PROJECT_AUTHZ_PRIMITIVES` next to `accessible_project_ids`, which is now a filter over it. No assertion in either file changed.
- Step 1: `apps/web-server/tests/test_project_tenant_check.py` cannot be collected on the backend venv (`Server.__init__() got an unexpected keyword argument 'on_list_tools'`, the venv's stale `mcp` package), so it ran on the web-server venv as in the #3905 plan. Every other file ran on the backend venv with `-o asyncio_mode=auto`.
- Step 1: the team resolution of `_team_grants` lives in a private helper, `_resolved_teams`, and the row maps are built with `dict(rows.tuples().all())`: the strict ruff ratchet counted PLR0912, PLW2901 and C416 for the single-function form. The queries and the rules are the ones in the decisions; query 3 takes its org ids from the resolved projects.
- Step 1: the new tests reach `_team_grant` and `_team_grants` as attributes of `project_authz` instead of importing the names, so the red run fails on the count (12 against 48) and not on an import error for the whole file.
- Step 1 (diff review N1): the count test asserts `0 < many <= 3` instead of `many <= 3`, so a listener that misses the engine cannot pass with zero reads.
- Step 1 (CI, after the first push): three tests in `tests/test_mcp_stdio_task_access.py` failed with `TypeError: 'FakeResult' object is not iterable`, in the backend job and in both postgres P1 jobs (which rerun the suite). Their fake sessions return one scalar per query, which is what `_team_grant` reads; the batched read iterates rows. An autouse fixture in that file now resolves `_team_grants` through `_team_grant` per project, the same stand-in `test_questions_mcp.py` uses, so those tests keep checking the list filtering against their fakes. The batched read itself is tested on a real database in `test_project_list_role.py`. This file was outside the focused set the plan ran locally.
- Step 1 (CI): the mypy ratchet in CI counted 8 errors for `project_authz.py` against 7 on the base, where the local ratchet run reported no regression. The extra error was a reused loop variable in `_resolved_teams` (`team_id`, typed `str` by the teams query, then assigned `Any | None`). The second loop now uses its own names; a direct `mypy --strict` run on the file shows 7 errors.

## Evidence

- 1: `pytest apps/web-server/tests/test_project_list_role.py apps/web-server/tests/test_user_grants_read.py apps/web-server/tests/test_tenancy.py apps/web-server/tests/test_projects_registry_api.py apps/web-server/tests/test_project_authz_route_table.py apps/web-server/tests/test_questions_mcp.py tests/test_mcp_stdio_list_projects.py` → 142 passed
- 1: `pytest -o asyncio_mode=auto apps/web-server/tests/test_project_tenant_check.py` (web-server venv) → 22 passed
- 1: `scripts/cq_ratchet.py --base origin/dev` (ruff) → 3 changed files, 0 regressed; (mypy) → 3 changed files, 0 regressed
- 1: `ruff format --check` on the six changed Python files → already formatted
- 1: `pytest tests/test_mcp_stdio_task_access.py apps/web-server/tests/test_project_list_role.py apps/web-server/tests/test_questions_mcp.py` (after the CI fix) → 40 passed
- 1: `mypy --strict --config-file standards/mypy.ini apps/web-server/server/routes/project_authz.py` (after the CI fix) → 7 errors, the base count
- 1 red: `pytest apps/web-server/tests/test_project_list_role.py` (before the server change) → 3 failed, 7 passed: AssertionError: 12 grant reads for 2 projects, 48 for 8; AttributeError: module 'server.routes.project_authz' has no attribute '_team_grants' (twice)
- O1: `pytest apps/web-server/tests/test_project_list_role.py` → 10 passed: test_grant_reads_do_not_grow_with_the_project_count sees the same count for 2 and 8 projects, at most 3
- O2: `pytest apps/web-server/tests/test_project_list_role.py` → 10 passed: the seven existing cases unedited, the batch equals _team_grant for 12 principals over the shared world's projects and five hand-built ones, and two default teams hide only the project without a team
- O3: `grep -rnw project_roles apps/web-server/server` → no match; mypy ratchet 0 regressed

## Review triage

- claude-plan r1: 7 findings
- claude-plan r1 F1 [blocker] test_questions_mcp.py stubs _team_grant with a mock db and breaks on the batched path => fixed (plan)
- claude-plan r1 F2 [blocker] the equivalence test does not reach the new branches or the anti-widening case => fixed (plan)
- claude-plan r1 F3 [blocker] the corrupt-data rule must be stated as default-team resolution only, and tested with two default teams => fixed (plan)
- claude-plan r1 F4 the spec's reason for rejecting the wrapper is wrong (the cost is a 500 turning into a 404 in require_project_role), and organizations.py:1182 has the same per-project loop => fixed (plan); the organizations.py loop is deferred: #2337
- claude-plan r1 F5 O3's check should use grep -rnw project_roles => fixed (plan)
- claude-plan r1 F6 attach the query listener to the test world's engine, not the global Engine class => fixed (plan)
- claude-plan r1 F7 use the backend venv with -o asyncio_mode=auto for all test files => fixed (plan)
- claude-diff r1: 3 findings
- claude-diff r1 F1 count test has no lower bound, so a missed listener passes vacuously => fixed (5ecd8a1a)
- claude-diff r1 F2 tenant_check evidence omits -o asyncio_mode=auto => fixed (5ecd8a1a)
- claude-diff r1 F3 accessible_project_ids now raises KeyError for an unknown role on every path => rejected: every caller passes a literal role; stricter is fine
- claude-diff r2: 2 findings
- claude-diff r2 F1 the autouse _team_grants stub copies the one in test_questions_mcp.py and could be a shared fixture => rejected: style only
- claude-diff r2 F2 the stub is autouse and also covers tests that never reach the list path => rejected: it delegates to the real _team_grant, so it does no harm
