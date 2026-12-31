---
status: approved
issue: 2626
tiers:
  1: "light — the text of one rule and its copies, held together by a test"
reviewers:
  - codex   # diff review: the rule must not stop a coder from asking when it should
files:
  - plan/2026-12-31-2626-ask-only-outside-plan.md
  - apps/backend/prompts_pkg/prompt_generator.py
  - apps/backend/prompts/coder.md
  - apps/backend/prompts/coder_quick.md
  - apps/backend/prompts/solo.md
  - tests/test_ask_human_rule.py
  - CHANGELOG.md
dependencies: []
---

# Plan: a coder asks only about changes outside the whole plan

## Why

The last step of a build found a bug in a file of an earlier, finished step. The coder stopped and asked a
person whether it may fix it. It read its own file list as the limit, and two prompts say exactly that:
"Modify only listed files".

## Proposed outcome

- **O1.** Every coder prompt says that a bug in a file of a finished subtask is fixed there, with a test,
  without a question.
- **O2.** The coder still asks about unclear requirements, changes outside the whole plan and destructive or
  irreversible changes.

## Design

Change the wording of the rule, not the question tool. The exception covers finished subtasks only: a parallel
worker must not edit a file that another worker is writing.

Rejected: refusing such questions in code. The code cannot tell a needless question from a good one.

Risk: a coder changes more than it should. The final checks and the reviewer agent still see the whole diff.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 the exception is in every coder prompt | `tests/test_ask_human_rule.py` | pre-merge |
| O2 the three reasons to ask are still there | `tests/test_ask_human_rule.py` | pre-merge |

## Steps

1. `prompt_generator.py`: `ASK_HUMAN_RULE`, `ask_human_file_rule` and the "Important" list; the same text in
   `coder.md`, `coder_quick.md` and `solo.md` → verify by `pytest tests/test_ask_human_rule.py tests/test_ask_human_pause.py tests/test_ask_human_tool.py`
   Deps: none
   Traps: `coder.py` replaces `ASK_HUMAN_RULE` in `solo.md` by exact text, so the copies must be identical.
   Skills: none

## Tests

The command of the step, then the whole suite in CI.

## Rollback

Revert the commit.

## Deviations

None yet.

## Evidence

- 1: `pytest tests/test_ask_human_rule.py tests/test_ask_human_pause.py tests/test_ask_human_tool.py and the prompt tests` → 135 passed
- O1: tests/test_ask_human_rule.py
- O2: tests/test_ask_human_rule.py

## Review triage
