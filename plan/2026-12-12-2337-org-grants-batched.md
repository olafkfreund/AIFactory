---
status: approved
issue: 2337
spec: spec/2026-12-12-2337-org-grants-batched.md
tiers:
  1: "heavy — authz: changes how the roles a service key reads for another system are computed (manager-executed, small, with an equivalence check)"
reviewers:
  - claude (plan) # the step is heavy, so the plan gets a review (manager, Opus)
  - claude (diff) # manager's diff review against this plan
files:
  - apps/web-server/server/routes/organizations.py
  - apps/web-server/tests/test_user_grants_read.py
  - plan/2026-12-12-2337-org-grants-batched.md
dependencies: []
---

# Plan: the org grants read reads team grants once, not per project

AIFactory, branch `perf/2337-org-grants-batched`, written on top of PR #2339 (`perf/2336-project-list-one-pass`, head `c9f6b225`), which adds `_team_grants`. It merges after #2339; merge `origin/dev` into the branch once that is in (no force-push). The PR says `Closes #2337`.

## Decisions carried from the spec

- Problem: `read_grants` (`apps/web-server/server/routes/organizations.py`, the loop at about lines 1178-1188) calls `_team_grant` once per project of the org. Measured on this branch's base: 6 grant reads for 2 projects, 24 for 8.
- **D1** Replace the loop with one batched call. Inside the existing `if membership is not None:` block, after `org_admin = ...`:
  - `listed = {project["id"]: {"org_id": org_id, "team_id": project["team_id"]} for project in await project_store.aregistry(org_id, include_archived=False) if tenant_matches(project["tenant_id"], key.tenant_id)}`;
  - `grants = await _team_grants({"id": user_id, "org_id": org_id}, listed, db)`;
  - `projects = sorted(({"id": project_id, "role": role} for project_id, (role, _) in grants.items() if role is not None and _role_level(role) >= ROLE_LEVELS["viewer"]), key=lambda project: project["id"])`.
  The principal, the per-project dict, the filter and the sort are the ones the loop uses today. `projects` keeps its type `list[dict[str, str]]`.
- **D2** The import `from .project_authz import _team_grant` (line 57) becomes `from .project_authz import _team_grants`. `_team_grant` has no other use in this file.
- `_team_grant` and `_team_grants` are not changed. Nothing else in `read_grants` changes: the service-key gate, the 422 path, the `last_used_at` update, the audit event, the response.
- Accepted behaviour change on corrupt data only (decided in #2336): an org with more than one default team and a project whose stored `team_id` is null gives that project no grant and a warning, where the loop raises (a 500) today.
- Not in this task: a public wrapper in `project_authz`, a cache, a schema change.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 The number of team-grant queries behind the grants read does not depend on the number of projects: the same count for 2 and for 8 projects, more than 0 and at most 3 | new test test_grant_reads_do_not_grow_with_the_project_count in test_user_grants_read.py | pre-merge |
| O2 The response is the same as before: for every case in test_user_grants_read.py, unchanged, and equal to what _team_grant gives per project | the existing tests of test_user_grants_read.py unedited, plus new test test_the_grants_read_matches_the_single_project_grant | pre-merge |

## Steps

1. Red first, then D1 and D2.
   - `apps/web-server/tests/test_user_grants_read.py`: add two tests at the end. Do not edit the existing tests or the `world` fixture.
     - `test_grant_reads_do_not_grow_with_the_project_count(world: Any) -> None`, with a local helper `_grant_reads(world: Any, count: int) -> int`:
       - `project_registry.save_projects({f"p-{i:02d}": {"path": f"/srv/p{i}", "name": f"p{i}", "org_id": "org-a"} for i in range(count)})`;
       - mint the key before listening: `headers = _bearer(world.mint(name=f"count-{count}")["key"])` (a distinct name per call);
       - `engine = db_engine.async_session_factory.kw["bind"].sync_engine` (the world's engine; `db_engine` is already imported in this file); `sqlalchemy.event.listen(engine, "before_cursor_execute", fn)` counting statements that contain `FROM teams`, `FROM team_memberships` or `FROM org_members`; `event.remove` in a `finally`;
       - `POST GRANTS` with `json=ALICE`; assert status 200 and `len(response.json()["projects"]) == count`; return the count.
       The test: `few, many = _grant_reads(world, 2), _grant_reads(world, 8)`; assert `few == many` and `0 < many <= 3`.
       The route's own membership lookup reads `FROM users JOIN org_members`, which the filter does not match, so the count holds only grant reads (measured today: 6 and 24).
     - `test_the_grants_read_matches_the_single_project_grant(world: Any) -> None`: `_projects()`; through `world.db`, add `TeamMembership(team_id="team-x", user_id="vera", role="viewer")` and `TeamMembership(team_id="team-org-a", user_id="alice", role="viewer")` (a default-team membership below alice's org role). Then for each of `alice`, `mel`, `vera`:
       - expected, through `world.db`: for each project of `await project_store.aregistry("org-a", include_archived=False)`, `role, _ = await project_authz._team_grant({"id": user, "org_id": "org-a"}, {"org_id": "org-a", "team_id": project["team_id"]}, s)`; keep `{"id": project["id"], "role": role}` when `role is not None and ROLE_LEVELS.get(role, -1) >= ROLE_LEVELS["viewer"]`; sort by id;
       - actual: `POST GRANTS` with that user's email (`Alice@x.test`, `mel@x.test`, `vera@x.test`) and a key from `world.mint(name=...)`; assert `response.json()["projects"] == expected`.
       Assert once that some expected list is not empty and that alice's role on `p-a` is `viewer` (the team row wins over the org role), so the comparison is not vacuous. Import `project_authz` from `server.routes` and `ROLE_LEVELS` from `server.utils.roles`; reach `_team_grant` as `project_authz._team_grant`.
   - Run the file before the server change and record the failure for the `- 1 red:` Evidence line. Expected: the count test fails with 6 against 24; the equivalence test passes already (it pins today's behaviour) and must still pass afterwards.
   - `apps/web-server/server/routes/organizations.py`: D1 and D2.
   → verify by (from the worktree root):
   ```bash
   V=/mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider -o asyncio_mode=auto \
     apps/web-server/tests/test_user_grants_read.py apps/web-server/tests/test_project_list_role.py
   $V/python scripts/cq_ratchet.py --base origin/dev --ruff $V/ruff --config standards/ruff.toml --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   $V/python scripts/cq_ratchet.py --tool mypy --base origin/dev --mypy $V/mypy --config standards/mypy.ini --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   $V/ruff format --check apps/web-server/server/routes/organizations.py apps/web-server/tests/test_user_grants_read.py
   grep -nw _team_grant apps/web-server/server/routes/organizations.py
   ```
   Expected: all tests pass, both ratchets report no regressed file, the format check is clean, and the last `grep` prints nothing.
   Deps: none
   Traps:
   - `apps/web-server/tests/test_service_keys_registry.py` is not in the gate: it cannot be set up on this venv (stale `mcp` package) and it only calls `_team_grant` directly, which this plan does not change.
   - The machine is loaded: run only the files above. Set `TMPDIR=/tmp/claude-1000/s/923992629301/scratchpad` if tmp space complains.
   - Keep the import relative and only swap the name: a new absolute or relative import line changes the strict-ruff count for `organizations.py`.
   - `test_user_grants_read.py` has untyped legacy tests; the two new functions and the helper need full annotations so the mypy ratchet count for the file does not rise.
   - `world.mint` creates a service key by name; reuse of a name within one test may be refused, so give each call its own `name`.
   - `test_project_list_role.py` and other files import `world`, `_projects`, `_bearer`, `USER_KEY` from this file; do not rename or move them.
   - While #2339 is not on `dev`, the ratchet against `origin/dev` also counts #2339's files; they must stay flat, and only `organizations.py` and the test file are ours.
   - Commit with `--no-verify`; stage only the files in `files:` and check `git status` first.

## Post-merge

None. No deploy or configuration is part of this plan.

## Tests

The commands under step 1: tests green, both ratchets clean, format clean, no `_team_grant` left in `organizations.py`.

## Rollback

Revert the merge commit. No data or schema is touched.

## Deviations

None yet.

## Evidence

- 1: `pytest apps/web-server/tests/test_user_grants_read.py apps/web-server/tests/test_project_list_role.py` → 32 passed
- 1: `scripts/cq_ratchet.py --base origin/dev` (ruff) → 8 changed files, 0 regressed; (mypy) → 8 changed files, 0 regressed
- 1: `ruff format --check` on organizations.py and test_user_grants_read.py → already formatted
- 1 red: `pytest apps/web-server/tests/test_user_grants_read.py` (before the server change) → 1 failed, 21 passed: AssertionError: 6 grant reads for 2 projects, 24 for 8
- O1: `pytest apps/web-server/tests/test_user_grants_read.py` → 22 passed: test_grant_reads_do_not_grow_with_the_project_count sees the same count for 2 and 8 projects, more than 0 and at most 3
- O2: `pytest apps/web-server/tests/test_user_grants_read.py` → 22 passed: the twenty existing tests unedited, and the route equals _team_grant per project for alice, mel and vera

## Review triage

- claude-plan r1: 3 findings
- claude-plan r1 F1 [major] test_service_keys_registry.py cannot run on the gate's venv (stale mcp, 18 setup errors) and only calls _team_grant directly => fixed (plan)
- claude-plan r1 F2 [nit] no tenant or corrupt-data case in the equivalence test => rejected: no change needed; the existing tenant test covers it and the corrupt-data difference is accepted
- claude-plan r1 F3 [nit] mypy narrowing holds => rejected: no change needed
- claude-diff r1: 1 finding
- claude-diff r1 F1 two plan triage lines misstated the findings => fixed (b7ea41bf)
