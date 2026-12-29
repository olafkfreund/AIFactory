---
status: approved
issue: 2603
tiers:
  1: "standard — one new field in an answer, with a regression test"
reviewers:
  - codex (diff)   # a provider other than the implementer
files:
  - plan/2026-12-29-2603-intake-says-hand-over.md
  - apps/web-server/server/routes/from_issue.py
  - tests/test_from_issue_route.py
dependencies: []
---

# Plan: from-issue says whether AIFactory starts the test itself (#2603)

## Why

AIFactory hands a finished intake build to TFactory. The answer of from-issue does not say
so, and CFactory's card would start a second paid test run (CFactory#763).

## Proposed outcome

- **O1.** The answer of `POST /api/tasks/from-issue`, also for an issue taken in before,
  has `tfactory_handoff`: true when the task opted in and TFactory is configured.

## Design

Read back what the hand-over itself reads: `wants_auto_handoff(spec_dir)` and
`tfactory_config()["base_url"]`. Rejected: answering from the deployment setting, which is
wrong for an older task that was taken in under another setting. A build that commits
nothing is still not handed over; CFactory says so after 15 minutes.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 the answer says who starts the test | `test_answer_says_whether_the_build_is_handed_over` | pre-merge |

## Steps

1. `from_issue.py`: `_hands_over`, in both answers → verify by the new test
   Deps: none
   Traps: lazy import of the backend module, as `load_task_metadata` is
   Skills: none

## Tests

`pytest tests/test_from_issue_route.py`

## Rollback

Revert the pull request. CFactory then behaves as before.

## Deviations

- A build TFactory already took answers true by its record, whatever the settings say now (review r1 F1).

## Evidence

- 1: `pytest tests/test_from_issue_route.py tests/test_from_issue_repo_binding.py` → 82 passed
- O1: tests/test_from_issue_route.py

## Review triage

- codex-diff r1: 2 findings
- codex-diff r1 F1 [blocker] a changed setting made the answer wrong for a build already handed over => fixed (tests/test_from_issue_route.py)
- codex-diff r1 F2 a failed read could hide a build that had started => fixed (apps/web-server/server/routes/from_issue.py)
- codex-diff r2: 1 finding
- codex-diff r2 F1 [blocker] a hand-over taken without a commit was not recognised => fixed (tests/test_from_issue_route.py)
