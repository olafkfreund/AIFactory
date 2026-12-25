---
status: approved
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
  - apps/web-server/tests/test_pr_endgame.py
  - apps/web-server/tests/test_pause_publish_guard.py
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
  is not read, so a deleted remote branch adds nothing. `rev-parse` exit 1
  means no such branch; any other failure is "could not confirm".
- The build clone (`worktrees/builds/`) is not read when a task worktree
  exists. It is cut fresh on the base branch and the Job pushes to origin, so it
  holds no unpushed task commits.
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
Error text alone does not decide: "not mergeable" also covers branch protection.
So `merge_pr` asks `_needs_rebase` too before its `update-branch` (no bound head),
and a lasting refusal never writes to the branch.

`BEHIND` counts because GitHub reports it when the base branch requires an
up-to-date branch. After the rebase and push, a gated endgame still stops with
`merge_gate_unverified_head` (#1695, unchanged): no verdict covers the new head.

Hosts: the GitLab endgame never merges, and Azure has no endgame, so part 2 is
GitHub only. Create-pr reuses an existing PR only on GitHub, so its GitLab and
Azure paths do not change.

Known limits: When origin has commits that the local branch lacks,
create-pr pushes nothing: it ends as `Failed to push branch`, or, when both
sides have their own commits, returns the "diverged" reason. The guide says to
update the local branch first.

A PR branch rewritten elsewhere before the merge (GitHub "Update branch" with
rebase, or a force-push) leaves old commits locally that are not ancestors of
the PR head. They count as newer: Approve refuses and the merger never marks the
task done. If the remote branch was deleted, create-pr pushes the old commits
back and opens a second PR. This follows from the ancestor rule; the guide says
to move the local branch to `refs/pull/<n>/head` instead.

A cross-fork PR (`targetRepo`) has its `refs/pull/<n>/head` in the target
repository, not in `origin`. When the local branch head differs from the merged
PR head and that commit is not in the local clone (for example, a maintainer
pushed to the PR branch and the fork branch was then deleted), create-pr returns
"could not confirm" on every retry, where it used to hand back the merged PR.

Rejected: matching more words in `gh` errors (fragile); a new retry counter or
setting (the poll limits already bound it); counting a head as covered when
`git cherry` finds its changes in the PR head (it skips merge commits).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 covering merged PR counts, stale or deleted remote included | test_merged_pr_covering_the_branch_counts, test_deleted_remote_branch_and_stale_local_head_count, test_create_pr_still_returns_a_covering_merged_pr, test_merger_marks_done_only_a_covering_merged_pr | pre-merge |
| O2 newer commits are reported and get a new PR | test_newer_commit_is_not_reported_as_merged, test_newer_commit_only_on_origin_is_seen, test_deleted_remote_branch_with_local_commit_is_refused, test_create_pr_opens_a_new_pr_for_newer_commits, test_newer_commit_only_in_the_task_clone_is_seen, test_unreadable_origin_is_not_reported_as_merged, test_broken_task_worktree_is_not_reported_as_merged, test_create_pr_without_a_worktree_says_what_to_do, test_create_pr_pushes_nothing_when_origin_is_unreadable, test_create_pr_pushes_nothing_when_the_branch_diverged | pre-merge |
| O3 only a conflict or behind rewrites | test_conflict_or_out_of_date_rebases, test_lasting_refusal_ends_as_merge_failed (rate limit, and "not mergeable" on a BLOCKED PR: no rebase, push or update-branch) | pre-merge |
| O4 temporary error is retried | test_temporary_error_is_retried_without_rewriting, test_later_pending_review_is_not_reported_as_merge_failed | pre-merge |

## Steps

A tried patch exists (`aif2502.patch` and `aif2502-tests/`); the steps below
are complete without it.

1. Part 1.
   - `services/approval.py`: add `_git(root, *args) -> (code, stdout)` (uses
     `project_github_env(root, child_env())`, timeout 60, 128 on error) and
     `merged_pr_gap(project_path, spec_id, branch, number, pr_head)` returning
     `None` or `(newer: bool, detail)`; a `rev-parse` exit other than 0 or 1 is
     "could not confirm". In `merge_pull_request`, state `MERGED`:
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
     In `merge_pr`, after the `match_head` return, return False unless
     `_needs_rebase`.
   - `test_pr_endgame.py`: the runners that expect `update-branch` answer
     `pr view` with `BEHIND` or `DIRTY`.
   - `test_pause_publish_guard.py`: the fake `pr view` answers `DIRTY`, and
     `test_endgame_conflict_push_is_refused` asserts the resolver ran, so it
     cannot pass without reaching the push.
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

- `tests/test_worktree_actions_ask_fixer.py`: CI failed here once because asyncio gave
  the killed process exit code 255 instead of -9. The test now accepts both; it still
  proves that the process ended in time and wrote nothing later.

## Evidence

- 1 red: `pytest --asyncio-mode=auto tests/test_pr_finish_2502.py` in apps/web-server on dev → 21 failed, 6 passed
- 1: `pytest --asyncio-mode=auto tests/test_pr_finish_2502.py` in apps/web-server → 27 passed
- 1: `pytest --asyncio-mode=auto -n 4 tests` in apps/web-server → 2882 passed, 1 skipped
- 2: `pytest tests/test_one_fixer_per_task.py tests/test_pr_endgame_conflict_loop.py tests/test_running_task_correction.py` → 36 passed
- 2: `cq_ratchet.py --base origin/dev` for ruff and mypy → 0 regressed
- 3: CHANGELOG.md
- O1: `pytest tests/test_pr_finish_2502.py` → 27 passed
- O2: `pytest tests/test_pr_finish_2502.py` → 27 passed
- O3: `pytest tests/test_pr_finish_2502.py` → 27 passed
- O4: `pytest tests/test_pr_finish_2502.py` → 27 passed

## Review triage

Three internal reviews of the draft, checked in code:

- Merger marked a task done on a merged PR without the newer commits: fixed.
- `test_running_task_correction.py` failed with the patch: fixed.
- `merge_failed` was never cleared: fixed.
- No test for the `refs/pull` fetch, the task clone or create-pr with an
  unreadable origin: added; each fails when its line is broken.
- "Create a new pull request" could not be followed without a worktree: create-pr
  now says what to do. Origin-ahead push failure: known limit.

A later check, verified in code and with local git:

- A PR branch rewritten elsewhere counts as newer: known limit and guide.
- A diverged branch made create-pr raise `_SkipTask` uncaught: fixed, with a test.
- A formatting-only hunk in an unrelated test and a blank line that split the
  CHANGELOG list: removed from the trial patch.

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] lasting "not mergeable"/BLOCKED refusal with no bound head runs update-branch on every poll => fixed (apps/web-server/server/services/pr_endgame.py: merge_pr asks _needs_rebase before update-branch; test_lasting_refusal_ends_as_merge_failed[refusal1] saw 60 update-branch calls on the tried patch)
- agy-plan r1 F2 [blocker] BEHIND without a conflict is rebased and force-pushed, then the gated endgame stops => rejected: GitHub reports BEHIND when the base requires an up-to-date branch, so the merge is refused until the branch is updated, which the rewrite rule allows. A rate limit on a BEHIND PR would be refused on retry too. The stop with merge_gate_unverified_head is the unchanged #1695 gate; the plan's Design now says so. The BEHIND meaning is from GitHub behaviour, not checked against live docs
- agy-plan r1 F3 newer local commits can still count as merged (rev-parse errors ignored; builds/ clone not read) => fixed (apps/web-server/server/services/approval.py: exit other than 0 or 1 is "could not confirm"; test_broken_task_worktree_is_not_reported_as_merged). The builds/ half is rejected: build_backend.py cuts that clone fresh on the base branch (rmtree, then clone --branch base, never a task branch) and the Job pushes to origin, which ls-remote reads
- agy-plan r1 F4 test_endgame_conflict_push_is_refused passes vacuously and is missing from files: => fixed (apps/web-server/tests/test_pause_publish_guard.py: the fake view answers DIRTY and the test asserts the resolver ran; added to files:)
- agy-plan r1 F5 Done when omits the unreadable-origin test and does not cover BLOCKED "not mergeable" => fixed (plan/2026-12-25-2502-pr-finish-newer-commits.md, ## Done when)
- agy-diff r1: 0 findings
