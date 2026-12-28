---
status: approved
issue: 2568
spec: spec/2026-12-27-2568-publish-committed-fix.md
tiers:
  1: "heavy - secrets: the path check keeps env files out of a push"
  2: "light - one changelog entry"
reviewers:
  - agy (plan) # another provider reads the plan against the code
  - agy (diff) # another provider checks the diff against the plan
files:
  - apps/backend/qa/correction.py
  - tests/test_publish_committed_fix.py
  - CHANGELOG.md
  - intent/2026-12-27-2568-publish-committed-fix.md
  - spec/2026-12-27-2568-publish-committed-fix.md
  - plan/2026-12-27-2568-publish-committed-fix.md
dependencies: []
---

# Plan: a fix the fixer committed itself is published (#2568)

#2535 merges first; it changes the same function.

## Why

The claim is true, reproduced with a real repository and a bare remote.

- `publish_correction` returns False when nothing is staged. A fixer that
  committed its own fix leaves nothing staged, so nothing is pushed and
  TFactory is not told.
- When something is left to stage, the fixer's commits are pushed with it, with
  no path check. A committed `.env` file goes out that way today.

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

Rejected:

- Check only the net change from remote to HEAD: a file added and removed again
  is still in the pushed history.
- `git log -- <paths>`: history simplification can hide a commit.
- Reset the fixer's commits and stage them again: rewrites local history.
- Check only when nothing is staged: forbidden commits would still ride along
  with a staged leftover.

Risks:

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

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 | `test_committed_fix_is_pushed_and_reported_once` | pre-merge |
| O2 | `test_branch_that_is_not_ahead_is_not_pushed` | pre-merge |
| O3 | `test_remote_that_moved_on_is_left_alone`, `test_unreadable_remote_keeps_the_commit_and_a_retry_publishes` | pre-merge |
| O4 | `test_commit_with_a_path_the_round_must_not_publish`, `test_a_tracked_env_file_may_change`, `test_no_path_publishes_nothing`, `test_staged_file_outside_paths_is_not_committed`, `test_a_path_is_a_name_not_a_pattern` | pre-merge |
| O5 | `test_retry_after_a_rejected_push` | pre-merge |

## Steps

1. `correction.py`: add `_unpushed`, `_may_publish`, `_is_env_file`; commit only
   when something is staged. Tests first.
   - Deps: none.
   - Traps: `git diff -- ` with no path matches everything; every `git diff`
     needs `--no-ext-diff --no-textconv`; the strict gate limits the length of
     `publish_correction`.
   - Skills: none.
2. Add the `CHANGELOG.md` entry under "Unreleased / Fixed".
   - Deps: 1.
   - Traps: the file has more than one "### Fixed" heading.
   - Skills: none.

## Tests

- `tests/test_publish_committed_fix.py`: real git, a bare remote, only the
  TFactory call is faked. Without the fix 15 of 25 fail.
- All test files that name `correction`, in `tests/` and
  `apps/web-server/tests/`.

## Rollback

Revert the commit. No data or stored format changes.

## Deviations

## Evidence

- 1 red: `pytest tests/test_publish_committed_fix.py` with the new test on dev's code → 15 failed, 10 passed
- 1: `pytest tests/test_publish_committed_fix.py` → 25 passed
- 1: `pytest` on the tests/ files that name correction → 441 passed
- 1: `pytest` on the apps/web-server/tests files that name correction → 207 passed, 1 skipped
- 1: `python scripts/cq_ratchet.py` with ruff and mypy → 0 regressed
- 2: CHANGELOG.md
- O1: `pytest tests/test_publish_committed_fix.py` → 25 passed
- O2: `pytest tests/test_publish_committed_fix.py` → 25 passed
- O3: `pytest tests/test_publish_committed_fix.py` → 25 passed
- O4: `pytest tests/test_publish_committed_fix.py` → 25 passed
- O5: `pytest tests/test_publish_committed_fix.py` → 25 passed

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] Empty paths list stages and pushes the whole tree => fixed (apps/backend/qa/correction.py)
- agy-plan r1 F2 [blocker] Files staged outside paths are committed and pushed => fixed (apps/backend/qa/correction.py)
- agy-plan r1 F3 Index is changed before a forbidden history is refused => fixed (apps/backend/qa/correction.py)
- agy-plan r1 F4 Empty unpushed commit passes with an empty paths list => fixed (apps/backend/qa/correction.py)
- agy-plan r1 F5 Risks say the fix stays staged after unreadable remote => fixed (plan/2026-12-27-2568-publish-committed-fix.md)
- agy-diff r1: 0 findings
