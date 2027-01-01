---
status: approved
issue: 2644
tiers:
  1: "standard — new branch in the evidence gate, regression tests"
  2: "standard — new hook registration, regression tests"
  3: "light — changelog line"
reviewers:
  - codex (diff)
files:
  - plan/2027-01-01-2644-exit-code-decides.md
  - apps/backend/agents/test_evidence.py
  - apps/backend/agents/act_loop_hooks.py
  - apps/backend/core/client.py
  - tests/test_test_evidence_gate.py
  - tests/test_act_loop_wiring.py
  - CHANGELOG.md
dependencies: []
---

# Plan: the exit code decides in the test evidence

## Why

`record_test_run` (`agents/test_evidence.py:341-355`) judges a run by its text
only. The evidence hook is registered on `PostToolUse` alone
(`core/client.py:1152-1155`). The Claude CLI sends a command that exits non-zero
to `PostToolUseFailure` with `error: "Exit code N\n..."` (hooks docs), so a
failed or crashed test run is not recorded at all: an earlier green run stays
the "last run". A background run (no result yet) is recorded as passed.

## Proposed outcome

- **O1.** A test command that exits non-zero is recorded as failed, whatever it prints.
- **O2.** A later green run still clears an earlier failed one.
- **O3.** A test command with no result yet is not recorded as a run.

## Design

- `record_test_run(..., exit_code: int | None = None)`:
  `failed = exit_code not in (None, 0) or looks_failed(output)`.
- `test_evidence_posttool_hook` also handles `PostToolUseFailure`: read the
  output from `error`, the code from its first line `Exit code N`. No such line
  (shell did not start) or `is_interrupt`: record as failed if it says the
  command timed out, otherwise record nothing.
- `PostToolUse` with `backgroundTaskId` or `interrupted` in `tool_response`:
  record nothing.
- A missing runner stays unrecorded (`_runner_missing`, unchanged).
- Exit 0 does **not** override a failure word: `pytest | tail`, `|| true` and
  `; echo` exit 0 over a red run. Rejected: "a known exit code always decides",
  which would turn those green.
- Known cost: `pytest -q && grep x f` or `pytest -q | grep FAIL` can exit 1
  with green tests and is then recorded failed. The coder re-runs the tests
  alone (the refusal names the command). Safe direction; no command parsing.
- A deliberately red TDD run followed by green: the last run decides.
- Providers: only Claude (SDK hooks) records evidence. Ollama and
  OpenAI-compatible know the code (`tools/executor.py:352`) but record nothing;
  Codex, agy, Copilot, OpenCode give no command results. With nothing recorded
  the wave gate refuses a verification subtask ("no test ran"). Unchanged here.
- A crash hidden by a pipe (`vitest | tail`, no failure word) still reads as
  passed: the exit code is then not known.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 non-zero exit is failed | new tests in `tests/test_test_evidence_gate.py` | pre-merge |
| O2 later green clears | same file | pre-merge |
| O3 no result, no run | same file | pre-merge |

## Steps

1. `agents/test_evidence.py:341-355`: add `exit_code`. `agents/act_loop_hooks.py:268-294`:
   handle failure, background and interrupted as above → verify by the new tests, red first.
   Deps: none
   Traps: complexity limits; hook never raises.
   Skills: none
2. `core/client.py:1156-1160`: add `HookMatcher(hooks=[test_evidence_posttool_hook])`
   to `PostToolUseFailure` → verify by a wiring test in `tests/test_act_loop_wiring.py`.
   Deps: 1
   Traps: keep the existing `make_failure_hook` matcher.
   Skills: none
3. `CHANGELOG.md` line under Unreleased.
   Deps: 1
   Traps: none
   Skills: none

## Tests

`pytest tests/test_test_evidence_gate.py tests/test_act_loop_wiring.py tests/test_new_app_languages.py`, ruff.

## Rollback

Revert the commit.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_test_evidence_gate.py tests/test_act_loop_wiring.py tests/test_new_app_languages.py` → 10 failed, 114 passed
- 1: `pytest tests/test_test_evidence_gate.py tests/test_act_loop_wiring.py tests/test_new_app_languages.py` → 124 passed
- 2: `pytest tests/test_test_evidence_gate.py tests/test_act_loop_wiring.py tests/test_new_app_languages.py` → 124 passed (wiring test)
- 3: CHANGELOG.md
- O1: `pytest tests/test_test_evidence_gate.py tests/test_act_loop_wiring.py tests/test_new_app_languages.py` → 124 passed
- O2: `pytest tests/test_test_evidence_gate.py tests/test_act_loop_wiring.py tests/test_new_app_languages.py` → 124 passed
- O3: `pytest tests/test_test_evidence_gate.py tests/test_act_loop_wiring.py tests/test_new_app_languages.py` → 124 passed

## Review triage

- codex-diff r1: 2 findings
- codex-diff r1 F1 [blocker] a test started with `&` counted as passed before it ended => fixed (apps/backend/agents/test_evidence.py)
- codex-diff r1 F2 the wording of zsh for a missing runner was not known => fixed (apps/backend/agents/test_evidence.py)
