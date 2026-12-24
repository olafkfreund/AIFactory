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
- Decided by the manager on the owner's pre-approval of 2026-12-23:
  the stored digest has three cases. A readable `spec.md` gives its hash. A
  missing one gives the marker `missing`, which an approval records and can
  match. Any other read error gives nothing, which never matches. A control
  state without `planApprovedSpec` never matches.
- Decided by the manager on the owner's pre-approval of 2026-12-23:
  a `kubejob` Job writes its verdict inside its pod, so the control plane's copy
  would stay `flagged` after the content is cleaned. When a planning or build
  Job ends, done or failed, without a confirmed pause, and the source verdict is
  `flagged`, the web server runs `run_scan_gate` again on the tree that
  `_pause_confirmed` uses. It runs in a thread, before delegation continues. The
  Job's claim is not read. If the tree cannot be listed or the scan raises, the
  old verdict stays. A scan that crashes writes `flagged`.
- `require_unpaused`, the merger and `delegation_runner` use `held_reason`.
  `create_pr_from_task` uses `require_unpaused`.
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
  new scan writes `pass`. With `kubejob`, press **Recover**, then **Start**; the
  web server's scan writes `pass` when the Job ends.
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
- Fetch `injection_scan.json` from the Job: it would take the Job's word.

## Risks

- A task flagged before this change still has its verdict file, so merge and
  pull request are refused until a person approves it. Decided by the manager on the owner's pre-approval of 2026-12-23:
  if it was already built, `approve-plan` answers 409 `task is not awaiting plan
  review`. Press **Recover** first, then approve. The docs say so and a test
  checks the order.
- With `kubejob` the web server scans its own tree, which may differ from the
  files in the Job's pod. It is the tree the pause confirmation already trusts.
- The stored spec hash covers `spec.md` only. A repository file that changes
  after an approval is flagged by the coder's gate, but the guard still accepts
  the approval.
- `review_state.json`, and in subprocess mode the verdict and control files,
  can be written by an in-pod agent with the server's uid (#1932).
- The simple-task path approves its own plan (`auto-simple`). The coder's gate
  accepts that today, and so does this guard.

## Verification

All in `test_scan_pause_delegation.py` unless named.

- O1: `test_a_planner_scan_pause_survives_the_sync_until_approval`.
- O2: `test_dispatch_to_copilot_refuses_a_held_task`,
  `test_create_pr_refuses_a_held_task_without_a_control_reason`,
  `test_pr_merge_refuses_a_held_task_without_a_control_reason`,
  `test_the_merger_skips_a_held_task`,
  `test_the_merger_leaves_a_held_tasks_status`,
  `test_an_unreadable_verdict_file_holds_the_task`, and the `injection_scan`
  cases in `test_pause_copilot_guard.py`.
- O3: the O1 test,
  `test_a_job_scan_pause_is_lifted_by_recover_then_approval`,
  `test_a_rescan_of_cleaned_content_lifts_the_hold`,
  `test_a_valid_review_approval_covers_the_hold`,
  `test_a_board_move_and_recover_do_not_release_the_hold` and
  `test_a_task_built_before_the_hold_is_released_by_recover_then_approval`.
- O4: `test_a_cleaned_task_is_released_when_its_packed_job_ends` (cleaned and
  still flagged, done and failed), `test_only_a_flagged_verdict_is_rescanned`
  and `test_a_rescan_that_cannot_run_keeps_the_verdict`.
- Stale approval and digest: `test_an_approval_of_other_content_does_not_lift_the_hold`,
  `test_an_approved_task_without_spec_md_stays_released`,
  `test_two_failed_reads_release_nothing` and
  `test_a_state_without_a_spec_digest_never_matches`.
