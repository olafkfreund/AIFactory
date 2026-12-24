---
status: approved
issue: 2435
intent: intent/2026-12-23-2435-scan-pause-delegation.md
---

# Spec: a task held by the content scan is not delegated

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23. This also covers every point below.

The hold:

- `question_guards.REVIEW_PAUSE_REASONS = ("plan_review", "injection_scan",
  "needs_input")` is the one list. `paused_reason` adds `approval_rejected` to
  it. `agent_kubejob` uses it in place of its own list.
- Subprocess mode records no scan pause in the control state, and the monitor's
  worktree sync strips `status` and `reviewReason` from the plan file. So the
  hold is read from `injection_scan.json` in the source spec folder, which the
  scan writes itself and the sync never mirrors.
- `question_guards.held_reason` is `paused_reason`, else `injection_scan` when
  the verdict is `flagged` in mode `on` (or cannot be read) and no approval
  covers the task.
- `require_unpaused` and the merger use `held_reason`. `delegation_runner` asks
  for the pause and the scan hold separately: a resuming answer may pass
  `needs_input`, never a scan warning.
  `create_pr_from_task` uses `require_unpaused`.
- Before a planning run, `delegation_runner` checks the control state only. The
  run scans again. The checks before the post and before the assignment include
  the scan hold.

What an approval covers:

- `approve-plan` stores two hashes in the control state: `planApprovedSpec`
  (`spec.md`) and `planApprovedScan` (the verdict file). Where they are stored,
  both must still match, and nothing else counts. Planning may rewrite the plan.
- The verdict file gets a new field `content` when it is flagged: a hash of the
  files that matched. So new text with the same pattern in the same file is a
  new warning.
- With no stored web approval (CLI or `auto-simple` approval),
  `ReviewState.is_approval_valid` decides.
- A file that cannot be read as UTF-8 text has no hash. An unreadable `spec.md`
  or verdict matches no approval, and `ReviewState` is not asked.
- A missing `spec.md` gives the marker `missing`. Only a stored approval can
  match it. `ReviewState` hashes a missing and an unreadable file alike, so it
  is not asked.

Why the hash, and not dropping the approval when a task pauses: subprocess mode
never writes `injection_scan` to the control state. After a planner or build run
the monitor writes `backlog`, `completed` or `errors`, so there is no moment to
drop the keys, and an old spec hash would release a new warning. The hash works
in both modes, also after Recover or a board move. So it is the only mechanism.

`kubejob`:

- A Job writes its verdict inside its pod. The web server does not scan again to
  release a task. A flagged verdict stays until a person approves.
- `_pause_confirmed` already scans the web server's tree when a Job claims a
  scan pause. That scan no longer replaces an existing
  verdict, flagged or unreadable, with a cleaner one.

Callers of `require_unpaused` (`pr`, `github`, `worktree_merge`, `approval`,
`pr_endgame`, `auto_fix_service`, the Copilot dispatch in `execution`) now
refuse a held task in both modes. That is intended. So Auto-Fix answers 409 for
a held task. `approve-plan`, **Start**, **Recover** and board moves do not use
it, so none of them is blocked.

Release:

- Subprocess mode: `approve-plan`. Or remove the flagged content, and the task's
  own next scan writes `pass` (**Start** for a task with no plan yet).
- `kubejob`: **Recover**, then `approve-plan`. Cleaning alone releases nothing.
- A board move or Recover alone releases nothing.

## Alternatives rejected

- Only add `injection_scan` to `paused_reason`, as the issue suggests: the
  subprocess test still fails.
- Read the claim in the plan file: the worktree sync removes it.
- Record `injection_scan` in the control state from the process monitor:
  `approve-plan` would then refuse in subprocess mode, and delegation can read
  before the monitor writes.
- Accept any `planApproved`: an approval of older content would lift the hold.
- Drop the approval keys in `write_control` on `injection_scan`: covers
  `kubejob` only.
- Let `approve-plan` accept `injection_scan`: a wider change to what an approval
  covers, against a test from #2262. Possible follow-up.
- Scan again in the guard: fails open on an error, and depends on picking the
  same folder the coder scanned.
- Scan again in the web server when a `kubejob` Job ends, to release cleaned
  content: the web server's tree can differ from the Job's tree (the builds
  worktree stays on the base branch, or is absent), so it could clear a real
  warning.
- Fetch `injection_scan.json` from the Job: it would take the Job's word.

## Risks

- A task flagged before this change still has its verdict file, so merge and
  pull request are refused until a person approves it. If it was already built,
  `approve-plan` answers 409 `task is not awaiting plan review`. Press
  **Recover** first, then approve. The docs say so and a test checks the order.
- Any later edit of a flagged file, also an unrelated line, needs a new
  approval. That fails closed.
- A task approved before its first scan is held when that scan flags: the
  person has not seen the warning. Recover, then approve again.
- A CLI or `auto-simple` approval is not bound to the warning. The coder's gate
  accepts it too.
- A scanner crash has no `content`, so two crashes look the same.
- `review_state.json`, and in subprocess mode the verdict and control files, can
  be written by an in-pod agent with the server's uid (#1932).

## Verification

All in `test_scan_pause_delegation.py` unless named.

- O1: `test_a_planner_scan_pause_survives_the_sync_until_approval`.
- O2: `test_dispatch_to_copilot_refuses_a_held_task`,
  `test_create_pr_refuses_a_held_task_without_a_control_reason`,
  `test_pr_merge_refuses_a_held_task_without_a_control_reason`,
  `test_the_merger_skips_a_held_task`,
  `test_the_merger_leaves_a_held_tasks_status`,
  `test_the_verdict_decides_the_hold`,
  `test_an_unreadable_verdict_file_holds_the_task`, and the `injection_scan`
  cases in `test_pause_copilot_guard.py`.
- O3: the O1 test,
  `test_a_job_scan_pause_is_lifted_by_recover_then_approval`,
  `test_a_board_move_and_recover_do_not_release_the_hold`,
  `test_a_task_built_before_the_hold_is_released_by_recover_then_approval`,
  `test_an_approval_of_other_content_does_not_lift_the_hold`,
  `test_an_old_approval_does_not_release_a_new_warning` (Recover, board move, no
  control reason) and `test_a_new_warning_outranks_a_valid_review_approval`.
- O4: `test_a_cleaned_packed_task_stays_held_until_a_person_approves` and
  `test_the_next_scan_of_cleaned_content_lifts_the_hold`.
- Digests: `test_an_unreadable_spec_matches_no_approval`,
  `test_a_missing_spec_needs_the_recorded_digest`,
  `test_an_approved_task_without_spec_md_stays_released` and
  `test_a_valid_review_approval_covers_the_hold`.
