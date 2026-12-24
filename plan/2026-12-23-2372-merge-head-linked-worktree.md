---
status: approved
issue: 2372
tiers:
  1: "standard - three path lookups moved to an existing helper, with regression tests"
reviewers:
  - agy (plan)   # a second provider checks the abort behaviour and the leftover-folder guard
  - agy (diff)   # a second provider checks the diff against this plan
files:
  - apps/web-server/server/routes/worktree_merge.py
  - apps/web-server/tests/test_merge_linked_checkout.py     # new
  - plan/2026-12-23-2372-merge-head-linked-worktree.md
dependencies: []
---

# Plan: find an open merge where `.git` is a file

## Why

`merge-preview` and `abort-merge` look for the file `.git/MERGE_HEAD`. In a
linked worktree `.git` is a file, so they miss the open merge. The preview says
no merge is in progress, and abort says there is nothing to abort.

This hits a project checkout that is a linked worktree. It also hits every task
worktree, because those are always linked. So abort never aborts a merge in a
task worktree today.

## Proposed outcome

- **O1.** Merge preview reports `mergeInProgress` for a linked project checkout.
- **O2.** Abort-merge aborts the merge in a linked project checkout.
- **O3.** Abort-merge aborts the merge in a task worktree.
- **O4.** With no merge open, both answer as before. A leftover folder that is
  not a worktree is not reported as aborted.

## Design

`_git_path(repo, "MERGE_HEAD")` in the same file already asks git where the
file is (`git rev-parse --git-path`, added for #2363). Use it at the three
places. No new helper.

The task worktree check also needs `(worktree_path / ".git").exists()`.
Without it, git run in a leftover folder finds the project's merge.

Rejected: `git rev-parse --verify MERGE_HEAD`. It works too, but the file
already has one way to do this.

Scope, decided by the manager under the owner's delegation of 2026-12-23:
only preview and abort-merge change. `resolve-git-merge` has the same literal
path (lines 1726-1738 and 1938). It belongs to #2373.

Risk: abort-merge now really aborts a merge that is open in a task worktree.
One click discards that merge and its conflict resolutions, even when the
person meant the merge in the project checkout. The route tries both places.
It does not check for a pause or a running agent, and it did not before. This
is what the route already says it does, so this issue adds no guard.

A project folder without its own `.git`, inside a larger checkout, now finds and
aborts the merge open in that checkout. `resolve-conflicts` already looks and
merges there, so abort now matches it.

The web app can hardly show the abort button today. It renders only while
`mergeStep` is not `idle` and there is an error. `unifiedMerge` sets the error
and returns to `idle` in the same update. So O2 and O3 are reached through the
API. This is from reading the code, not from a browser. It needs its own issue
and is not fixed here.

A task worktree whose `.git` points at a removed git folder now gets an error
from abort (`Worktree: could not abort the merge`). Before, it said there was
no merge. A merge in the project checkout is still aborted.

In a linked checkout, preview now says a merge is in progress. When it also
reports conflicts or AI work, the web app then calls `resolve-git-merge`, not
`resolve-conflicts`. That route rejects the `project:spec` task id
(`Invalid task ID format`). A normal checkout does this today. Before this
change a linked checkout got `resolve-conflicts`, which answers 409
`a merge is already in progress in the project checkout; abort it first`. That
clearer message is lost until #2373 lands. It is not fixed here.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 preview reports the open merge | `test_preview_sees_the_merge` | pre-merge |
| O2 abort in the project checkout | `test_abort_in_the_project_checkout` | pre-merge |
| O3 abort in the task worktree | `test_abort_in_the_task_worktree` | pre-merge |
| O4 no merge, or a leftover folder | `test_no_merge_is_reported_as_none`, `test_leftover_folder_is_not_a_worktree` | pre-merge |

## Steps

1. `apps/web-server/server/routes/worktree_merge.py` and the new test file:
   - Lines 338-341 (preview): set `merge_in_progress` from
     `_git_path(project_path, "MERGE_HEAD").exists()`.
   - Lines 2072-2073 (abort, task worktree): the condition becomes
     `(worktree_path / ".git").exists() and _git_path(worktree_path, "MERGE_HEAD").exists()`.
   - Lines 2103-2109 (abort, project): drop `git_dir` and the two-branch
     expression. Use `_git_path(project_path, "MERGE_HEAD").exists()`. It stays
     inside the existing `try`, which reports a git error.
   - New `apps/web-server/tests/test_merge_linked_checkout.py`, five tests.
     Import the helpers and the `client` fixture from `test_merge_paused_guard`.
     Three fail today: preview and abort in a linked checkout, and abort in a
     task worktree.
     `test_no_merge_is_reported_as_none`: linked checkout with no merge open.
     Preview says false and abort returns `[]`.
     `test_leftover_folder_is_not_a_worktree`: remove the task worktree, make a
     plain folder in its place, and open a merge in the project. Assert
     `abortedIn == ["main project"]`. Without the open merge the test proves
     nothing. Without the `.git` check it gets `["worktree"]`.

   Verify by
   `pytest apps/web-server/tests/test_merge_linked_checkout.py apps/web-server/tests/test_merge_paused_guard.py --asyncio-mode=auto`.
   Deps: none
   Traps: do not touch `resolve-git-merge` (#2373). Run tests with a temporary
   `HOME`. `pytest` needs `--asyncio-mode=auto`. No `CHANGELOG.md` entry:
   release commits write it.
   Skills: none

## Post-merge

None.

## Tests

`pytest apps/web-server/tests/test_merge_linked_checkout.py apps/web-server/tests/test_merge_paused_guard.py apps/web-server/tests/test_keep_local_work.py --asyncio-mode=auto`
passes. `ruff check` and `ruff format --check` pass on both files.

## Rollback

Revert the commit. No data or settings change.

## Deviations

None yet.

## Evidence

- 1 red: `pytest apps/web-server/tests/test_merge_linked_checkout.py` on the old route → 3 failed (preview, project abort, task worktree abort), 2 passed
- 1: `pytest` with test_merge_linked_checkout.py, test_merge_paused_guard.py and test_keep_local_work.py → 128 passed
- O1: `pytest -k test_preview_sees_the_merge` → passed
- O2: `pytest -k test_abort_in_the_project_checkout` → passed
- O3: `pytest -k test_abort_in_the_task_worktree` → passed
- O4: `pytest -k "test_no_merge_is_reported_as_none or test_leftover_folder_is_not_a_worktree"` → passed

## Review triage

- agy-plan r1: 2 findings
- agy-plan r1 F1 a project inside a larger checkout now reaches that checkout's merge, and the plan does not say so => fixed (5722482f)
- agy-plan r1 F2 the preview line range is one line short => fixed (5722482f)
- agy-diff r1: 2 findings
- agy-diff r1 F1 preview could answer 500 for a folder that is not a git checkout => rejected: tried with no .git and with a broken .git; an earlier check answers 409, the same as before the change
- agy-diff r1 F2 a helper is imported but not used => fixed (apps/web-server/tests/test_merge_linked_checkout.py)
