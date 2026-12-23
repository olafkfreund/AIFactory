---
status: draft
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
  - apps/backend/conftest.py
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

- **O1.** A test run writes nothing under the developer's home folder, in all three test trees (`tests/`, `apps/web-server/tests/`, `apps/backend/`).
- **O2.** A test result no longer depends on what is in the developer's `~/.aifactory`.
- **O3.** A test fails if a tree stops using the temporary home.

## Design

Paths under home are fixed when modules are imported (`server/paths.py`
`AI_FACTORY_DIR`, `database/engine.py` `DATABASE_DIR`, `logging_config.py`
`LOG_DIR`, `phase_config.py` `_LLM_ENDPOINTS_DB_PATH`, `core/mcp_credentials.py`,
`services/skills_service.py`, `services/project_workspace_service.py`,
`routes/cli_accounts.py`, and the `Settings()` object in `server/config.py`). A
fixture runs too late. `HOME` must be set when the conftest itself is imported.

A new `temp_home.py` at the repo root does that once per process:

- makes a temporary folder, sets `HOME` and `USERPROFILE` to it, removes it at exit;
- removes `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`, `XDG_CACHE_HOME`,
  `CLAUDE_CONFIG_DIR`, `CODEX_HOME` and `GH_CONFIG_DIR`, which would point back at
  real folders;
- sets `APP_PROJECTS_DATA_DIR` and `APP_DATABASE_URL` to an empty string. Removing
  them is not enough: a `.env` file in the folder pytest runs from would fill them
  again. Empty wins over `.env`, and the default under the temporary home is used;
- sets `DOCKER_CONFIG` to the real `~/.docker` if unset, so `tests/docker/` keeps
  its registry login and Docker context.

Three conftests import it first: `tests/`, `apps/web-server/tests/` and a new
`apps/backend/`. Each adds the repo root with `sys.path.append` (not `insert`,
so nothing at the root can shadow a test module).

Tests already pass without the developer's git identity, as CI runners have none.

Rejected:

- A root `conftest.py`: not loaded for `pytest tests/`, because
  `tests/pytest.ini` makes `tests/` the top folder (checked with pytest 9.2.0).
- A per-test fixture: too late for the import-time paths.
- Redirecting single variables such as `APP_PROJECTS_DATA_DIR`: most paths come
  from `Path.home()` directly.

No `apps/backend` test writes under home today; its conftest is there because CI
runs that tree on its own and it would otherwise stay unprotected.

Risks, accepted and not handled:

- `DATABASE_URL` is left alone (the CI Postgres jobs need it). A developer who
  exports it still reaches that database.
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
| O3 a tree that stops using the temporary home fails a test | `tests/test_temp_home.py`, `apps/web-server/tests/test_temp_home_web.py` | pre-merge |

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
   `import pytest`) and in the new `apps/backend/conftest.py`. Add the two test
   files: each first asserts `"temp_home" in sys.modules` (a plain import would
   make the test pass by itself), then `Path.home() == Path(temp_home.HOME)` and
   `!= temp_home.REAL_HOME`; the web one also asserts that
   `server.paths.AI_FACTORY_DIR` and `server.database.engine.DATABASE_PATH` are
   under `temp_home.HOME`, and that `Settings()` stays there with a `.env` that
   names another folder → verify by the Tests section.
   Deps: 1
   Traps: the two test files need different names; `temp_home.py` must not
   import any product module.
   Skills: none

## Tests

Never run these with the real `HOME`. Make a throwaway one that plays the real
home, with `.aifactory/config.json` = `{"solo": {"enabled": true}}` and
`.aifactory/settings.json` = `{"autoBuildPath": ""}`. List its files with
checksums, then run with `HOME` set to it:

```
pytest -o asyncio_mode=auto tests/test_temp_home.py tests/test_profile_token_at_rest.py \
  tests/test_merger_lifespan_wiring.py tests/test_cli_integration_endpoints.py \
  tests/test_plan_review_gate_snapshot.py tests/test_project_workspace_cloning.py \
  tests/rmux/test_wrapper.py tests/test_github_env.py tests/test_lfs_push.py \
  apps/web-server/tests/test_temp_home_web.py \
  apps/web-server/tests/test_project_env_route.py
pytest apps/backend/agents
```

Expected: all pass, and the file list and checksums are unchanged. A prototype of
the helper (loaded with `-p`) gave 247 passed, 26 skipped and 1 failed (the step
1 test), with the home unchanged.

## Rollback

Revert the commit. Test code only; no data or deployment is touched.

## Deviations

None yet.

## Evidence

## Review triage
