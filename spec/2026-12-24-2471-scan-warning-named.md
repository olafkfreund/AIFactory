---
status: approved
issue: 2471
intent: intent/2026-12-24-2471-scan-warning-named.md
---

# Spec: approve-plan does not count a content-scan warning nobody was shown

Decided by the manager on the owner's pre-approval of 2026-12-23. This covers
every point below.

## Design

1. `routes/plan_approval.py`, `_require_plan_review`: with no `scan_digest`,
   answer 409 when `question_guards.scan_held` is true and the pause reason is
   one the page can approve (`plan_review`, none) or `injection_scan`. The text:
   `the content scan holds this task: a person must read the findings on the
   task page and approve there`. A task in another state, such as a built one,
   keeps `task is not awaiting plan review`, because the page cannot approve it
   before Recover.
2. The same function reads the verdict digest before its scan checks and returns
   it. The route passes it to `task_control.record_plan_approval` on the queued
   path and on the restart path. A warning written after the read is not stored
   as approved, so the web holds the task.
3. The task page already sends `scan_digest` (#2447). No frontend change.
4. MCP tools: no code change. Both put the server's 409 body in their error
   text. They send no digest.
5. `delegation.md`: remove "the MCP tool cannot send it, use Recover, then
   approve-plan". Say that the build's own gate accepts more than the web does.

## Alternatives rejected

- Do not store `planApprovedScan` when no digest is sent: the request answers 200
  and the build stops later, which looks like a lost approval.
- Require `scan_digest` always: breaks MCP approval of clean tasks.
- Give the MCP tools a digest argument: an agent could then approve a warning no
  person read.

## Risks

- A script that approved a flagged, paused-for-review task without a digest now
  gets 409. That is the fix.
- MCP-only users cannot approve a held task. They use the page.

## Not covered

The owner decides these, because each reverses or extends #2435 and changes
unattended runs. Reproduced on the fixed code, with a flagged verdict on disk.

| Case | Web hold | Coder gate |
|---|---|---|
| Approved by `auto`, `auto-simple` or `trusted-plan:*` | none; `approve-plan` without a digest answers 200; Job pause check false | passes |
| Approved by a person before the first scan | held | passes |
| Approved before this change without `scan_digest` | none | passes |

The digest is checked by `approve-plan` only. `review_state.json`, the coder's
scan gate and `review.py` do not change.

## Verification

- O1, O5: `test_scan_approval_named.py`, the refused tests (they read the 409 text).
- O2: the "written during approval" tests, queued and restart, and the
  unreadable-verdict test.
- O3: `test_scan_hold_board.py` and `PlanReviewSection.scan.test.tsx`.
- O4: `test_a_task_without_a_hold_is_approved_as_before` and
  `test_a_warning_already_approved_needs_no_digest_again`.
