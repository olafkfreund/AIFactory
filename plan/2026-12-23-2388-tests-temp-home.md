---
status: approved
issue: 2388
tiers:
  1: "light — one assertion setup in one test, existing check"
  2: "standard — new test-only helper loaded by three conftests, with regression tests"
reviewers:
  - codex (plan)  # one read-only review of the draft; not every step is light
  - codex (diff)  # another provider than the implementer
files:
  - plan/2026-12-23-2388-tests-temp-home.md
  - temp_home.py
  - tests/conftest.py
  - tests/test_temp_home.py
  - tests/rmux/test_wrapper.py
  - tests/docker/conftest.py
  - apps/backend/conftest.py
  - apps/backend/core/test_temp_home_backend.py
  - apps/web-server/tests/conftest.py
  - apps/web-server/tests/test_temp_home_web.py
dependencies: []
---

# Plan: the test suite uses its own home folder (#2388)

## Why

Running the tests changes the developer's real `~/.aifactory`. Reproduced on
`2efb0d76` with a throwaway folder playing the real home:

- `config.json` `solo.enabled` went from `true` to `false`
  (`tests/test_profile_token_at_rest.py`, through `_mirror_to_global_config`).
- An empty `autoBuildPath` in `settings.json` was filled with the checkout under
  test (tests that run the startup code in `server/main.py`).
- `data.db` got 2 `audit_logs` rows (`task.create`) and 3 `project_settings`
  rows (`apps/web-server/tests/test_project_env_route.py`).
- `.token`, `.jwt_secret`, `logs/*.log` and `skills-cache.json` were written.
- With solo mode on in the real `config.json`,
  `test_resume_solo_comes_from_source_not_worktree_metadata` fails
  (`'SOLO_PROMPT' == 'PLANNER_PROMPT'`).

## Proposed outcome

- **O1.** AIFactory code run by the tests writes nothing under the developer's home folder, in all three test trees (`tests/`, `apps/web-server/tests/`, `apps/backend/`). pytest itself and third-party plugins start earlier and are not covered.
- **O2.** A test result no longer depends on what is in the developer's `~/.aifactory`.
- **O3.** A test fails if any one of the three trees stops using the temporary home.

## Design

Paths under home are fixed when modules are imported (`server/paths.py`
`AI_FACTORY_DIR`, `database/engine.py` `DATABASE_DIR`, `logging_config.py`
`LOG_DIR`, `phase_config.py` `_LLM_ENDPOINTS_DB_PATH`, `core/mcp_credentials.py`,
`services/skills_service.py`, `services/project_workspace_service.py`,
`routes/cli_accounts.py`, and the `Settings()` object in `server/config.py`). A
fixture runs too late. `HOME` must be set when the conftest itself is imported.

A new `temp_home.py` at the repo root does that once per process:

- makes a temporary folder and sets `HOME` and `USERPROFILE` to it. Only the
  process that made it removes it at exit (checked by process id), so a forked
  child cannot;
- removes `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`, `XDG_CACHE_HOME`,
  `CLAUDE_CONFIG_DIR`, `CODEX_HOME` and `GH_CONFIG_DIR`;
- removes every variable that starts with `AIFACTORY_`, `APP_`, `FACTORY_` or
  `GRAPHITI_`, and `DATABASE_URL` and `PROJECT_WORKSPACE_ROOT`, when its value
  contains the real home path (for example `APP_SKILLS_PATH` or a SQLite
  `DATABASE_URL`). The Postgres URL of the CI jobs has no such path and stays;
- sets `APP_PROJECTS_DATA_DIR` and `APP_DATABASE_URL` to an empty string. Removing
  them is not enough: a `.env` file in the folder pytest runs from would fill them
  again. Empty wins over `.env`, and the default under the temporary home is used.

`tests/docker/conftest.py` sets `DOCKER_CONFIG` to the real `~/.docker` if unset:
only those tests need the registry login and the Docker context.

Three conftests import it first: `tests/`, `apps/web-server/tests/` and a new
`apps/backend/`. Each adds the repo root with `sys.path.append` (not `insert`,
so nothing at the root can shadow a test module).

Tests already pass without the developer's git identity, as CI runners have none.

Rejected:

- A root `conftest.py`: not loaded for `pytest tests/`, because
  `tests/pytest.ini` makes `tests/` the top folder (checked with pytest 9.2.0).
- A launcher that sets `HOME` before Python starts: it would also cover plugins,
  but not a plain `pytest tests/x.py`, which is how the damage was done.
- A per-test fixture: too late for the import-time paths.
- Redirecting single variables such as `APP_PROJECTS_DATA_DIR`: most paths come
  from `Path.home()` directly.

No `apps/backend` test writes under home today; its conftest is there because CI
runs that tree on its own and it would otherwise stay unprotected.

Risks, accepted and not handled:

- A `DATABASE_URL` that does not point into the home, such as a developer's own
  Postgres, is still used. The CI Postgres jobs depend on that.
- A live test that used the default `~/.kube/config` now needs `KUBECONFIG`
  exported. `gvisor-smoke.yml` already sets it.
- Python or Node installed through home-based shims (pyenv, `pip --user`) may not
  be found by a subprocess. CI uses a venv.

TFactory and PFactory have the same test layout and the same import-time paths
(`~/.tfactory`, `~/.pfactory`), so the same small file fits each. They are not
part of this change; no shared package is needed.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 nothing written under the developer's home | step 2 before/after listing of a throwaway home is identical | pre-merge |
| O2 results do not depend on the developer's files | `TestPostPlannerGate` passes with solo mode on in that home | pre-merge |
| O3 a tree that stops using the temporary home fails a test | one isolation test per tree, each run in its own pytest process | pre-merge |

## Steps

1. `tests/rmux/test_wrapper.py:78-82` `test_never_returns_slash_tmp`: add
   `monkeypatch.setenv("HOME", "/home/someone")` before the call. It fails when
   `HOME` is under `/tmp` (today with `HOME=$(mktemp -d)`, and after step 2),
   although the code under test is right → verify by
   `HOME=$(mktemp -d) pytest tests/rmux/test_wrapper.py`.
   Deps: none
   Traps: none
   Skills: none
2. Add `temp_home.py` at the repo root (as in Design; export `REAL_HOME` and
   `HOME`). Import it in `tests/conftest.py` (above the line that adds
   `apps/backend` to `sys.path`), in `apps/web-server/tests/conftest.py` (above
   `import pytest`) and in the new `apps/backend/conftest.py`. Set
   `DOCKER_CONFIG` in `tests/docker/conftest.py`. Add one isolation test per tree
   (`tests/test_temp_home.py`, `apps/web-server/tests/test_temp_home_web.py`,
   `apps/backend/core/test_temp_home_backend.py`): each first asserts
   `"temp_home" in sys.modules` (a plain import would make the test pass by
   itself), then `Path.home() == Path(temp_home.HOME)` and
   `!= temp_home.REAL_HOME`. The web one also asserts that
   `server.paths.AI_FACTORY_DIR` and the engine's active `DATABASE_URL` are under
   `temp_home.HOME`, and that `Settings()` stays there with a `.env` that names
   another folder. The first one also covers, in a child process: a SQLite
   `DATABASE_URL` and an `APP_SKILLS_PATH` in the old home are dropped, a Postgres
   URL is kept, and a forked child that exits normally leaves the folder in
   place → verify by the Tests section.
   Deps: 1
   Traps: the three test files need different names; `temp_home.py` must not
   import any product module.
   Skills: none

## Tests

Never run these with the real `HOME`. For each run make a fresh throwaway folder
that plays the real home, with `.aifactory/config.json` =
`{"solo": {"enabled": true}}`, `.aifactory/settings.json` =
`{"autoBuildPath": ""}` and a small SQLite file. List its files with checksums
before and after. Each line is its own pytest process, as in CI:

1. O2, first and alone: `pytest tests/test_plan_review_gate_snapshot.py`
2. `pytest -o asyncio_mode=auto tests/test_temp_home.py
   tests/test_profile_token_at_rest.py tests/test_merger_lifespan_wiring.py
   tests/test_cli_integration_endpoints.py tests/test_project_workspace_cloning.py
   tests/rmux/test_wrapper.py tests/test_github_env.py tests/test_lfs_push.py`,
   with `DATABASE_URL` naming the SQLite file
3. `pytest apps/web-server/tests/test_temp_home_web.py
   apps/web-server/tests/test_project_env_route.py`, with the same `DATABASE_URL`
4. `pytest apps/backend/core/test_temp_home_backend.py apps/backend/agents`
5. the three isolation tests, each alone; each must fail when its conftest import
   is removed

Expected: all pass, and files and checksums are unchanged. Then the full suites,
in the same way. CI runs `tests/docker/` with a registry login; locally it needs
one too.

## Rollback

Revert the commit. Test code only; no data or deployment is touched.

## Deviations

- Step 2: `apps/web-server/tests/conftest.py` also appends `apps/backend` to
  `sys.path`. Its fixtures import services that need `core`, so a web test file
  run alone failed at setup unless another file had added the path first. The
  isolation test must be able to run alone.

- Step 2: the helper is `scripts/temp_home.py`, not a file at the repo root. The
  root is outside every lint scope, and `test_ruff_scope_covers_the_tree.py`
  refuses a Python file there.
- Step 2: `DATABASE_URL` is kept only when it is a Postgres URL and is set to an
  empty string otherwise. A `.env` file in `apps/backend`, or a relative SQLite
  path, still led to a real database (Codex diff review). `DEBUG_LOG_FILE` is
  removed too.
- Step 2: `DOCKER_CONFIG` is set by a session fixture in `tests/docker/`, not when
  its conftest is imported, so other tests do not get it.
- `apps/backend/runners/github/test_gh_client.py` (not in `files:`): its timeout
  test needed a logged-in `gh`, which it found in the real home. It now uses a
  slow stand-in.

## Evidence

- 1: `HOME=$(mktemp -d) pytest tests/rmux/test_wrapper.py` → all passed
- 2: `pytest tests/test_temp_home.py`, `pytest apps/web-server/tests/test_temp_home_web.py`, `pytest apps/backend/core/test_temp_home_backend.py` → all passed, each alone
- O1: `the test commands of the plan, each with a stand-in home` → files and checksums unchanged in all seven runs
- O2: `pytest tests/test_plan_review_gate_snapshot.py` with solo mode on in the stand-in home → 18 passed
- O3: `the three isolation tests with the conftest imports removed` → 3 failed

## Review triage

- codex-plan r1: 6 findings
- codex-plan r1 F1 an exported SQLite DATABASE_URL still reaches the real database => fixed (plan/2026-12-23-2388-tests-temp-home.md)
- codex-plan r1 F2 the isolation tests share one process and the backend tree has none => fixed (plan/2026-12-23-2388-tests-temp-home.md)
- codex-plan r1 F3 plugins load before the conftest => fixed (plan/2026-12-23-2388-tests-temp-home.md)
- codex-plan r1 F4 every test gets the real Docker configuration, and APP_SKILLS_PATH is missed => fixed (plan/2026-12-23-2388-tests-temp-home.md)
- codex-plan r1 F5 a forked child could remove the folder => fixed (plan/2026-12-23-2388-tests-temp-home.md)
- codex-plan r1 F6 the solo mode check runs after a test that can change its input => fixed (plan/2026-12-23-2388-tests-temp-home.md)
- codex-diff r1: 6 findings
- codex-diff r1 F1 [blocker] a .env file in apps/backend restores the real database => fixed (scripts/temp_home.py)
- codex-diff r1 F2 [blocker] a relative SQLite path is not recognised => fixed (scripts/temp_home.py)
- codex-diff r1 F3 every test gets the real Docker configuration => fixed (tests/docker/conftest.py)
- codex-diff r1 F4 the Docker conftest can hide a missing import in tests/conftest.py => fixed (tests/docker/conftest.py)
- codex-diff r1 F5 DEBUG_LOG_FILE still leads to the real home => fixed (scripts/temp_home.py)
- codex-diff r1 F6 the child-process checks do not run on Windows => fixed (tests/test_temp_home.py)
