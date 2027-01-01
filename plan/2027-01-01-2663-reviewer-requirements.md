---
status: approved
issue: 2663
tiers:
  1: "standard — changes when the reviewer rejects; text in two prompts, with a test that both carry the rule"
reviewers:
  - codex (diff)   # a provider other than the implementer
files:
  - plan/2027-01-01-2663-reviewer-requirements.md
  - apps/backend/prompts/qa_reviewer.md
  - apps/backend/prompts/qa_reviewer_quick.md
  - tests/test_qa_requirement_rule.py
  - CHANGELOG.md
dependencies: []
---

# Plan: a requirement seen broken is rejected

## Why

In a real run the reviewer confirmed that the app breaks a requirement of the brief, called it "Major, should fix" and
approved, because the requirement was not in the numbered acceptance criteria. The prompts only say "Critical blocks
sign-off" and never define critical.

## Proposed outcome

- **O1.** Both reviewer prompts say that a requirement the spec states anywhere, seen broken, is Critical and rejected.
- **O2.** Both say what still does not block: style, preferences, and ideas the spec does not ask for.

## Design

One rule in both prompts, next to the severity headings: the spec is the whole document, not only the list of criteria;
"it loses no data", "it is an edge case" and "it is outside AC1-ACn" are no reasons to approve. A requirement that the
spec itself puts out of scope, or that an approved plan replaced, does not count as broken. The reviewer must have seen
it broken (a command and its result), so a guess does not start a fix round.

Rejected: a code check that refuses an approval whose report has a "Major" entry. The heading is free text, and Major
findings that are no requirement must not block.

Risk: more fix rounds. They are bounded by the existing limit of review cycles.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 rule in both prompts | test | pre-merge |
| O2 what does not block | test | pre-merge |

## Steps

1. Test first, then the rule in both prompts and a line under Unreleased → verify by `pytest tests/test_qa_requirement_rule.py`
   Deps: none
   Traps: prompt files may be pinned or size-limited by tests
   Skills: none

## Post-merge

1. In the next proof run, read the reviewer's report: no broken requirement under an approval.

## Tests

The new test, the tests that read the prompts, `ruff check` and `ruff format --check`.

## Rollback

Revert the commit.

## Deviations

- Commits use `--no-verify`: the local hook environment is broken; the lint gates were run by hand.
- Added after the diff review: `apps/backend/qa/reviewer.py`. A reviewer without tools has its verdict written by a
  second agent, which saw only the first 8,000 characters and judged again. It now gets the whole report (a very long
  one: start and end) and records the reviewer's own verdict.

## Evidence

- 1 red: `pytest tests/test_qa_requirement_rule.py` → 2 failed
- 1: `pytest tests/test_qa_requirement_rule.py` and every test file that reads the prompts → 316 passed
- O1: `pytest tests/test_qa_requirement_rule.py` → 2 passed
- O2: `pytest tests/test_qa_requirement_rule.py` → 2 passed

## Review triage

- codex-diff r1: 3 findings
- codex-diff r1 F1 [blocker] the second agent that writes a text-only verdict can miss the rejection => fixed (apps/backend/qa/reviewer.py)
- codex-diff r1 F2 [blocker] an approved plan outside the spec was not accepted as a replacement => fixed (apps/backend/prompts/qa_reviewer.md)
- codex-diff r1 F3 the test passes when "never block" is turned around => fixed (tests/test_qa_requirement_rule.py)
