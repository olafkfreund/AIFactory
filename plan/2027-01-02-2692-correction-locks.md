---
status: approved
issue: 2692
tiers:
  1: "standard — run the build's environment step before a correction is published, with regression tests"
  2: "light — one option on the command of the checks, with a test"
files:
  - plan/2027-01-02-2692-correction-locks.md
  - apps/backend/qa/correction.py
  - apps/backend/agents/gate_runner.py
  - apps/web-server/server/services/completion_orchestration.py
  - tests/test_correction_locks.py
  - tests/test_committed_env.py
  - tests/test_gate_runner_nix.py
  - CHANGELOG.md
dependencies: []
reviewers:
  - codex   # diff review, default of agent-team mode
---

# Plan: a correction renews the app's lock files

## Why

Only for an app whose contract asks for a committed environment. When a correction adds a dependency, the new commit has
the new `pyproject.toml` or `package.json` with the old lock. TFactory refuses it, and the hand-back is lost. And when a
fixer changes an input of the app's own flake, the checks run with a lock that Nix updates in memory, while the commit
keeps the old one.

## Proposed outcome

- **O1.** A correction is published with lock files that fit it: hand-back, a person's note, and the watcher's review fix,
  in the pod and from a Job.
- **O2.** A correction whose lock cannot be made is not pushed. It is taken off the task branch and kept, and the task's log
  says why.
- **O3.** The checks refuse a flake whose lock is outdated.
- **O4.** Nothing changes for an app without a committed environment.

## Design

`_environment_refused(spec_dir, tree)` in `qa/correction.py` calls the build's own step (`coder._gate_environment`) when
the environment is a committed one, and returns why it failed, or None. `publish_correction` and `land_correction` (when it
pushes) call it after the fix is committed and before the pause check that stands right before the push. The PR watcher pushes
by itself, so it calls it after it landed the fix. `land_correction(push=False)` does not: it also sets failed work aside.

A refused fix is kept the way a paused one is (`_hold_paused`), with its own reason.

The command of the checks gets `--no-update-lock-file` when the app's lock counts. Nix then ends with its own message.

Rejected: renew only when a project file changed (the step is short when nothing changed, and a fixer can also edit the lock).

Not covered: a rebase of the pull request on a base with other dependencies. The locks are ordinary conflicts there.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 fitting locks | tests with a real repository for each of the paths | pre-merge |
| O2 held back | a test for each of the paths | pre-merge |
| O3 outdated flake lock | a test of the command, and a real `nix develop` with an outdated lock | pre-merge |
| O4 unchanged | a test, and the existing ones | pre-merge |

## Steps
1. Tests (red), then the change in `correction.py` and the watcher. Check: `pytest tests/test_correction_locks.py`, then the suite.
   Deps: none
2. `_nix_wrap(frozen=…)` in `gate_runner.py`. Check: `pytest tests/test_gate_runner_nix.py tests/test_committed_env.py`.
   Deps: none

## Tests
The tests above and the whole suite.

## Rollback
Revert the commit.

## Deviations

- `tests/test_watcher_fixer_worktree.py` was not in the file list: the watcher's test is there. `tests/test_committed_env.py`
  did not need a change.

## Evidence

- 1 red: `pytest tests/test_correction_locks.py` with the old `correction.py` → 8 failed, 1 passed
- 1: the four test groups of CI → 10986, 44, 535 and 3157 passed
- 2: `pytest tests/test_gate_runner_nix.py tests/test_committed_env.py` → passed
- O1: tests/test_correction_locks.py
- O1: tests/test_watcher_fixer_worktree.py
- O2: tests/test_correction_locks.py
- O3: `nix develop --no-update-lock-file` in a flake of ours with a new input and the old lock → exit 1, "requires lock file changes
  but they're not allowed"; without the option exit 0 and "not writing modified lock file"
- O4: tests/test_correction_locks.py

## Review triage
