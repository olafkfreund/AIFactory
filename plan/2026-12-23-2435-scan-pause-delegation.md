---
status: draft
issue: 2435
spec: spec/2026-12-23-2435-scan-pause-delegation.md
tiers:
  1: "heavy - security: the hold on content that may carry a prompt injection"
  2: "light - documentation"
reviewers:
  - agy (plan)   # a second look for a path that still posts, or a task that cannot be released
  - agy (diff)   # the implementer's blind spots
files:
  - apps/web-server/server/services/question_guards.py
  - apps/web-server/server/services/task_control.py
  - apps/web-server/server/services/delegation_runner.py
  - apps/web-server/server/services/merger.py
  - apps/web-server/server/services/agent_kubejob.py
  - apps/web-server/server/routes/pr.py
  - apps/web-server/tests/test_scan_pause_delegation.py   # new
  - apps/web-server/tests/test_pause_copilot_guard.py
  - docs/docs/concepts/delegation.md
  - CHANGELOG.md
  - intent/2026-12-23-2435-scan-pause-delegation.md
  - spec/2026-12-23-2435-scan-pause-delegation.md
  - plan/2026-12-23-2435-scan-pause-delegation.md
dependencies: []
---

# Plan: a task held by the content scan is not delegated

Decided by the manager on the owner's pre-approval of 2026-12-23.

A content scan pause does not stop delegation. `paused_reason` lacks
`injection_scan`, and in subprocess mode the reason is only in the plan file,
from which the worktree sync removes it. The hold is read from the scan's own
`injection_scan.json` instead. The scan, the coder's gate, the board and
**Recover** do not change. `approve-plan` also stores the hash of `spec.md`.

`approve-plan` still refuses a control state of `injection_scan` (`kubejob`).
There the path is **Recover**, then approve-plan.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A planning run that ends in a scan pause posts nothing and assigns no agent, also after the worktree sync | `test_a_planner_scan_pause_survives_the_sync_until_approval` | pre-merge |
| O2 A held task refuses delegation, merge, PR and dispatch, with or without a control reason | `test_scan_pause_delegation.py`, `test_pause_copilot_guard.py` | pre-merge |
| O3 After approval, or a clean rescan, the plan is posted; an approval of other content is not enough | `test_scan_pause_delegation.py` | pre-merge |

## Steps

1. The fix and its tests.
   - `question_guards.py`: add `REVIEW_PAUSE_REASONS = ("plan_review",
     "injection_scan", "needs_input")`; `paused_reason` accepts
     `(*REVIEW_PAUSE_REASONS, "approval_rejected")`. Add `_scan_held` and
     `held_reason` as in the spec; `require_unpaused` uses `held_reason`.
   - `task_control.py`: `spec_digest(spec_dir)` (SHA-256 of `spec.md`, "" when
     unreadable); `record_plan_approval` stores it as `planApprovedSpec`, which
     joins `_PLAN_APPROVAL_KEYS`.
   - `delegation_runner.py`: `_require_not_paused(..., scan=True)` uses
     `held_reason`, else `paused_reason`. The first call passes
     `scan=planned or _has_subtasks(spec_dir)`.
   - `merger.py`: both `paused_reason` calls become `held_reason`.
   - `routes/pr.py`: create uses `require_unpaused`.
   - `agent_kubejob.py`: delete `_REVIEW_PAUSE_REASONS` and use
     `question_guards.REVIEW_PAUSE_REASONS`.
   - Tests: the new `test_scan_pause_delegation.py`; add `injection_scan` to
     `PAUSES` in `test_pause_copilot_guard.py`.
   → verify by the first command under Tests.
   Deps: none
   Traps: run tests with a temporary HOME and `-o asyncio_mode=auto`
   Skills: none
2. `docs/docs/concepts/delegation.md`: one paragraph before "Provider
   differences" on the scan pause and how to release it. `CHANGELOG.md`: one
   line under `[Unreleased]` / `Fixed` → verify by reading the diff.
   Deps: 1
   Traps: none
   Skills: none

## Tests

- `HOME=$(mktemp -d) pytest apps/web-server/tests/test_scan_pause_delegation.py apps/web-server/tests/test_pause_copilot_guard.py -o asyncio_mode=auto -q`: all pass.
- The web server suite in CI: no new failure.

## Rollback

Revert the commit. No data or schema changes.

## Deviations

None yet.

## Evidence

## Review triage
