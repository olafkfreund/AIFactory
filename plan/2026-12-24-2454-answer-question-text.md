---
status: approved
issue: 2454
tiers:
  1: "light: one sentence in two files, checked by a test in each existing test file"
reviewers:
  - agy (diff)   # both tools say the same, nothing else changes
files:
  - plan/2026-12-24-2454-answer-question-text.md
  - apps/web-server/server/mcp_remote/tools.py
  - apps/backend/agents/tools_pkg/tools/task_control.py
  - tests/test_mcp_remote.py
  - tests/test_mcp_task_control.py
  - CHANGELOG.md
dependencies: []
---

# Plan: say in answer_question that the agent passes on a person's answer

## Why

Both `answer_question` tools say only "Answer a factual question on a task paused
for human input." An agent can read that as leave to answer by itself, and the
answer is then recorded under the key owner's name.

## Proposed outcome

- **O1.** Both tools tell the agent to pass on what a person said and not to
  answer by itself.

## Design

Add one sentence to both descriptions: "Pass on what a person said; do not answer
it yourself." It is guidance, not a guard: the server cannot see who
wrote the answer. A guard would change the approved design of Factory#3906.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 both tools say it | `pytest tests/test_mcp_remote.py tests/test_mcp_task_control.py -k passes_on` | pre-merge |

## Steps

1. The description of `answer_question` in `mcp_remote/tools.py` and
   `tools_pkg/tools/task_control.py`, one test in each test file, one changelog line.
   Check: the command in the table.
   Deps: none
   Traps: the two texts stay equal.
   Skills: none

## Post-merge

1. Nothing.

## Tests

`pytest tests/test_mcp_remote.py tests/test_mcp_task_control.py`

## Rollback

Revert the commit.

## Deviations

None yet.

## Evidence

- 1: 5a4ed93109
- 1: `pytest tests/test_mcp_remote.py tests/test_mcp_task_control.py` → 98 passed
- O1: `pytest tests/test_mcp_remote.py tests/test_mcp_task_control.py -k passes_on` → 2 passed, with the code of dev 2 failed

## Review triage

- agy-diff r1: 0 findings
