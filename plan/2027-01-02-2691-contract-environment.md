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

None yet.

## Evidence

## Review triage
