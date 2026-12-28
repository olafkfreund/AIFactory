---
status: approved
issue: 2580
spec: spec/2026-12-28-2580-watcher-test-guard.md
tiers:
  1: "heavy - money and concurrency: decides what the watcher pushes after a paid fixer"
  2: "light - one changelog entry and one guide paragraph"
reviewers:
  - agy (plan) # another provider reads the plan against the code
  - agy (diff) # another provider checks the diff against the plan
files:
  - apps/backend/qa/correction.py
  - tests/test_watcher_fixer_worktree.py
  - tests/test_handback_contract.py
  - guides/pr-endgame.md
  - CHANGELOG.md
  - intent/2026-12-28-2580-watcher-test-guard.md
  - spec/2026-12-28-2580-watcher-test-guard.md
  - plan/2026-12-28-2580-watcher-test-guard.md
dependencies: []
---

# Plan: the watcher's fixer may not weaken tests unnoticed (#2580)

## Why

Confirmed in the code. `_run_watcher_fixer` calls `_run_fixer_bg(tree=...)`,
where `before` stays None. Only the closing `check_fix_cycle_assertions` runs,
its result is ignored, and `_fix_fn` or `resolve_pr_conflicts` then pushes.

## Proposed outcome

As O1-O4 of the intent.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23. The spec has
the full design: `_snapshot_watcher_tree` before the fixer, `guard_passes`
after it, both in `_run_fixer_bg`; a refusal is a failed fix.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 | `test_a_fix_that_weakens_a_test_is_not_pushed` | pre-merge |
| O2 | `test_a_rebase_is_compared_with_both_sides[drops_*]`, `test_a_rebase_fixer_may_not_delete_a_test_the_base_brought` | pre-merge |
| O3 | `test_a_fix_that_weakens_a_test_is_not_pushed[False-*]`, `test_a_rebase_is_compared_with_both_sides[keeps_both_sides]` | pre-merge |
| O4 | `test_no_watcher_fixer_runs_without_a_baseline` | pre-merge |

## Steps

1. Tests first, then `_snapshot_watcher_tree` and the guard in `_run_fixer_bg`.
   - Deps: none.
   - Traps: a conflicted file holds both sides and markers; read git's stages
     before the fixer, staging the file removes them; `before` stays None for
     the watcher, `_run_watcher_fixer` does the set-aside.
   - Skills: none.
2. `CHANGELOG.md` entry and the watcher paragraph in `guides/pr-endgame.md`.
   - Deps: 1.
   - Traps: the changelog has more than one "### Fixed" heading.
   - Skills: none.

## Tests

- `tests/test_watcher_fixer_worktree.py`. The test that expected the guard only
  to log now expects no push.
- `tests/test_handback_contract.py`: the watcher's stand-in tree is now a git
  repository, as a real task worktree is.
- All test files that name a changed module, in `tests/` and
  `apps/web-server/tests/`.

## Rollback

Revert the commit. No data or stored format changes; kept refs stay.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_watcher_fixer_worktree.py tests/test_handback_contract.py` with the new tests on dev's code → 6 failed, 67 passed
- 1: `pytest tests/test_watcher_fixer_worktree.py tests/test_handback_contract.py` → 73 passed
- 1: `pytest` on the tests/ files that name correction, assertion_guard, completion_orchestration or watcher → 1706 passed
- 1: `pytest` on apps/web-server/tests → 3025 passed, 1 skipped
- 2: CHANGELOG.md
- 2: guides/pr-endgame.md
- O1: `pytest tests/test_watcher_fixer_worktree.py` → 31 passed
- O2: `pytest tests/test_watcher_fixer_worktree.py` → 31 passed
- O3: `pytest tests/test_watcher_fixer_worktree.py` → 31 passed
- O4: `pytest tests/test_watcher_fixer_worktree.py` → 31 passed

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 The test does not prove that the pull request's own test change is not counted => fixed (tests/test_watcher_fixer_worktree.py)
- agy-plan r1 F2 A file added on both sides is an exception that the risks do not name => fixed (spec/2026-12-28-2580-watcher-test-guard.md)
- agy-plan r1 F3 A conflicted test file that is not UTF-8 stops the fixer => rejected: it fails closed, as for every baseline that cannot be read, and a person decides
- agy-diff r1: 0 findings
