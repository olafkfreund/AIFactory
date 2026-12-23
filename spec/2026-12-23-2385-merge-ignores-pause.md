---
status: approved
issue: 2385
intent: intent/2026-12-23-2385-merge-ignores-pause.md
---

# Spec: a paused task is not merged, pushed or given a pull request

Paths are under `apps/web-server/server/`; line numbers are at HEAD `9b909e50`.

## Revised after the plan review

The approved version is commit `ca6ba604`. These changes are not yet approved:

1. The review-fix push: a pause no longer just keeps the watch alive. It uses up
   no fix cycle, is never `fix_failed`, and the held commit is pushed once the
   pause is lifted. New limit: after the deadline or a restart it is not.
2. The merger's first control read (`_process_spec`) skips an unreadable task
   with a log line instead of raising. Two existing tests change.
3. Create-pr checks before the LFS upload, the push, `provider.create_pr` (after
   the provider is built) and `gh pr create`, not only before and after the push.
4. Merge by number on a provider also checks after the provider's own last read
   of the pull request (Azure DevOps reads it again before it merges).
5. Repository identity adds `gitOrg` and `gitProject`, and on GitHub the pull
   request's head and base repositories. New limit for GitLab and Azure.
6. Branch matching: the spec-id suffix counts only for a task with no recorded
   branch; the checkout is found with `task_repo_dir`.
7. An invalid merge method is still a 400 before any provider command.

## Design

One guard, the existing `services/question_guards.require_unpaused` (an
unreadable state already raises 409), called directly before each command
that publishes, after credentials are ready (`before_run`, as in
`services/gh.py:run_gh_command`).

### Background paths (`services/pr_endgame.py`)

- `_default_runner` (:79) takes `before_run`, called inside
  `project_github_env`.
- New `pause_checked(spec_dir, runner)`: a runner that runs that check before
  every command. `push_with_lfs` (:94) still passes it the LFS timeout.
- It is used at all five publishing places, and nowhere for reads:
  - `run_pr_endgame` `create_pr` (:2560): returns reason `paused`.
  - `watch_and_finish` merge, `merge_pr` (:1835), including its
    update-branch and retry.
  - `watch_and_finish` conflict force-push (:1871).
  - `_finish_adopted_pr` `mark_pr_ready` (:2340).
  - `services/merger.py:_decide` `create_pr` (:430): skip `paused:…`.
  - The review-fix push, `services/completion_orchestration.py:526`.
- `watch_and_finish` also checks at the top of each poll (:1739). While
  paused it reads no verdict, starts no fixer, and does not push or merge. A
  pause that lands later is caught by the runner and the loop keeps waiting.
- The fix callback (`completion_orchestration.py`, `_fix_fn`) lets the guard's
  409 through its catch-all. The watcher gives the fix cycle back and waits. The
  callback remembers the unpushed commit, so the next call pushes it without
  running the fixer again. This holds also when the pause is lifted before the
  watcher handles the refusal.
- `services/merger.py:_process_spec` reads the control file before `_decide`
  (:457): unreadable becomes skip `paused:unreadable` with a warning.
- The wait ends when the pause is lifted (the watch goes on) or at the
  existing deadline (`_MAX_POLL_MINUTES`, 20): reason `paused_timeout`.
- `completion_orchestration.py` (~:675): a result of `paused` removes
  `.pr_endgame_done`, as a QA-gate skip already does.

### Create-pr (`routes/pr.py`)

`_upload_and_push` checks inside `project_github_env`, before the LFS upload
and again before `git push`. On the provider path the check is after the
provider is built, immediately before `await provider.create_pr` (:408).
`before_run` on the `gh pr create` call (:495). The 409 passes the surrounding
`except` blocks.

### Merge by number (`routes/github.py:merge_pr`, :2403)

0. An invalid merge method on the `gh` path: 400, nothing is run.
1. Read the head branch first: `provider.fetch_pr(n).source_branch` on the
   provider path (GitLab, Azure DevOps), else `gh pr view n --json
   headRefName,headRepository,headRepositoryOwner,url`. Any failure or an empty
   name: 409 `cannot check for a paused task: pull request lookup failed`.
2. `_require_branch_unpaused` looks at the spec folders of this project and of
   every project in the same organisation that serves the same repository: on
   GitHub `_bound_github_repo` equal, or naming the pull request's head or base
   repository; otherwise equal `gitProvider`, `gitRepo`, `gitUrl`,
   `gitBaseUrl`, `gitOrg`, `gitProject`. Only paused or unreadable specs are
   compared. A branch matches when it is the recorded branch (`.task_branch`),
   `task_metadata.json` `source_branch`, or what the task's checkout
   (`task_repo_dir`) is on, base branches excepted. With neither of the first
   two recorded, a name ending in the spec id also matches. Any match: its 409.
3. The same check runs again just before the merge: as `before_run` on the gh
   path (`services/pr_data_service.py:merge_pr` :397 gains `before_run` and
   uses `run_gh_command`; `_run_gh` would swallow the 409). On the provider
   path it runs before `await provider.merge_pr` and again after each
   `fetch_pr` the provider makes inside it, by wrapping that method on the
   per-request provider object. The provider files are a vendored hub copy and
   are not edited. The route lets the 409 through its `except Exception`.

How the hard cases fall:

- Fork with the same branch name: refused while the task is paused. The name
  cannot tell them apart; refusing is the safe side.
- Deleted head branch: the pull request still reports the name; matching needs
  no git ref.
- Several matching tasks: one paused one is enough.
- Branch pushed again under a name that is neither recorded nor (with nothing
  recorded) ends in the spec id: matches no task, merges as today.
- GitLab or Azure projects whose repository settings differ in form (one sets
  `gitRepo`, the other leaves it to auto-detection), or a merge request from a
  fork: only the calling project's tasks and exact matches are seen.

### What a person sees

The task already shows as paused in the portal and the pull request stays
open. A skipped background action writes one log line with the reason; the
watcher's result is discarded today (:2641) and nothing new is shown. After
lifting the pause: within 20 minutes the watcher merges; later, a person
merges. A skipped pull request is opened by the merger sweep if it is on,
otherwise with create-pr. A review-fix commit still held when the 20 minutes end,
or when the server restarts, stays in the task's worktree and the pull request
lacks it: a person runs `git push` there. Create-pr does not do it (it returns
the existing pull request before pushing).

### Callers checked

`create_pr`: `run_pr_endgame`, `merger._decide`. `push_with_lfs`: `create_pr`,
conflict push, fix push. `merge_pr` (endgame): `watch_and_finish` only.
`merger.process_one`: completion and sweep. `pr_data_service.merge_pr`: this
route only. MCP create-pr and merge tools call the guarded routes.
`approval.py` and `worktree_merge.py` already guard. Copilot dispatch was run
against a fake: it assigns an issue and reads pull requests; it does not merge,
push or open one itself.

## Order of events

| Event | Result | Enforced by |
| --- | --- | --- |
| Pause before or during credential setup | command not run | `before_run` |
| Pause during push | pushed, no pull request | check before the create |
| Pause after the GitHub command starts | not stopped | stated limit |
| Pause lifted within the deadline | watcher carries on | poll loop |
| Fixer finishes into a pause | commit local, no cycle used, pushed on resume | runner, `_fix_fn` |
| Server killed or restarted | watcher gone, pull request stays open | as today |
| Rerun of completion | marker rules as above; merger rechecks | marker |
| Two replicas | each reads the control file before its command | shared files |

No new lock: a pause written between the check and the start of `gh` is still
possible, a window of the same size as in #2363.

A conflict push refused by a pause leaves the rebase local and uses up the
single conflict cycle, so that pull request then goes to a person.

## Alternatives rejected

- Check once at each route or watcher entry: misses late pauses.
- Guard inside every `gh`/`git` runner: would refuse reads too.
- Store the pull request number on the task: new state, and misses pull
  requests opened elsewhere.
- Stop the watcher on pause: the owner chose to wait.

## Risks

- Merge by number now needs one extra GitHub call and refuses if it fails.
- GitHub projects with their own token already cannot merge here (the REST
  provider has no `merge_pr`, read from code); they get 409 instead of 500.
- One paused task can block a same-named branch from a fork.
- Rollback: revert the commit. No data or setting changes.

## Verification

New `tests/test_pause_publish_guard.py`, real routes and services, fake
GitHub, local git. The refusals fail on today's code (run as throwaway tests).

- O1: endgame paused before start, during the review, and during credential
  setup: no `gh pr merge`; lifting the pause in time merges; else
  `paused_timeout`.
- O2: no `gh pr create` from endgame or merger, no conflict or fix push, no
  `gh pr ready`.
- O3: merge by number 409 for paused, late pause, other project on the same
  repository, failed lookup; gh path and a fake API provider.
- O4: create-pr paused during fetch, credential setup, LFS upload, push and
  provider construction: 409, nothing created, the remote checked.
- O5: O1 to O4 once with an unreadable control file.
- O6: unpaused task and unrelated branch behave as before; existing
  `test_pr_endgame*`, `test_merge_paused_guard`, `test_qa_gate`,
  `test_unreadable_control` pass.

## Open questions

1. A post-merge regression opens a revert pull request even when the task is
   paused (reproduced). Guard it? Recommendation: no. It undoes a merge to
   protect the main branch and is never merged automatically.
2. Merge by number looks only at projects of the same organisation. Also block
   on another organisation's paused task on the same repository?
   Recommendation: no, one organisation's task state should not control
   another's.
3. Copilot dispatch hands a `needs_input` or `plan_review` task to Copilot,
   which then opens its own pull request (read from code). Recommendation:
   leave out; it starts work, and can be its own issue.
