---
status: draft
issue: 2435
intent: intent/2026-12-23-2435-scan-pause-delegation.md
---

# Spec: a task held by the content scan is not delegated

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- `question_guards.REVIEW_PAUSE_REASONS = ("plan_review", "injection_scan",
  "needs_input")` is the one list. `paused_reason` adds `approval_rejected` to
  it. `agent_kubejob` uses it in place of its own `_REVIEW_PAUSE_REASONS`.
- Subprocess mode records no scan pause in the control state, and the monitor's
  worktree sync strips `status` and `reviewReason` from the plan file. So the
  hold is read from `injection_scan.json` in the source spec folder, which the
  scan writes itself and the sync never mirrors.
- `question_guards.held_reason` is `paused_reason`, else `injection_scan` when
  the verdict is `flagged` in mode `on` (or the file cannot be read) and no
  approval covers the task. An approval covers it when
  `ReviewState.is_approval_valid` is true, or the spec hash that `approve-plan`
  stores in the control state (`planApprovedSpec`) still matches `spec.md`.
  The second rule is needed because planning rewrites the plan after the
  approval, which makes the first one false.
- `require_unpaused`, the merger and `delegation_runner` use `held_reason`.
  `pr.create` uses `require_unpaused`.
- Before a planning run, `delegation_runner` checks the control state only. The
  run scans again, so cleaned content releases the task. The checks before the
  post and before the assignment include the scan hold.

Callers of `require_unpaused` (`pr`, `github`, `worktree_merge`, `approval`,
`pr_endgame`, `auto_fix_service`, the Copilot dispatch in `execution`) now
refuse a held task in both modes. That is intended. `approve-plan`, **Start**,
**Recover** and board moves do not use it, so none of them is blocked.

Release:

- Subprocess mode: the control state holds no reason, or `plan_review`, so
  `approve-plan` works.
- `kubejob`: Recover clears the control reason, then `approve-plan` works.
- A task with no plan yet: remove the flagged content and press **Start**. The
  new scan writes `pass`.
- A board move or Recover alone releases nothing.

## Alternatives rejected

- Only add `injection_scan` to `paused_reason`, as the issue suggests: the
  subprocess test still fails.
- Read the claim in the plan file: the worktree sync removes it.
- Record `injection_scan` in the control state from the process monitor:
  `approve-plan` would then refuse in subprocess mode, and delegation can read
  before the monitor writes.
- Accept any `planApproved`: an approval of older content would lift the hold.
- Let `approve-plan` accept `injection_scan`: a wider change to what an approval
  covers, against a test from #2262. Possible follow-up.
- Scan again in the guard: fails open on an error, and depends on picking the
  same folder the coder scanned.

## Risks

- A task flagged before this change still has its verdict file, so merge and
  pull request are refused until a person approves it.
- The stored spec hash covers `spec.md` only. A repository file that changes
  after an approval is flagged by the coder's gate, but the guard still accepts
  the approval.
- `review_state.json`, and in subprocess mode the verdict and control files,
  can be written by an in-pod agent with the server's uid (#1932).
- The simple-task path approves its own plan (`auto-simple`). The coder's gate
  accepts that today, and so does this guard.

## Verification

- O1: `test_a_planner_scan_pause_survives_the_sync_until_approval`.
- O2: `test_dispatch_to_copilot_refuses_a_held_task`,
  `test_the_merger_skips_a_held_task`, and the `injection_scan` cases in
  `test_pause_copilot_guard.py`.
- O3: the O1 test,
  `test_a_job_scan_pause_is_lifted_by_recover_then_approval` and
  `test_a_rescan_of_cleaned_content_lifts_the_hold`.
- Stale approval: `test_an_approval_of_other_content_does_not_lift_the_hold`.
