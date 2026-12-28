---
status: approved
issue: 2580
intent: intent/2026-12-28-2580-watcher-test-guard.md
---

# Spec: the watcher's fixer may not weaken tests unnoticed (#2580)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

- In `_run_fixer_bg` with a `tree` (only the watcher passes one): snapshot
  before the fixer, `guard_passes` after it. A refusal returns False, so
  `_run_watcher_fixer` treats it as a failed fix. A review fix is set aside
  under `refs/aifactory/failed-fix/` and the watch ends with `fix_failed`. A
  conflict resolution is aborted and ends with `merge_conflict_unresolved`.
  Nothing is landed or pushed.
- The baseline is what the tree holds when the fixer starts, so the pull
  request's own earlier test changes are in it.
- Stopped rebase: git's three versions of a conflicted test file (stages 1, 2,
  3: ancestor, base, pull request) replace the count of the marked-up file.
  Needed = base + pull request - ancestor, never less than the smaller side;
  without an ancestor, the larger side. Files git merged itself keep the count
  in the tree, so tests the base brought are protected.
- A baseline that cannot be read or written raises before the fixer runs.

## Alternatives rejected

- Compare in the orchestration: a second copy of snapshot and compare.
- Compare with the pre-rebase commit only: the base's new tests are not seen.
- Keep a ref of a refused conflict resolution: a failed conflict fix is dropped
  by the abort today, and the task's own work stays on the branch.

## Risks

- The count is a heuristic: a same-count rewrite (`assert True`) passes, as for
  builds and hand-backs.
- A test file that both sides added needs only the larger side's count, so the
  smaller side's own assertions may be lost there. Adding both would refuse the
  common case of the same file on both sides.
- False refusals go to a person: both sides adding the same assertions, or
  removing different ones, in a conflicted file, a base rename of a test file, a fix that
  rightly drops an assertion.
- A file both sides weakened may be accepted down to the smaller side's count.
- A deleted conflicted file is refused by the existing marker check, as today.

## Verification

`tests/test_watcher_fixer_worktree.py`: real git, a bare remote, agent faked.
