---
status: draft
issue: 2385
spec: spec/2026-12-23-2385-merge-ignores-pause.md
tiers:         # every implementation step
  1: "heavy - concurrency: a pause can land while the watcher or the merger is publishing"
  2: "heavy - concurrency: a pause can land during the push or credential setup"
  3: "heavy - security and concurrency: decides whether a merge by number goes ahead"
reviewers:
  - codex     # plan review
  - codex     # diff review
files:
  - apps/web-server/server/services/pr_endgame.py
  - apps/web-server/server/services/completion_orchestration.py
  - apps/web-server/server/services/merger.py
  - apps/web-server/server/routes/pr.py
  - apps/web-server/server/routes/github.py
  - apps/web-server/server/services/pr_data_service.py
  - apps/web-server/tests/test_pause_publish_guard.py     # new
  - tests/test_pr_endpoints.py
  - plan/2026-12-23-2385-merge-ignores-pause.md
dependencies: []
---

# Plan: a paused task is not merged, pushed or given a pull request

One guard: `services/question_guards.require_unpaused(spec_dir)` (409 when
`reviewReason` is `needs_input`, `plan_review` or `approval_rejected`, or the
state cannot be read). It runs directly before each command that publishes,
after credentials are ready (`before_run`, as `services/gh.py:run_gh_command`
already does). No new state, setting or lock.

Accepted limits: a pause written after the GitHub command starts is not
stopped; a refused conflict push uses up the one conflict cycle, so a person
takes that pull request; a same-named branch from a fork is refused too; a
branch pushed again under a name that is neither recorded nor ends in the spec
id matches no task. Not changed: the post-merge revert pull request, Recover,
`run.py --merge`, build-branch pushes, Copilot dispatch (its own issue).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 The automatic path does not merge a paused task; the pull request stays open | `test_endgame_does_not_merge`, `test_endgame_merges_after_the_pause_is_lifted` | pre-merge |
| O2 The automatic path and the merger do not push, open or ready a pull request for a paused task | `test_endgame_opens_no_pr`, `test_endgame_conflict_push_is_refused`, `test_fix_push_is_refused`, `test_adopted_pr_is_not_marked_ready`, `test_merger_opens_no_pr` | pre-merge |
| O3 Merging by number answers 409 for a paused task's pull request, on every provider | `test_merge_by_number`, `test_merge_by_number_across_projects`, `test_merge_by_number_provider_path` | pre-merge |
| O4 Create-pr answers 409 and opens nothing for a task paused at any time before the command | `test_create_pr_late_pause` | pre-merge |
| O5 An unreadable pause state counts as paused | the `unreadable` cases of the tests above | pre-merge |
| O6 Unpaused tasks and pull requests of no task behave as before | the 200 cases of the merge tests and the existing tests under Tests | pre-merge |

## Steps

Paths are under `apps/web-server/server/`; lines are at `12253cf3`. The tests go
in the new `apps/web-server/tests/test_pause_publish_guard.py`, written first in
each step. Drafts, if still there: `wave/aif2385/test_pause_publish_guard.py`
(42 cases) and `wave/aif2385/apply.py` (the trial change) in the wave scratchpad.

1. Background paths.
   - `services/pr_endgame.py`: `_default_runner` (:79) takes `before_run` and
     calls it inside `project_github_env`. New `pause_checked(spec_dir,
     runner=_default_runner)`: for the default runner a
     `partial(_default_runner, before_run=...)`, else a wrapper that checks and
     calls it. `push_with_lfs` (:94) must still pass the LFS timeout to the
     partial (compare `getattr(runner, "func", runner)`).
   - `watch_and_finish` (:1683): at the top of each poll (:1739), if paused,
     `continue` (no verdict, fixer, push or merge). Merge (:1835, `merge_pr`
     with its update-branch and retry) and conflict force-push (:1871) get the
     guarded runner; on 409, `continue`. `fix_fn` false while paused (:1765):
     `continue`. At the deadline, reason `paused_timeout`.
   - `_finish_adopted_pr` (:2340): `mark_pr_ready` gets the guarded runner; on
     409 sleep and `continue`. `run_pr_endgame` (:2560): `create_pr` gets it;
     on 409 return `{"ok": False, "reason": "paused"}`.
   - `services/completion_orchestration.py`: the review-fix push (:526) passes
     `pr_endgame.pause_checked(spec_dir)`; a `paused` result (~:675) removes
     `.pr_endgame_done`, as a QA-gate skip does.
   - `services/merger.py:_decide` (:430): guarded runner; catch `HTTPException`
     before `Exception` and raise `_SkipTask(f"paused:{exc.detail}")`.
     Each skip logs one line.
   - Verify: run the test file with `-k "endgame or adopted or fix_push or merger"`;
     today 14 of these fail.
   Deps: none
   Traps: the test fakes `pe.time` only (asyncio reads `time.monotonic` too);
   adopted-watcher tests must shrink `_POLL_INTERVAL_SECONDS` (not to 0) and
   `_MAX_POLL_MINUTES`, or they sleep 20 minutes.
   Skills: none
2. `routes/pr.py`: `require_unpaused(spec_dir)` before the push (:351) and after
   it, before the provider branch (:408, outside its `try`, which would swallow
   the 409); `before_run=partial(require_unpaused, spec_dir)` on the
   `gh pr create` call (:495). A branch already pushed stays pushed.
   - Verify: `-k create_pr`; today 5 cases fail.
   Deps: none
   Traps: none
   Skills: none
3. Merge by number.
   - `services/pr_data_service.py:merge_pr` (:397): take `before_run` and call
     `services.gh.run_gh_command`, not `_run_gh`, which would swallow the 409.
   - `routes/github.py:merge_pr` (:2403), after the project is resolved: read
     the head branch (`provider.fetch_pr(n).source_branch` when
     `_use_provider_api`, else `gh pr view n --json headRefName`). Any failure
     or an empty name: 409 `cannot check for a paused task: pull request lookup
     failed`.
   - New `_require_branch_unpaused(project_id, project_path, branch)`: look at
     `.aifactory/specs/*` of this project and of every project with the same
     `org_id` that serves the same repository (`_bound_github_repo`; for GitLab
     and Azure equal `gitProvider`, `gitRepo`, `gitUrl`, `gitBaseUrl`). Only
     specs `require_unpaused` refuses are compared. A branch matches when its
     last segment is the spec id, or it equals `recorded_branch`,
     `resolve_task_branch`'s answer (base: `current_branch`) or
     `task_metadata.json` `source_branch`. Any match raises its 409.
   - Call it after the lookup, and again just before the merge: as `before_run`
     on the `gh` path; before `await provider.merge_pr` on the provider path.
   - `tests/test_pr_endpoints.py`, class `TestMergePR` (~:611): five tests fail
     with the change (`squash_success`, `rebase_method`, `default_method_squash`,
     `invalid_method_400`, `gh_failure`): the head lookup is not faked (409),
     and the merge no longer goes through `_run_gh`. Add an autouse fixture that
     fakes `server.routes.github.run_gh_command` with a `headRefName`, and patch
     `pr_data_service.run_gh_command` instead of `_run_gh` in this class only.
   - Verify: `-k merge_by_number` (today 14 cases fail) and
     `tests/test_pr_endpoints.py`.
   Deps: none
   Traps: the code-quality ratchet counts per rule. Keep new imports in the top
   block (E402), name new parameters `project_id` (N803), mark local imports
   `# noqa: PLC0415` as the file does, add no unused `noqa` (RUF100). The new
   test file must be clean under `standards/ruff.toml` (F811 fixtures, ARG).
   Skills: none

## Post-merge

1. Nothing to run. It ships with the next AIFactory release.

## Tests

With a temporary HOME (the suite now sets one, `scripts/temp_home.py`):

- `pytest apps/web-server/tests/test_pause_publish_guard.py` passes.
- `test_pr_endgame*`, `test_qa_gate`, `test_merger`, `test_unreadable_control`,
  `test_merge_paused_guard`, `test_pr_paused_guard` in `apps/web-server/tests`
  pass with `--asyncio-mode=auto`; `tests/test_pr_endpoints.py`,
  `tests/test_lfs_push.py`, `tests/test_pr_endgame_conflict_loop.py` and
  `tests/test_completion_lands_via_merger.py` pass.
- `ruff check` and `ruff format --check` on the changed files.
- `python scripts/cq_ratchet.py --base origin/dev --paths 'apps/web-server/*.py'`
  (ruff with `standards/ruff.toml`, and `--tool mypy`): no regression.

## Rollback

Revert the commit. No data, schema or setting changes.

## Deviations

None yet.

## Evidence

None yet.

## Review triage

None yet.
