---
status: draft
issue: 2502
tiers:
  1: "standard — merge check and create-pr, tested with real local git"
  2: "standard — when the endgame may rewrite a PR branch, tested with a fake gh"
  3: "light — guide, API description and changelog"
reviewers:
  - agy   # plan review: it decides what counts as merged and when a branch is rewritten
  - agy   # diff review
files:
  - plan/2026-12-25-2502-pr-finish-newer-commits.md
  - apps/web-server/server/services/approval.py
  - apps/web-server/server/routes/pr.py
  - apps/web-server/server/services/pr_endgame.py
  - apps/web-server/server/services/merger.py
  - apps/web-server/tests/test_pr_finish_2502.py
  - apps/web-server/tests/test_pr_paused_guard.py
  - apps/web-server/tests/test_qa_gate.py
  - apps/web-server/tests/test_merger.py
  - tests/test_running_task_correction.py
  - tests/test_pr_endgame_conflict_loop.py
  - tests/test_one_fixer_per_task.py
  - apps/web-server/openapi.yaml
  - guides/pr-endgame.md
  - CHANGELOG.md
dependencies: []
---

# Plan: newer commits after a merge, and one failed merge in the endgame (#2502)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

Both faults are still on `dev`; the new tests fail on the current code.

1. `merge_pull_request` (`services/approval.py`) answers "already merged" for a
   MERGED PR without looking at the branch. So does the merger (`services/merger.py`),
  which at every build end writes `done` over `human_review`. Create-pr (`routes/pr.py`) hands the
   same PR back and does not push. Later commits are silently left out.
2. `watch_and_finish` (`services/pr_endgame.py`) treats any `False` from
   `merge_pr` as a conflict. A rate limit starts a rebase and a force-push, and
   the merge is not tried again.

## Proposed outcome

- **O1.** A merged PR counts only when its head contains the branch's present head.
- **O2.** Otherwise Approve says newer commits are not merged, and create-pr opens
  a new PR.
- **O3.** Only a conflict or an out-of-date branch starts the rebase and push.
- **O4.** A temporary merge error is retried within the existing poll limits.

## Design

Part 1: one function, `merged_pr_gap`, in `approval.py`, used by all three callers.

- Present heads: `refs/heads/<branch>` in the project checkout and in
  `task_repo_dir`, and the live origin head from `git ls-remote`. A tracking ref
  is not read, so a deleted remote branch adds nothing.
- Each head must equal the PR's `headRefOid` or be its ancestor. The squash
  commit on main is never compared.
- A missing PR head is fetched from `refs/pull/<n>/head`, which GitHub keeps
  after the branch is deleted.
- It returns `None`, "newer commits" or "could not confirm" (origin or objects
  unreadable). Approve refuses on both. Create-pr opens a new PR only on "newer
  commits"; on "could not confirm" it returns the error and pushes nothing.
  With newer commits and no worktree it opens nothing and says to push the branch
  if needed and open the PR on GitHub.
- The merger raises a skip on any gap (`merged_pr_lacks_newer_commits` or
  `merged_pr_unconfirmed`). Neither maps to a status, so the task stays as it is,
  and no second PR is opened by the merger (#2586).
- The new PR goes through the usual QA and verified-head gates.

Part 2: after a failed merge, ask GitHub with
`gh pr view --json mergeable,mergeStateStatus`. `CONFLICTING`, `DIRTY` or
`BEHIND` go on to the existing path. Anything else, a failed read included,
waits for the next poll. At the time limit the reason is `merge_failed`. Each new
review verdict clears that flag, so a later timeout keeps its own reason.
A `TimeoutExpired` or `OSError` from the merge call is handled the same way.
Error text is not used to decide: "not mergeable" also covers branch protection.

Hosts: the GitLab endgame never merges, and Azure has no endgame, so part 2 is
GitHub only. Create-pr reuses an existing PR only on GitHub, so its GitLab and
Azure paths do not change.

Known limits: `merge_pr` keeps its `update-branch` on error text when no commit
is bound (`match_head` is None). Production does not reach it: auto-merge always
builds a merge gate. When origin has commits that the local branch lacks,
create-pr pushes nothing: it ends as `Failed to push branch`, or, when both
sides have their own commits, returns the "diverged" reason. The guide says to
update the local branch first.

A PR branch rewritten elsewhere before the merge (GitHub "Update branch" with
rebase, or a force-push) leaves old commits locally that are not ancestors of
the PR head. They count as newer: Approve refuses and the merger never marks the
task done. If the remote branch was deleted, create-pr pushes the old commits
back and opens a second PR. This follows from the ancestor rule; the guide says
to move the local branch to `refs/pull/<n>/head` instead.

Rejected: matching more words in `gh` errors (fragile); a new retry counter or
setting (the poll limits already bound it); counting a head as covered when
`git cherry` finds its changes in the PR head (it skips merge commits).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 covering merged PR counts, stale or deleted remote included | test_merged_pr_covering_the_branch_counts, test_deleted_remote_branch_and_stale_local_head_count, test_create_pr_still_returns_a_covering_merged_pr, test_merger_marks_done_only_a_covering_merged_pr | pre-merge |
| O2 newer commits are reported and get a new PR | test_newer_commit_is_not_reported_as_merged, test_newer_commit_only_on_origin_is_seen, test_deleted_remote_branch_with_local_commit_is_refused, test_create_pr_opens_a_new_pr_for_newer_commits, test_newer_commit_only_in_the_task_clone_is_seen, test_create_pr_without_a_worktree_says_what_to_do, test_create_pr_pushes_nothing_when_origin_is_unreadable, test_create_pr_pushes_nothing_when_the_branch_diverged | pre-merge |
| O3 only a conflict or behind rewrites | test_conflict_or_out_of_date_rebases, test_lasting_refusal_ends_as_merge_failed | pre-merge |
| O4 temporary error is retried | test_temporary_error_is_retried_without_rewriting, test_later_pending_review_is_not_reported_as_merge_failed | pre-merge |

## Steps

A tried patch exists (`aif2502.patch` and `aif2502-tests/`); the steps below
are complete without it.

1. Part 1.
   - `services/approval.py`: add `_git(root, *args) -> (code, stdout)` (uses
     `project_github_env(root, child_env())`, timeout 60, 128 on error) and
     `merged_pr_gap(project_path, spec_id, branch, number, pr_head)` returning
     `None` or `(newer: bool, detail)`. In `merge_pull_request`, state `MERGED`:
     return `(False, detail)` when there is a gap.
   - `routes/pr.py`, `create_pr_from_task`: for a `MERGED` PR call it in
     `asyncio.to_thread`. Return `{"success": False, "error": detail}` when
     `not newer`. With newer commits and no worktree, return the "open the pull
     request on GitHub" error; else fall through to push and `gh pr create`. Add
     one docstring sentence. Around `_resolve_task_ref_sha`, catch
     `merger._SkipTask` (diverged branch) and return its reason; a merged PR can
     now reach that line.
   - `services/merger.py`, `_decide`, action `merged`: call `merged_pr_gap` and
     raise `_SkipTask` on a gap.
   - `test_merger.py` and `test_qa_gate.py`: merged cases without real git stub
     `merger.merged_pr_gap`.
   - New `tests/test_pr_finish_2502.py` under `apps/web-server`.
   - `test_qa_gate.py`: the merged fake uses the real `env["head_sha"]`.
     `test_pr_paused_guard.py`: give the lookup a head and stub `merged_pr_gap`.
   - Verify: the tests in `## Tests`.
   Deps: none
   Traps: `git`/`gh` calls in async routes go through `asyncio.to_thread`.
   Skills: none
2. Part 2.
   - `services/pr_endgame.py`: add `_needs_rebase(owner, repo, pr, runner)` above
     the conflict-resolution section. In `watch_and_finish`: catch
     `OSError`/`SubprocessError` around the merge call; when not merged and not
     `_needs_rebase`, set `merge_failed` and `continue`. In the final return,
     reason `merge_failed` (after paused and stale, before `merge_gate_timeout`)
     and verdict `approved`. Reset `merge_failed` once each verdict is read.
   - `tests/test_pr_endgame_conflict_loop.py` and
     `tests/test_one_fixer_per_task.py`: the fake runners must now answer
     `mergeStateStatus` with a conflict where they mean one.
   - `tests/test_running_task_correction.py`: same, its runner answers `view`
     with `DIRTY`.
   - Verify: the tests in `## Tests`.
   Deps: none
   Traps: the pause and fixer-claim checks must keep their order.
   Skills: none
3. Docs.
   - `guides/pr-endgame.md`: two short sections, failed merge and already-merged PR.
   - `apps/web-server/openapi.yaml`: regenerate with
     `scripts/generate-openapi-spec.py` (CI diffs it).
   - `CHANGELOG.md`, `[Unreleased]`, `Fixed`: two entries.
   Deps: 1, 2
   Traps: run the generator with a temporary HOME.
   Skills: none

## Post-merge

None. No setting, data or deploy step.

## Tests

With a temporary HOME:

    pytest apps/web-server/tests/test_pr_finish_2502.py \
      apps/web-server/tests/test_approve_existing_pr.py \
      apps/web-server/tests/test_pr_endgame.py \
      apps/web-server/tests/test_pr_endgame_merge_gate.py \
      apps/web-server/tests/test_pr_paused_guard.py \
      apps/web-server/tests/test_merge_paused_guard.py \
      apps/web-server/tests/test_pause_publish_guard.py \
      apps/web-server/tests/test_qa_gate.py \
      apps/web-server/tests/test_merger.py \
      tests/test_running_task_correction.py \
      tests/test_pr_endgame_conflict_loop.py \
      tests/test_one_fixer_per_task.py \
      tests/test_worktree_actions_ask_fixer.py

All pass.

## Rollback

Revert the commit. Nothing stored changes.

## Deviations

None yet.

## Evidence

## Review triage

Three internal reviews of the draft, checked in code:

- Merger marked a task done on a merged PR without the newer commits: fixed.
- `test_running_task_correction.py` failed with the patch: fixed.
- `merge_failed` was never cleared: fixed.
- No test for the `refs/pull` fetch, the task clone or create-pr with an
  unreadable origin: added; each fails when its line is broken.
- "Create a new pull request" could not be followed without a worktree: create-pr
  now says what to do. Origin-ahead push failure: known limit.
- `merge_pr` repeats `update-branch` on a lasting refusal: not changed. It needs
  `match_head` None, and `run_pr_endgame`, the only caller of `watch_and_finish`,
  always builds a merge gate when auto-merge is on.

A later check, verified in code and with local git:

- A PR branch rewritten elsewhere counts as newer: known limit and guide.
- A diverged branch made create-pr raise `_SkipTask` uncaught: fixed, with a test.
- A formatting-only hunk in an unrelated test and a blank line that split the
  CHANGELOG list: removed from the trial patch.
