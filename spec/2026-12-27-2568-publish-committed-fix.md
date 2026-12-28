---
status: approved
issue: 2568
intent: intent/2026-12-27-2568-publish-committed-fix.md
---

# Spec: a fix the fixer committed itself is published (#2568)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

All in `publish_correction`, which both callers use.

- An empty `paths` list returns False before any git write: nothing may be
  committed, and staging with no path would take the whole tree. A pending
  report of an earlier push is still sent.
- git runs with `--literal-pathspecs`: a file may be named like `a[id].ts`.
- With `paths`, the staged-change test and the commit are limited to `paths`,
  so what the fixer staged outside them stays out.
- A refused history returns False before anything is staged.
- Before staging, `_unpushed` reads the branch on origin with `ls-remote`. If
  that commit is an ancestor of HEAD, `rev-list` gives the unpushed commits.
- `_may_publish` checks each of them with the rules of `_stage`:
  - with `paths`: every changed path must match `paths`, by git's own pathspec
    match, as `git add -A -- <paths>` does.  - without `paths`: no bookkeeping path (`_BOOKKEEPING_PATHS`) and no added
    env file (`_is_env_file`, now shared with `_unstage_extras`).
- One bad commit refuses the whole push. A commit cannot be pushed in part.
- Nothing staged and commits ahead: no new commit, the same push and report as
  for a normal fix.
- The push stays a plain push. No force flag.

## Alternatives rejected

- Check only the net change from remote to HEAD: a file added and removed again
  is still in the pushed history.
- `git log -- <paths>`: history simplification can hide a commit.
- Reset the fixer's commits and stage them again: rewrites local history.
- Check only when nothing is staged: forbidden commits would still ride along
  with a staged leftover.

## Risks

- Every unpushed commit is checked, not only the fixer's. An older unpushed
  build commit, or a merge of the base branch, with such a path now stops the
  push. Before, it was pushed along with a staged fix.
- A refused commit stays on the local branch. Later rounds refuse too, until a
  person removes it.
- If origin does not have the branch, nothing is compared: a staged fix creates
  it as before, unchecked; with nothing staged it returns False.
- An unreadable remote now stops the round before staging, so the fix stays in
  the working tree, not committed.
- A file the fixer staged outside `paths` stays staged in the clone.
- During an unfinished merge git refuses a commit limited to `paths`: the round
  returns False.
- A file in `paths` whose deletion is already staged or committed matches
  nothing when staging, so that round returns False, as before.
- The pause marker is not read here, as before.

## Verification

All in tests/test_publish_committed_fix.py, with real git and a bare remote:

- O1: a committed fix is pushed and reported once.
- O2: a branch that is not ahead is not pushed.
- O3: a remote that moved on is left alone; an unreadable one keeps the commit.
- O4: a commit with a forbidden path is not pushed; an empty `paths` list
  publishes nothing; a file staged or changed outside `paths` is not committed.
- O5: a retry after a rejected push publishes the fix.
