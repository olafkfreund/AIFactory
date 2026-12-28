---
status: approved
issue: 2547
---

# A scan approval releases only the warning a person saw, in both build kinds

## Problem

#2547 asks to confirm that a Kubernetes Job's scan pause has no approve control.

- **The reported gap is not confirmed.** For a first pause the task page shows
  the finding and approve-plan with its digest answers 200, for an in-server
  build and a Job (server test and `PlanReviewSection` page tests, 19 passed).
  What follows are other gaps found while confirming it.
- **"A new finding always asks again" is false.** After that approval, a new
  finding in a repo file (`CLAUDE.md`, `README.md`) does not stop the build.
  The build's gate asks only whether spec and plan are unchanged.
- **A Job can end held with no way to approve.** When its gate passes and the
  web holds the task, the Job is recorded `completed`. approve-plan answers 409,
  and the completion, with any TFactory handoff, is emitted. An in-server build
  is parked instead (#2447).

## Proposed outcome

- **O1.** An approval that named a warning releases that warning only, at the build's
   gate and at the control plane's Job pause check.
- **O2.** A Job that finishes while the task holds a warning is parked as
   `injection_scan` and can be approved. No completion is emitted.
- **O3.** The warning a Job found can be shown and approved, also when the control
   plane's tree differs or has no finding. It never clears or replaces a warning
   the control plane holds: that one is approved first.

## Affected

`review/state.py`, `security/content_scan.py`, `agents/coder.py`,
`routes/plan_approval.py`, `services/agent_kubejob.py`, CHANGELOG, tests.
No page change.

## Constraints

- #2480 (which approvals may release a warning) is the owner's and stays open.
  The gate still passes under automatic approvals, approvals given before the
  first scan and approvals that named nothing. A finished Job that holds a
  warning under one of them is now parked, as an in-server build is, and the
  approval reruns it.
- #2536 merges first.

## Open questions

1. The reported gap is not confirmed. Are outcomes 1 to 3 accepted under #2547,
   or should the issue be closed and these filed apart?
2. Outcome 1 is the narrow part of #2480 option C: only approvals that named a
   warning. Is that accepted here?
3. Outcome 3 relaxes #1984 in one direction: a Job's claimed warning can add a
   hold that the control plane's own scan does not find. Is that accepted?
