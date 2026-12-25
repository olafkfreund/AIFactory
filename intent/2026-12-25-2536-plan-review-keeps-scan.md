---
status: approved
issue: 2536
author: olafkfreund
---

# Intent: a plan sent back for review keeps which scan result was approved

Decided by the manager on the owner's pre-approval of 2026-12-23. This covers
every point below.

## Problem

A person approves a task and its content-scan warning. The web-server records
the hashes of `spec.md` and of the scan result (`planApprovedSpec`,
`planApprovedScan`). Any `write_control(review_reason="plan_review")` removes
both with the plan approval. `scan_held` then falls back to
`review_state.json`, which hashes `spec.md` and the plan, not the scan.
Reproduced in unit tests:

- **A new result is covered by an old approval.** The scan result changes and
  the plan does not. The task is not held and `approve-plan` without
  `scan_digest` answers 200.
- **An unchanged result is asked about twice.** The plan changes and the scan
  result does not. The task is held again for the same warning.

## Proposed outcome

- **O1.** After a plan goes back to review, approving the new plan does not ask
  again about a warning a person approved from its findings, while the spec and
  the scan result are unchanged. This is about the new plan approval at the
  `plan_review` pause. A run that ends before it can ask again, and a scanner crash does.
- **O2.** A changed spec or scan result needs a new approval, also when the review approval of the plan is still valid.
- **O3.** The plan approval itself is still removed, as today.

## Affected users and systems

Portal users and API callers on tasks with a content-scan warning.

## Constraints

- When in doubt, ask again.
- Nothing is released that today's code holds, except that one plan approval.
- No new dependency, setting, table or service.
- Independent of #2480. Its question (which approvals may release a warning)
  stays open for the owner.

## Open questions

None for this scope.
