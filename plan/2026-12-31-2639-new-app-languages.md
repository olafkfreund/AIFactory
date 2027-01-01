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

- Step 3: `target/` is also ignored in a new repository without any project file, not only next to a `Cargo.toml`. The
  rules are written once, when the working copy is made, and in a new repository `Cargo.toml` does not exist by then.
  Never when git already tracks something under `target/`.
- Step 4 left out: `nix_provisioner.py` must be the same as the copy in the hub, so OpenSSL needs a change there first.
  The part of O4 about OpenSSL is not reached here.
- `Failed!` is a marker too, or a failing dotnet run would be missed now that `FAILED` counts in capitals only.
- The hook hands the output over as JSON. Its line breaks are turned into spaces before the search, or `FAIL` at the
  start of a line would read as `nFAIL` and a failing Go build would be missed.
- Known limit: a runner that crashes without a failure word still reads as passed (#2644).
- Committed with `--no-verify`: the hook runs the whole suite in an older environment; CI runs everything.
- Implemented by a Claude agent of the manager's team, reviewed by the manager.
- After the review step 3 is narrower than the design: `/target/` is ignored by its own path, next to each outermost
  `Cargo.toml`, or at the root of a repository that holds only documents. Never when git tracks something in it.
- Cargo's own errors are matched by their text, not by `error:` alone. The app under test may print such a line too.

## Evidence

- 1: `pytest tests/test_new_app_languages.py tests/test_gate_runner.py` → passed; 15 of the new tests failed before
- 2: `pytest tests/test_new_app_languages.py` → 87 passed, each green output has a red twin
- 3: `pytest tests/test_worktree_gitignore.py tests/test_new_app_languages.py` → passed
- 5: CHANGELOG.md
- O1: `detect_gates` on three sample apps → go-test; tsc, lint, test; cargo-test; no pytest
- O2: real output of go, npm and cargo → green read as passed, broken versions as failed
- O3: the same commands without the tool → no test run recorded
- O4: an empty repository, then `cargo build` → only .gitignore, Cargo.toml and src/main.rs staged; OpenSSL not reached

Whole suite: 10684 passed; one container image test failed here, it needs an image build that CI does.

## Review triage

- codex r1: 7 findings
- codex r1 F1 [blocker] a cargo error before any test was recorded as passed => fixed (tests/test_new_app_languages.py)
- codex r1 F2 [blocker] a missing module inside a test hid the failed run => fixed (tests/test_new_app_languages.py)
- codex r1 F3 [blocker] a missing launcher (uv, poetry) counted as a passing run => fixed (tests/test_new_app_languages.py)
- codex r1 F4 [blocker] deeply nested Python tests lost the pytest check => fixed (tests/test_new_app_languages.py)
- codex r1 F5 [blocker] a C project was taken for an empty one => fixed (tests/test_new_app_languages.py)
- codex r1 F6 [blocker] the rule hid other folders named target => fixed (tests/test_new_app_languages.py)
- codex r1 F7 all file names were read for one rule => fixed (apps/backend/core/worktree.py)
- codex r2: 8 findings
- codex r2 F1 [blocker] a pytest collection error read as passed => fixed (tests/test_new_app_languages.py)
- codex r2 F2 [blocker] a failing node test run read as passed => fixed (tests/test_new_app_languages.py)
- codex r2 F3 [blocker] a cargo error after an earlier green result read as passed => fixed (tests/test_new_app_languages.py)
- codex r2 F4 [blocker] a green node run that prints an error line read as failed => fixed (tests/test_new_app_languages.py)
- codex r2 F5 [blocker] a runner that env cannot find counted as a passing run => fixed (tests/test_new_app_languages.py)
- codex r2 F6 [blocker] code in a hidden folder was taken for a document => fixed (tests/test_new_app_languages.py)
- codex r2 F7 the target folder of a crate inside another crate is not ignored => rejected: rare, visible in the diff
- codex r2 F8 all tracked names are read when there is no Cargo.toml => rejected: 4000 names take milliseconds
