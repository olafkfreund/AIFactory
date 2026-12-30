---
status: approved
issue: 2614
tiers:
  1: "standard — a new local check with a regression test, more than 40 lines"
  2: "standard — one call in the final checks, with a test"
reviewers:
  - codex (diff) # the diff review of agent-team mode
files:
  - plan/2026-12-30-2614-version-constraint-gate.md
  - apps/backend/agents/dependency_pins.py
  - apps/backend/agents/coder.py
  - tests/test_dependency_pins.py
  - tests/test_coder_trailing_gates.py
  - CHANGELOG.md
dependencies: []
---

# Plan: a build cannot finish with a new package that has no version constraint

## Why

TFactory's dependency review fails a build that adds a Python or npm package without a version
constraint and hands it to a person. Since #2607 the coder prompt asks for a constraint. In the
second proof run the coder left out all four, and nothing in AIFactory noticed.

## Proposed outcome

- **O1.** A build that adds or changes a Python or npm package and gives it no version constraint
  has a failing gate that names the package and the file.
- **O2.** A build where every such package has a constraint, or that changes none, gets no new gate.
- **O3.** The check of the finished build runs this gate, so QA cannot approve before it is fixed.

## Design

A new module `agents/dependency_pins.py` returns a `Gate` when it finds such a package, and `None`
otherwise. The final checks add it next to the route check. A failing gate is written to
`GATE_FAILURES.md` for the fixer, and `update_qa_status(approved)` is refused while it fails. This
exists already.

- The rule is TFactory's (`agents/dependency_review.py`): the same files, the same parsing, compared
  with the commit the build started from. Python needs any constraint; npm also refuses `*`, `x` and
  `latest`. Other languages are not checked, as in TFactory.
- Both sides are read from git (`git show`), not from the working folder. TFactory gets the commits,
  and a link in the folder cannot lead elsewhere.
- No gate when all is well: a gate that only says "fine" would count as an executed check, and QA
  needs a real one (#1496).
- No recorded start commit, or git fails: no gate and a log line. TFactory still checks.

Rejected: AIFactory writes the versions itself (it does not know what was tested); a stronger
sentence in the prompt (that is what failed); a warning instead of a failure in TFactory (it is the
house rule).

Risk: the rule exists twice and can drift. The module names its source.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a failing gate names package and file | `tests/test_dependency_pins.py` | pre-merge |
| O2 no gate otherwise | `tests/test_dependency_pins.py` | pre-merge |
| O3 it is part of the final checks | `tests/test_coder_trailing_gates.py` | pre-merge |

## Steps

1. `apps/backend/agents/dependency_pins.py` and `tests/test_dependency_pins.py` → verify by
   `pytest tests/test_dependency_pins.py`
   Deps: none
   Traps: wrong types in a manifest must not raise, a raise would drop all final checks.
   Skills: none
2. `apps/backend/agents/coder.py`, after the route check, and `tests/test_coder_trailing_gates.py`
   → verify by `pytest tests/test_coder_trailing_gates.py`
   Deps: 1
   Traps: `gate_dir` is the worktree, `project_dir` is not.
   Skills: none

## Post-merge

1. After the release, the next proof run shows it on a real build.

## Tests

`pytest tests/test_dependency_pins.py tests/test_coder_trailing_gates.py tests/test_route_wiring.py
tests/test_gate_runner.py` → all pass.

## Rollback

Revert the commit.

## Deviations

- Step 1: without a recorded start commit the check compares with the repository's main branch, in TFactory's order,
  instead of giving up. The record exists only where the worktree was made, so a resumed build has none. Found by a
  run on the real build of the proof.
- Step 1: a manifest that is a link is left out, and files are read by object id. From the review.

## Evidence

- 1: `pytest tests/test_dependency_pins.py` → all passed, with the manifest of the proof run as a case
- 1: `dependency_pin_gate` on the delivered commit of the proof run (`0455dec`) → names fastapi, uvicorn, pytest, httpx
- 2 red: `pytest tests/test_coder_trailing_gates.py` without the call in `coder.py` → 1 failed: no `GATE_FAILURES.md`
- 2: `pytest tests/test_coder_trailing_gates.py` → all passed
- O1: `tests/test_dependency_pins.py`
- O2: `tests/test_dependency_pins.py`
- O3: `tests/test_coder_trailing_gates.py`
- codex-diff r1 red: `pytest tests/test_dependency_pins.py` with the new cases → 5 failed, 24 passed
- codex-diff r1: `pytest` with the four files of `## Tests` → 74 passed

## Review triage

- codex-diff r1: 5 findings
- codex-diff r1 F1 [blocker] from `*` to `latest` is not seen as a change => fixed (this change)
- codex-diff r1 F2 the old text comes from today's main branch, not from the fork => fixed (this change)
- codex-diff r1 F3 the target name of a link is read as a package => fixed (this change)
- codex-diff r1 F4 a failed git read counts as a missing file => fixed (this change)
- codex-diff r1 F5 a number in the dependency list is reported as a package => fixed (this change)
