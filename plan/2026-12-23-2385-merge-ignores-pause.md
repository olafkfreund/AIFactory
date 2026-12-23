---
status: approved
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
  - apps/web-server/tests/test_merger.py
  - apps/web-server/tests/test_unreadable_control.py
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

This plan follows the spec as revised after the plan review; the spec is back at
`draft` and needs approval before this plan does.

Accepted limits: a pause written after the GitHub command starts is not
stopped; a refused conflict push uses up the one conflict cycle, so a person
takes that pull request; a review-fix commit still held when the watch ends or
the server restarts stays in the worktree until a person runs `git push` there;
a same-named branch from a fork is refused too; a branch pushed again under
another name matches no task; on GitLab and Azure, projects whose repository
settings differ in form, and merge requests from forks, see only exact matches.
Not changed: the post-merge revert pull request, Recover, `run.py --merge`,
build-branch pushes, Copilot dispatch (its own issue), the vendored providers.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 The automatic path does not merge a paused task; the pull request stays open | `test_endgame_does_not_merge`, `test_endgame_merges_after_the_pause_is_lifted`, `test_endgame_pause_between_merge_commands` | pre-merge |
| O2 The automatic path and the merger do not push, open or ready a pull request for a paused task | `test_endgame_opens_no_pr`, `test_endgame_conflict_push_is_refused`, `test_fix_push_held_by_a_pause`, `test_adopted_pr_is_not_marked_ready`, `test_a_paused_endgame_runs_again_after_resume`, `test_merger_opens_no_pr`, `test_merger_skips_an_unreadable_task` | pre-merge |
| O3 Merging by number answers 409 for a paused task's pull request, on every provider | `test_merge_by_number`, `test_merge_by_number_across_projects`, `test_merge_by_number_provider_path`, `test_merge_by_number_repository_identity`, `test_merge_by_number_branch_evidence` | pre-merge |
| O4 Create-pr answers 409 and opens nothing for a task paused at any time before the command | `test_create_pr_late_pause` | pre-merge |
| O5 An unreadable pause state counts as paused | the `unreadable` cases of the tests above | pre-merge |
| O6 Unpaused tasks and pull requests of no task behave as before | the 200 cases of the merge tests, `test_merge_by_number_invalid_method` and the existing tests under Tests | pre-merge |

## Steps

Paths are under `apps/web-server/server/`; lines are at `12253cf3`. The tests go
in the new `apps/web-server/tests/test_pause_publish_guard.py`, written first in
each step. Drafts, if still there: `wave/aif2385/test_pause_publish_guard.py`
(67 cases) and the trial change (`wave/aif2385/build.sh` applies `apply.py`,
`apply2.py`, `tests2.py`) in the wave scratchpad.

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
     guarded runner; on 409, `continue`. Around `fix_fn` (:1765): on
     `HTTPException`, `fix_cycles -= 1` and `continue`. At the deadline, reason
     `paused_timeout`.
   - `_finish_adopted_pr` (:2340): `mark_pr_ready` gets the guarded runner; on
     409 log, sleep and `continue`. `run_pr_endgame` (:2560): `create_pr` gets
     it; on 409 log and return `{"ok": False, "reason": "paused"}`.
   - `services/completion_orchestration.py:_fix_fn`: the push (:526) passes
     `pr_endgame.pause_checked(spec_dir)`; add `except HTTPException: raise`
     before the catch-all (:571). Keep `_pr_box["unpushed"]` from the fixer's
     return until the push ran; while set, skip `apply_correction` and only
     push. A `paused` result (~:675) removes `.pr_endgame_done`, as a QA-gate
     skip does.
   - `services/merger.py`: `_process_spec` (:457) catches
     `ControlUnreadableError` from `read_control`, logs and returns
     `_skip(task, "paused:unreadable")`. `_decide` (:430): guarded runner; catch
     `HTTPException` before `Exception` and raise `_SkipTask(f"paused:{exc.detail}")`.
   - Existing tests that assert the old behaviour and fail with the change:
     `test_merger.py::test_corrupt_control_stops_the_merger` (:989, expects a
     raise; assert the skip reason, keep its other asserts) and
     `test_unreadable_control.py::test_merger_sweep_continues_past_a_damaged_task`
     (:564, expects `sweep_error`; expect `paused:unreadable`).
   - Verify: `-k "endgame or adopted or fix_push or merger"`; today 20 fail.
   Deps: none
   Traps: the test fakes `pe.time` only (asyncio reads `time.monotonic` too);
   adopted-watcher tests must shrink `_POLL_INTERVAL_SECONDS` (not to 0) and
   `_MAX_POLL_MINUTES`, or they sleep 20 minutes.
   Skills: none
2. `routes/pr.py`: `_upload_and_push` (:58) takes `check` and calls it inside
   `project_github_env` before `lfs_upload` and again before `git push`; the
   route passes `partial(require_unpaused, spec_dir)`. Provider path (:408):
   `require_unpaused(spec_dir)` after the provider is built, immediately before
   `await provider.create_pr`. `gh pr create` (:495): `before_run`. Add
   `except HTTPException: raise` before the broad handlers around the push
   (:366) and the provider call (:437). A branch already pushed stays pushed.
   - Verify: `-k create_pr`; today 10 cases fail.
   Deps: none
   Traps: `test_pr_paused_guard.py:49` replaces `_upload_and_push`; keep the name.
   Skills: none
3. Merge by number.
   - `services/pr_data_service.py:merge_pr` (:397): take `before_run` and call
     `services.gh.run_gh_command`, not `_run_gh`, which would swallow the 409.
   - `routes/github.py:merge_pr` (:2403), after the project is resolved: on the
     `gh` path an invalid merge method returns 400 first. Then read the head
     branch (`provider.fetch_pr(n).source_branch` when `_use_provider_api`,
     else `gh pr view n --json headRefName,headRepository,headRepositoryOwner,url`).
     Any failure or an empty name: 409 `cannot check for a paused task: pull
     request lookup failed`.
   - New `_require_branch_unpaused(project_id, project_path, branch, repos)`:
     look at `.aifactory/specs/*` of this project and of every project with the
     same `org_id` whose `_bound_github_repo` is the same or in `repos` (the
     pull request's head and base), else whose `gitProvider`, `gitRepo`,
     `gitUrl`, `gitBaseUrl`, `gitOrg`, `gitProject` are all equal. Only specs
     `require_unpaused` refuses are compared.
   - A branch matches when it equals `recorded_branch` or `task_metadata.json`
     `source_branch`, or what `build_backend.task_repo_dir`'s checkout is on
     (base branches excepted). Only with neither of the first two recorded does
     a last segment equal to the spec id match. Any match raises its 409.
   - Call it after the lookup, and again just before the merge: as `before_run`
     on the `gh` path. Provider path: before `await provider.merge_pr`, and wrap
     the per-request `provider.fetch_pr` to call it after each read, because
     `AzureDevOpsProvider.merge_pr` reads the pull request again before its
     PATCH (:334-342). Do not edit the provider (vendored, drift-checked). Add
     `except HTTPException: raise` before the `except Exception` (:2428).
   - `tests/test_pr_endpoints.py`, class `TestMergePR` (~:611): five tests fail
     with the change (`squash_success`, `rebase_method`, `default_method_squash`,
     `invalid_method_400`, `gh_failure`): the head lookup is not faked (409),
     and the merge no longer goes through `_run_gh`. Add an autouse fixture that
     fakes `server.routes.github.run_gh_command` with a `headRefName`, and patch
     `pr_data_service.run_gh_command` instead of `_run_gh` in this class only.
   - Verify: `-k merge_by_number` (today 21 cases fail) and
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
  `test_merge_paused_guard`, `test_pr_paused_guard`, `test_task_branch` in
  `apps/web-server/tests`
  pass with `--asyncio-mode=auto`; `tests/test_pr_endpoints.py`,
  `tests/test_lfs_push.py`, `tests/test_pr_endgame_conflict_loop.py` and
  `tests/test_completion_lands_via_merger.py` pass.
- `ruff check` and `ruff format --check` on the changed files.
- `python scripts/cq_ratchet.py --base origin/dev --paths 'apps/web-server/*.py'`
  (ruff with `standards/ruff.toml`, and `--tool mypy`): no regression.

## Rollback

Revert the commit. No data, schema or setting changes.

## Deviations

After the Codex diff review:

- Step 3: the branch's tasks are looked up once, off the loop; the check before
  the merge only reads their pause state. A task folder that cannot be listed
  answers 409 on repositories in scope. The provider that read the pull request
  also merges it.
- Step 1: a review fix held by a pause is pushed before any newer verdict is
  read; the watcher keeps it, not only the callback.
- Step 2: every command of the LFS upload is checked, not only its start.
- `pr_endgame.py` now imports FastAPI, so the banned-constructs gate also reads
  its results: the create error carries a log reference, not the raw exception.
- Generated files not in `files:`: `docs/docs/compliance/autonomy-matrix.md` and
  `docs/static/compliance/autonomy-matrix.json` (one more import counted).

## Evidence

Temporary HOME, `--asyncio-mode=auto`. Red runs: the new test file on
`origin/dev` with a 20 s limit per test (two cases otherwise wait out the real
merge deadline): 52 failed, 15 passed or skipped.

- 1: `pytest apps/web-server/tests/test_pause_publish_guard.py` → 74 passed, 1 skipped
- 1: `pytest test_pr_endgame*.py test_task_branch.py test_qa_gate.py` → 262 passed
- 1: `pytest test_merger.py test_unreadable_control.py test_merge_paused_guard.py test_pr_paused_guard.py` → 291 passed
- 1 red: `pytest apps/web-server/tests/test_pause_publish_guard.py -k "endgame or adopted or fix_push or merger or paused_end"` → 21 failed
- 2: `pytest tests/test_pr_endpoints.py tests/test_lfs_push.py tests/test_pr_endgame_conflict_loop.py tests/test_completion_lands_via_merger.py tests/test_terminal_completion_characterization.py` → 145 passed
- 2 red: `pytest apps/web-server/tests/test_pause_publish_guard.py -k "create_pr or merge_by_number"` → 31 failed, 15 passed, 1 skipped
- 3: `pytest` on the other test files that import `routes.github` or `completion_orchestration` → 46 passed
- 3 red: the step 2 red run covers `merge_by_number`
- 3: `cq_ratchet.py --base origin/dev` (ruff and mypy) → no regression
- 1 red: `the cases changed or added after the diff review, on the reviewed commit` → 13 failed
- O1: `pytest apps/web-server/tests/test_pause_publish_guard.py -k endgame` → passed
- O2: `pytest apps/web-server/tests/test_pause_publish_guard.py` → 74 passed, 1 skipped
- O3: `pytest apps/web-server/tests/test_pause_publish_guard.py -k merge_by_number` → passed
- O4: `pytest apps/web-server/tests/test_pause_publish_guard.py -k create_pr` → passed
- O5: the `unreadable` cases of the same run → passed
- O6: `test_merge_by_number_invalid_method` and the files above → passed

Not run: live GitHub, GitLab or Azure DevOps, two replicas, the full suite (CI).

## Review triage

- codex-plan r1: 8 findings
- codex-plan r1 F1 Azure reads the PR again before the PATCH => fixed (check after the provider's reads, route lets 409 through; test pauses on the second read, asserts no PATCH)
- codex-plan r1 F2 create-pr checks before credentials, LFS and provider construction => fixed (checks at each command)
- codex-plan r1 F3 repository identity => fixed (gitOrg, gitProject, GitHub head and base repo; GitLab/Azure differing settings and forks stated as a limit)
- codex-plan r1 F4 branch evidence => fixed (recorded evidence before the suffix, `task_repo_dir`)
- codex-plan r1 F5 refused fix push uses a retry => fixed (cycle returned, commit pushed on resume; lost after deadline or restart, stated as a limit)
- codex-plan r1 F6 entry control read => fixed (skip with log; two existing tests change)
- codex-plan r1 F7 tests could pass without proving => fixed (assert at the command and the remote, provider path, update-branch and retry, rerun of completion, logged reason)
- codex-plan r1 F8 invalid method became 409 => fixed (400 first on the gh path)
- codex-diff r1: 6 findings
- codex-diff r1 F1 [blocker] a task paused during the branch search is missed => fixed (apps/web-server/server/routes/github.py)
- codex-diff r1 F2 [blocker] a pause while the merge provider is built is missed => fixed (apps/web-server/server/routes/github.py)
- codex-diff r1 F3 [blocker] a task folder that cannot be listed counts as empty => fixed (apps/web-server/server/routes/github.py)
- codex-diff r1 F4 [blocker] empty or odd branch metadata counts as evidence => fixed (apps/web-server/server/routes/github.py)
- codex-diff r1 F5 [blocker] a new approval overtakes a held fix push => fixed (apps/web-server/server/services/pr_endgame.py)
- codex-diff r1 F6 the LFS upload runs after probes without a check => fixed (apps/web-server/server/routes/pr.py)
