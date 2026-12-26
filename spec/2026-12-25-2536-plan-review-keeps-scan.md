---
status: approved
issue: 2536
intent: intent/2026-12-25-2536-plan-review-keeps-scan.md
---

# Spec: a plan sent back for review keeps which scan result was approved

Decided by the manager on the owner's pre-approval of 2026-12-23. This covers
every point below.

## Design

1. `services/task_control.py`, `write_control`: on `review_reason="plan_review"`
   remove `planApproved`, `planApprovedBy` and `planApprovedAt` only. Keep
   `planApprovedSpec`, `planApprovedScan` and `planScanNamed`.
2. `record_plan_approval(..., named=True)` stores `planScanNamed`, the scan hash
   a person named. `approve-plan` passes it when the caller sent `scan_digest`.
   A later approval that names nothing leaves the note.
3. `question_guards.scan_held` with a record:
   - hashes differ from the files on disk: held;
   - `planApproved` present: not held (as today);
   - sent back: not held only for a plan approval (the task page's `scanHold`
     and `approve-plan`) at the `plan_review` pause, when `planScanNamed` is this
     scan result and the verdict carries a `content` hash. A scanner crash has
     none, so two crashes read the same and are asked about again. Every other caller decides as if there were no record: the
     monitor, Start, delegation and merge fall back to `review_state.json`.
4. Reject-plan removes all six keys (`clear_plan_approval`).
5. The comment in `services/process_monitor.py` and the guide
   `docs/docs/concepts/delegation.md` are corrected to match.

So a sent-back record can hold more than today, and releases only what a person
named, at the step that also renews the approval the build's gate checks.

## Alternatives rejected

- Keep the record and let it release everywhere (the first draft). A build that
  its own gate stopped after a replan would be recorded as completed (#2447).
- Keep it without `planScanNamed`: an approval recorded unseen over an automatic
  review approval would release a later plan.
- Drop the record when nothing was named: a changed warning could again be
  released by an old review approval, which is this issue's fault.
- Drop the fallback to `review_state.json` in `scan_held`: that is #2480.
- Add the scan hash to `review_state.json`: option C of #2480.

## Risks

- After a plan went back to review, a CLI or automatic review approval no longer
  releases a **changed** warning on the web. A person approves it on the task
  page. This is already so when the plan was not sent back.
- A run that exits between the send-back and the approval parks the task as
  `injection_scan`, and the person is asked again, as today. The guide and the
  changelog say so.
- Tasks sent back before this release have already lost the record. They behave
  as before until a person approves again. No migration.

## Not covered

- Older than this change, read from the code: with `planApproved` still present, a
  later scanner crash has the same hash as the approved one and is covered by it.
- The build's own scan gate still goes on after any valid review approval (#2480).
- Older than this change, read from the code and not reproduced: after an
  approval with no send-back, a changed plan makes the build's gate pause while
  the web record still covers the warning. The monitor may record it completed,
  or with `kubejob` the page offers no approve control.

## Verification

- O1, O2, O3: `test_scan_approval_kept.py`, including a build stopped after a
  replan, an approval that named no warning, a scanner crash and the monitor's
  send-back.
- O2: `test_a_new_warning_outranks_a_valid_review_approval`, whose last part
  expected the old approval to cover the new warning.
