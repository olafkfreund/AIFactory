---
status: approved
issue: 2636
tiers:
  1: "light — one call moves into the existing guard, with a regression test"
  2: "standard — the route check gets the project's packages and a job's own exit code arrives"
reviewers:
  - codex   # diff review
files:
  - plan/2026-12-31-2636-final-checks-crash.md
  - apps/backend/agents/build_layout.py
  - apps/backend/agents/gate_runner.py
  - tests/test_build_layout.py
  - tests/test_gate_project_packages.py
  - tests/test_gate_runner_nix.py
  - CHANGELOG.md
dependencies: []
---

# Plan: the final checks survive a normal project file and judge the route check rightly

## Why

A proof run built a right app and AIFactory refused it: "The final gates left no result". The gates had run and
pytest had passed. Then the layout check crashed on `packages = ["pulseboard"]` in `[tool.setuptools]`, a normal
form, and the results were lost. Before that, `route-wiring` had been counted as failed, although it had only said
"not checked", because the job lacks the app's packages.

## Proposed outcome

- **O1.** A project file with a list in `packages` gives the layout check no reason to stop the final checks.
- **O2.** `route-wiring` runs with the project's packages in the Nix job, as pytest does.
- **O3.** A gate's own exit code arrives from a job, so "not checked" (77) counts as skipped and not as failed.

## Design

`detect_import_layout_conflicts` promises to never raise and to give no finding for a file it cannot use. The call
that reads the parsed file moves into the `try` that already guards the parsing.

`_with_project_packages` also handles `python3`, which only `route-wiring` uses. The command stays as it is; inside
the activated environment `python3` is the one with the packages.

Both job runners return `res.exit_code or 1` for a job that did not succeed. The sandbox already reads the
container's real code; a job without one (timeout, eviction) still gives a failure.

Rejected: reading `packages` with more type checks, one form at a time; the next odd form would crash again.

Risk: a build where the project's packages do not install now fails `route-wiring` too. pytest fails there already.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 the layout check does not raise | `test_build_layout.py`: list form, and other odd forms | pre-merge |
| O2 the route check has the packages | `test_gate_project_packages.py`, and the check run on the proof run's app without packages | pre-merge |
| O3 the exit code arrives | `test_gate_runner_nix.py`: 77 is skipped, a job without a code fails | pre-merge |

## Steps

1. `apps/backend/agents/build_layout.py`: move the `_src_on_import_path` call into the `try` → verify by `pytest tests/test_build_layout.py`
   Deps: none
2. `apps/backend/agents/gate_runner.py`: `python3` in `_with_project_packages`; the real exit code in `_kube_runner` and `_nix_kube_runner` → verify by `pytest tests/test_gate_project_packages.py tests/test_gate_runner_nix.py`
   Deps: none

## Tests

The three files above, then the full suite in CI.

## Rollback

Revert the commit.

## Deviations

- Step 2: `_job_code` returns the job's code, but 1 for a missing tool (127). With `res.exit_code or 1` a missing
  linter would have become "skipped" (found in the diff review).

## Evidence

- 1: `pytest tests/test_build_layout.py` → passed
- 1 red: `pytest tests/test_build_layout.py` → 3 failed, 'list' object has no attribute 'get'
- 2: `pytest tests/test_gate_project_packages.py tests/test_gate_runner_nix.py` → passed
- 2 red: `pytest tests/test_gate_project_packages.py tests/test_gate_runner_nix.py` → 3 failed (77 arrived as 1; no install)
- O1: `detect_import_layout_conflicts` on the proof run's app → no finding, no exception
- O2: the route check on that app with a Python without its packages → exit 0, serves all 2 promised paths; before: 77
- O3: `pytest tests/test_gate_runner_nix.py` → 77 arrives, a job without a code fails

## Review triage

- codex-diff r1: 1 finding
- codex-diff r1 F1 a missing linter (127) in a job counts as skipped instead of failed => fixed (`_job_code`, two test cases)
