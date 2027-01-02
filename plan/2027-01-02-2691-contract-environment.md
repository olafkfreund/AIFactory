---
status: approved
issue: 2691
tiers:
  1: "standard — which environment the checks of a new app use, with regression tests"
files:
  - plan/2027-01-02-2691-contract-environment.md
  - apps/backend/agents/gate_runner.py
  - apps/backend/agents/coder.py
  - apps/backend/core/nix_env.py
  - tests/test_committed_env.py
  - CHANGELOG.md
dependencies: []
reviewers:
  - codex   # diff review, default of agent-team mode
---

# Plan: the contract's committed environment is used, whoever plans the build

## Why

The contract asks for a committed environment. AIFactory's planner writes `implementation_plan.json` without it, and the
gates read only that file. Proof run 16 delivered an app without `flake.lock`, and TFactory stopped. The coder had also
written a `flake.nix` of its own, which it cannot lock without Nix.

## Proposed outcome

- **O1.** A build that AIFactory plans itself commits the environment when the contract asks for it.
- **O2.** A `flake.nix` without a `flake.lock` is replaced in that case. One with its lock stays.
- **O3.** Nothing changes for a contract that does not ask for a committed environment.

## Design

`plan_environment` is the one reader. It returns the contract's `environment` when that one is to be committed, else the
plan's as today. `_gate_environment` uses it instead of a reader of its own.

Only for a committed one: PFactory marks every environment as `generated`, and that replaces a repository's own flake. Using
the contract for all builds would change existing projects.

`keeps_repo_flake`: for a committed environment a flake counts as the app's own only with its `flake.lock`. A link stays
refused.

Rejected: let the planner copy the block into its plan (a model would have to copy it exactly, each time).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 whoever plans | a test with the contract and a plan without the block; the real files of run 16 in a container | pre-merge |
| O2 flake without lock | a test | pre-merge |
| O3 unchanged | a test, and the existing ones | pre-merge |

## Steps
1. Tests (red), then the change. Check: `pytest tests/test_committed_env.py`, then the suite.
   Deps: none

## Tests
The tests above and the whole suite.

## Rollback
Revert the commit.

## Deviations

- `tests/test_gate_runner_nix.py` was not in the file list: its example of an owner's flake now has a lock.
- From the review: a contract that the server holds does not choose the environment; a flake beside a dangling lock link
  stays; recorded checks no longer count for a newer commit when the task branch moved on.

## Evidence

- 1 red: `pytest tests/test_committed_env.py` → 1 failed, `flake.lock` is not in the commit
- 1: the four test groups of CI → 10976, 44, 535 and 3157 passed. One test with a limit of 4 seconds failed
  under load (`test_a_detached_child_does_not_hang_a_command_timeout`) and passed three times alone; this change does not touch it
- O1: tests/test_committed_env.py
- O1, the repository, contract and plan of run 16 with a real `nix develop` → `flake.nix`, `flake.lock`, `uv.lock`, `Dockerfile`,
  `.dockerignore` and the workflow are committed; TFactory's `verify_files` accepts the commit; 220 of the app's tests pass in
  the container. The workflow passes on GitHub on x86, ARM and macOS (e2e-20270102-locked-env, pull request 5)
- O2: tests/test_committed_env.py
- O3: tests/test_committed_env.py

## Review triage

- codex-diff r1: 5 findings
- codex-diff r1 F1 [blocker] a held contract could still choose the environment => fixed (apps/backend/agents/gate_runner.py)
- codex-diff r1 F2 [blocker] recorded checks of an older commit could count after a QA fix => fixed (apps/backend/agents/gate_runner.py)
- codex-diff r1 F3 a correction after a hand-back does not renew the lock => deferred: #2692
- codex-diff r1 F4 a kept flake with an outdated lock => deferred: #2692
- codex-diff r1 F5 a dangling lock link gave up the app's own flake => fixed (apps/backend/core/nix_env.py)
- codex-diff r2: 4 findings
- codex-diff r2 F1 [blocker] a process without the verdict used a held contract => fixed (apps/backend/agents/gate_runner.py)
- codex-diff r2 F2 [blocker] the recorded checks named another environment than the one used => fixed (apps/backend/agents/gate_runner.py)
- codex-diff r2 F3 [blocker] the contract was read again after its check => fixed (apps/backend/agents/gate_runner.py)
- codex-diff r2 F4 a merger behind origin lost valid evidence => fixed (apps/backend/agents/gate_runner.py)
