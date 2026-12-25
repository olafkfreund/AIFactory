---
status: approved
issue: 2173
spec: spec/2026-12-25-2173-gitlab-local-branch-push.md
tiers:
  1: "heavy — secrets: a GitLab token is used for a git push from the control plane"
  2: "light — one changelog entry and one guide section"
reviewers:
  - agy (plan) # another provider reads the token handling before approval
  - agy (diff) # another provider checks the diff against this plan
files:
  - apps/web-server/server/services/pr_endgame.py
  - apps/web-server/tests/test_gitlab_pr_endgame.py
  - CHANGELOG.md
  - guides/pr-endgame.md
  - intent/2026-12-25-2173-gitlab-local-branch-push.md
  - spec/2026-12-25-2173-gitlab-local-branch-push.md
  - plan/2026-12-25-2173-gitlab-local-branch-push.md
dependencies: []
---

# Plan: GitLab co-mounted builds get their merge request

Refs #2173 (not Closes: the follow-ups below stay open).

A GitLab build whose branch exists only in the control-plane worktree gets no
merge request today, because the GitLab endgame never pushes. It must push that
branch with the project's GitLab token, safely. Line numbers are for
`origin/dev` at `d0d1580c`.

## Approved decisions (copied from the spec)

Decided by the manager on the owner's pre-approval of 2026-12-23.

- D1. Push only with the provider client's `_token` and `_base_url`. No token:
  no push. `repo` must equal the project's `settings.gitRepo` (casefolded);
  unset: no push.
- D2. Worktree `remote.origin.url` must be an https URL of the same host and
  project as `{base_url}/{repo}.git` (userinfo and `.git` ignored). A query or
  fragment, or a port written on one side only, means no push.
- D3. Push from a fresh temporary bare repository borrowing the worktree's
  objects (alternates, a checked copy of `shallow`), `GIT_CONFIG_GLOBAL` = null device,
  `http.followRedirects=false`, `credential.helper=`, and `GIT_SSL_CAINFO` from
  `SSL_CERT_FILE` when unset. The worktree config is agent-writable: git calls
  made there set `GIT_NO_LAZY_FETCH=1` and `GIT_NO_REPLACE_OBJECTS=1`, and
  `merge_driver_pins` runs first (changed config: no push). The `shallow` file
  is agent-writable: it is copied only when it is not a link
  (`O_NOFOLLOW`), is a regular file, at most 64 KiB and only 40-hex lines; anything
  else means no push. Git's output is never logged, only its exit code: it can
  quote lines of files in the checkout.
- D4. Token through `project_workspace_service._git_askpass_env("oauth2", ...)`;
  never in argv or environment.
- D5. Push only `aifactory/<spec_id>` (and `_safe_branch`), never one equal to
  base. Push `expected_head` when given (a full 40-hex id, else no push), else
  the branch tip. Nothing local: no push. Never force.
- D6. A tree with `filter=lfs` in `.gitattributes` is not pushed. Neither is a
  commit that `origin/<branch>` already names or `origin/<base>` already holds.
- D7. A paused task pushes nothing; a pause during the push opens no merge
  request. Adopted merge requests are never pushed.
- The push is best effort; only a pause changes the endgame result.

Accepted risks: user-level git proxy or CA settings do not apply to this push;
SSH remotes are not pushed; the agent can already choose what its branch holds.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a local-only branch is pushed and the draft MR opens | `test_local_only_branch_is_pushed_before_the_mr_opens` | pre-merge |
| O2 the token writes only to the configured host and project | `test_push_ignores_the_worktree_git_config`, `test_push_is_skipped` | pre-merge |
| O3 never forced, verified commit sent | `test_push_never_overwrites_the_remote_branch`, `test_push_sends_the_verified_commit_not_a_later_tip` | pre-merge |
| D5 only the task branch, a real commit id | `test_push_is_skipped` (`main_branch`, `branch_is_base`, `head_not_a_sha`) | pre-merge |
| D2 no query or fragment | `test_push_is_skipped` (`origin_query`, `origin_fragment`) | pre-merge |
| D3 hostile `shallow` file, no git output in the log | `test_push_is_skipped` (`shallow_link`, `shallow_long_line`, `shallow_too_big`), `test_a_shallow_fifo_is_not_read`, `test_git_output_is_never_logged` | pre-merge |
| D3 git guards | `test_a_missing_object_is_never_lazy_fetched`, `test_push_is_skipped` (`lfs_replaced`, `config_drift`) | pre-merge |
| D6 nothing new | `test_push_is_skipped` (`already_pushed`, `no_commits`) | pre-merge |
| D7 pause | `test_a_pause_around_the_push_stops_the_endgame` | pre-merge |
| D3 shallow checkout | `test_a_shallow_checkout_is_pushed` | pre-merge |
| O4 otherwise unchanged | all of `test_gitlab_pr_endgame.py` | pre-merge |

## Steps

1. `apps/web-server/server/services/pr_endgame.py` and its test.
   - Import `stat` and `tempfile` (near line 26) and `_git_askpass_env` from
     `server.services.project_workspace_service` (near line 39).
   - Add `_same_https_repo(a, b)`, `_shallow_list(path)` (D3: the bytes to copy,
     empty when there is no file, `None` when unsafe) and `_push_gitlab_branch(spec_dir, spec_id,
     project_id, client, repo, branch, base, worktree, expected_head)` before `_gitlab_open_mr`
     (line 2743), as D1 to D7. Inside the function import `load_projects` from
     `server.project_registry` (tests patch it there) and `_safe_branch` from
     `trusted_plan`, as `create_pr` does; check `expected_head` with the module's
     `_FULL_SHA`. Read `gitRepo` with `load_projects()`. Catch
     `OSError`, `ValueError`, `RuntimeError` and `subprocess.SubprocessError`. Log every skip,
     and for a failed push only git's exit code, never its output.
   - `_run_gitlab_endgame` (line 2908): new argument `worktree`; when
     `adopted_pr is None`, `await asyncio.to_thread(_push_gitlab_branch, ...)`
     before `_gitlab_open_mr` (line 2943), then return
     `{"ok": False, "reason": "paused"}` if the task is paused. Update the two
     docstrings that say no `git` runs (lines 2925, 3027).
   - `run_pr_endgame` (line 3138): pass `worktree`.
   - Tests: a `comounted` fixture with real git, a bare remote, and only the
     push URL redirected by wrapping `subprocess.run`; the tests named above;
     set `AIFACTORY_GIT_BASELINE_DIR` to a `tmp_path` folder in the fixture;
     update the module docstring.
   → verify: `cd apps/web-server && pytest tests/test_gitlab_pr_endgame.py -o asyncio_mode=auto`, 70 passed; on the old code eight fail (the push, pause, shallow and log tests).
   Deps: none
   Traps: run tests with a temporary HOME; `asyncio_mode=auto` is not set for
   this folder; no vendored provider file changes; ruff limits function size.
   Skills: none
2. `guides/pr-endgame.md` (section "GitLab projects", lines 103-114): add the
   push bullet, its skip reasons, that a failed push logs only git's exit code, and that a skipped or failed push is not
   retried (push and open the merge request by hand; token scope
   `api` (the merge request is opened with the same token), Developer role); "Limits" now says LFS and SSH remotes are
   not pushed. `CHANGELOG.md`, under `[Unreleased]` `### Added`: one entry.
   → verify by reading the two files.
   Deps: 1
   Traps: none
   Skills: none

A tried version of both steps applies with `git apply` (scratchpad
`wave4/aif2173.patch`). The steps above are enough without it.

## Post-merge

1. Open the follow-ups below as issues, if the manager wants them.
2. A skipped or failed push is not retried, and tasks already at
   `create_pr_error` stay there: push and open the merge request by hand.

Follow-ups of #2173, not in this plan:

| Item | Where | State |
|---|---|---|
| Draft MR endgame, ready transition, MR-changed recheck, pipeline evidence | AIFactory | done (#2441) |
| Exact member lookup in `check_permissions` | hub + copy | done (Factory#4056, #2444); no AIFactory caller |
| Approval by MR note | AIFactory | not needed while GitLab never merges; needs a GitLab merge decision first |
| Provider-aware checkout and verdict posting (`specs.py:177`) | TFactory | open; until then a GitLab MR ends at `factory:needs-human` |
| `/approve` in MR notes (`plan/stage_policy.py`) | PFactory | open |
| `add_comment` / `apply_labels` / `remove_labels` try the MR before the issue with the same number | Factory hub, then copy | open |
| Scope check (#2277) on the GitLab path | AIFactory | open |
| Verified-commit tree reuse (#2171) for GitLab | AIFactory, after TFactory write-back | open |
| In-app reviewer on a new GitLab MR | AIFactory | open |
| LFS upload and SSH remotes for the GitLab push | AIFactory | open |
| Bound the MR-opening API calls to the project's `gitRepo` | AIFactory | open |
| Retry of a skipped or failed push | AIFactory | open |

## Tests

From `apps/web-server`:
`pytest tests/test_gitlab_pr_endgame.py tests/test_*pr_endgame*.py tests/test_pause*.py tests/test_merge_paused_guard.py tests/test_w2_approved_branch_handoff.py tests/test_fleet_provider_propagation.py tests/test_*workspace*.py -o asyncio_mode=auto`

`tests/test_pause_copilot_guard.py` can fail 3 or 4 tests under load, also on
the unchanged code; alone with a free machine it passes.

## Rollback

Revert the commit. A pushed branch stays on GitLab and is harmless.

## Deviations

- `docs/docs/compliance/autonomy-matrix.md`, `docs/static/compliance/autonomy-matrix.json`:
  regenerated, because the script records line numbers of the changed files.

## Evidence

- 1 red: `pytest tests/test_gitlab_pr_endgame.py` on dev → 8 failed, 62 passed
- 1: `pytest --asyncio-mode=auto tests/test_gitlab_pr_endgame.py` → 70 passed
- 1: `pytest --asyncio-mode=auto tests` in apps/web-server → 2887 passed, 1 skipped
- 2: CHANGELOG.md
- O1: `pytest --asyncio-mode=auto tests/test_gitlab_pr_endgame.py` → 70 passed
- O2: `pytest --asyncio-mode=auto tests/test_gitlab_pr_endgame.py` → 70 passed
- O3: `pytest --asyncio-mode=auto tests/test_gitlab_pr_endgame.py` → 70 passed
- O4: `pytest --asyncio-mode=auto tests/test_gitlab_pr_endgame.py` → 70 passed

## Review triage

Three internal review lenses (design, operations, proof), before the agy
reviews. All findings held in the code and are fixed above: push to `main`;
project chosen by task files; system credential helper; private CA; silent
skips; no retry note; `ValueError` from a bad origin URL; missing tests for
D7, shallow, branch guard and nested LFS.

- agy-plan r1: 3 findings
- agy-plan r1 F1 copying the agent-writable shallow file could leak a file's first line into the log => fixed (apps/web-server/server/services/pr_endgame.py: _shallow_list refuses a link, a non-regular file, over 64 KiB or non-40-hex lines; git push output is no longer logged, which also closes the same leak through objects/info/alternates, reproduced in the tried code; tests in apps/web-server/tests/test_gitlab_pr_endgame.py, now also for the non-regular file and the 64 KiB cap; plan and spec D3)
- agy-plan r1 F2 branch and expected_head not validated, origin URL checks loose => fixed (apps/web-server/server/services/pr_endgame.py: _safe_branch and _FULL_SHA checks, origin with a query or fragment refused; a one-sided port or a '..' path already failed the exact comparison, so no code for those; plan and spec D2 and D5)
- agy-plan r1 F3 plan omits the load_projects import and the git baseline folder in the test fixture => fixed (plan/2026-12-25-2173-gitlab-local-branch-push.md Step 1; apps/web-server/tests/test_gitlab_pr_endgame.py sets AIFACTORY_GIT_BASELINE_DIR)
- agy-diff r1: 2 findings
- agy-diff r1 F1 the no-overwrite test never proves that a push was tried => fixed (apps/web-server/tests/test_gitlab_pr_endgame.py)
- agy-diff r1 F2 one log line without sanitize_log => fixed (apps/web-server/server/services/pr_endgame.py)
