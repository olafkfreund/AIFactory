---
status: approved
issue: 2639
tiers:
  1: "standard — which checks run, with a test per language"
  2: "standard — how test output is read, with a test per tool"
  3: "light — one ignore rule"
  4: "light — two packages in the Rust environment"
  5: "light — changelog"
coders:
  1: claude   # independent: the agent that found and reproduced these faults already has the samples
  2: claude   # same reason
  3: claude   # same reason
  4: claude   # same reason
  5: claude   # same reason
reviewers:
  - codex   # diff review, another provider than the implementer
files:
  - plan/2026-12-31-2639-new-app-languages.md
  - apps/backend/agents/gate_runner.py
  - apps/backend/agents/test_evidence.py
  - apps/backend/core/worktree.py
  - apps/backend/core/nix_provisioner.py
  - tests/**
  - CHANGELOG.md
dependencies: []
---

# Plan: right Rust, Go and TypeScript apps pass the final checks

## Why

The final checks and the test evidence were only ever used on Python and older Node projects. On small, right sample
apps in the generated environments they refuse the build (issue 2639 lists each fault with its output).

## Proposed outcome

- **O1.** A Rust, Go or TypeScript app with a `tests/` folder and no Python test gets no `pytest` check.
- **O2.** Passing `cargo test`, `go test` and vitest output is read as passed; failing output as failed.
- **O3.** A test command that was not found does not count as a test run.
- **O4.** Rust build files do not reach the pull request, and a crate that needs OpenSSL builds.

## Design

- `detect_gates`: `tests/` alone is a sign of pytest only when `_has_python_test_harness(p)` finds a Python test, or
  when a Python project file is there. An own marker (`pytest.ini`, `[tool.pytest`) counts as before.
- `_FAIL_MARKERS`: a count before "failed" must not be zero. `FAIL` and `FAILED` count in capitals only. Every other
  marker stays. The check may only get less strict for output that is really green: each case has a red twin.
- `record_test_run`: output saying that the runner itself was not found is not recorded as a run. Then the coder is
  told that no test ran, which is true.
- `_ARTIFACT_RULES`: `target/`, like `build/` and `dist/`, only for a project with a `Cargo.toml`: another project
  may have a real folder of that name.
- Rust environment: add `pkg-config` and `openssl` the way the file does it for other languages. The file has a
  synced copy in the hub; if a sync check fails, leave this part out and record it as a deviation.

Rejected: taking the checks from the plan's `verify_commands`. Larger change; files are what the build really has.

Risk: a Python project whose tests have unusual names loses its `pytest` check. The Python project file covers that.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 no pytest check without Python tests | tests on `detect_gates` per language, and a Python project unchanged | pre-merge |
| O2 output is read right | a green and a red real output per tool | pre-merge |
| O3 a missing command is no run | test on `record_test_run` and `read_test_evidence` | pre-merge |
| O4 `target/` ignored, OpenSSL there | tests on the ignore rules and the generated flake | pre-merge |

## Steps

1. `apps/backend/agents/gate_runner.py`: `has_pytest` → verify by the gate tests
   Deps: none
2. `apps/backend/agents/test_evidence.py`: `_FAIL_MARKERS`, `record_test_run` → verify by the evidence tests
   Deps: none
3. `apps/backend/core/worktree.py`: `target/` → verify by the worktree tests
   Deps: none
4. `apps/backend/core/nix_provisioner.py`: OpenSSL for Rust → verify by the provisioner tests
   Deps: none
5. `CHANGELOG.md`
   Deps: 1, 2, 3, 4

Traps for every step: tests run with a temporary HOME; first show each new test failing on the untouched code.

## Tests

The four sample apps in `/dev/shm/ft/audit-aif` again with the real functions, and the related test files.

## Rollback

Revert the commit; no stored data changes.

## Deviations

None yet.

## Evidence

## Review triage
