---
status: approved
issue: 2545
intent: intent/2026-12-25-2545-delegation-counts-as-hand-over.md
---

# Spec: a delegation counts as a hand-over (#2545)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- `record_hand_over(spec_dir, at)` in `services/copilot_dispatch_service.py`
  writes `copilot_dispatch.dispatched_at` to `task_metadata.json` with the
  existing `_update_task_metadata` merge. It creates the file if absent.
  A `copilot_dispatch` that is not a dict is replaced, so the record is not
  lost.
- `dispatch_task_to_copilot` ("send to Copilot") refuses with `copilot_refusal`
  under its claim. #2533 left it open, and after a delegation it would start a
  second paid session and move the record. It now also refuses a second send
  within 59 minutes of a first one.
- `_post_and_assign` in `services/delegation_runner.py` calls it when
  `assign_to_user` returned.
- `_post_and_assign` skips `assign_to_user` while `copilot_refusal` is set, and
  keeps the first record, so the block is not extended. Plan approval, Auto-Fix
  and the run after a planning Job delegate without going through Start; on
  GitLab each assignment starts a new Duo workflow. The task still reads
  delegated.
- `copilot_refusal` (#2533) already guards Start, Recover with auto-restart and
  both build backends, so approval, Auto-Fix and the queue are covered.
- Recover (`routes/execution.py`) refuses only when it would really restart a
  local build. On an open delegation it never does, so it still resets the card.
  The UI always sends `autoRestart: true`; without this the record would turn
  that reset into a 409.
- The message names Copilot or GitLab Duo.
- Within the 59 minutes, Start on the task answers 409 and does not delegate
  again. So a plan comment that failed to post, with the assignment succeeding,
  is not retried by Start within that time (before, pressing Start retried it;
  plan approval and Auto-Fix still post a missing comment). Recording
  only after a posted comment would reopen the double build.

## Alternatives rejected

- Refuse for 24 hours, lifted by `declined`: the tracker scans only tasks with
  an Auto-Fix queue item, so other tasks would need a second expiry and a
  "take back" control. After 59 minutes the agent is not working.
- Read the queue's `delegatedAt` in the refusal: a task created by hand has no
  queue item.

## Risks

- Apply-correction with confirm starts a QA fixer (a paid agent) and does not
  read the record, so it is not refused after a delegation. #2533 accepted the
  same for "send to Copilot". Unchanged here: O1 covers local builds.
- A provider can ignore an assignment without raising: GitHub when Copilot is
  not enabled or the issue is deleted or not accessible; GitLab Duo with no token, 401/403 or any other error answer. The
  task is then blocked for 59 minutes although nobody works on it, and turning
  delegation off does not free it. No other path retries the assignment in that
  time either. Out of scope here: #2557 covers an ignored assignment
  (`assign_to_user` should report the skip).
- The record is written after `assign_to_user` returns. A local start during
  that call, with delegation turned off meanwhile, is not refused. Recording
  before the call would block on a failed assignment.
- A second delegation of a task whose plan has no subtasks (the planner timed
  out) is refused when the planner is started again: 409 with the reason, not
  "delegated". Nothing is paid twice and it ends with the block.
- A damaged `task_metadata.json` is left as it is and records nothing (logged).
- A hand-over made before this is deployed has no record.
- Duo's session limit is not checked; it gets the same 59 minutes.

## Verification

- O1: `test_no_local_build_right_after_a_delegation`, both cases.
- O2: the delegation test checks that `dispatched_at` is the time of the call;
  #2533's `test_start_goes_on_after_the_session_limit` shows such a record ends.
- No second agent: `test_a_second_delegation_assigns_nobody_again`.
- "Send to Copilot":
  `test_a_delegated_task_is_not_sent_to_copilot_by_hand`.
- Empty block: `test_an_empty_dispatch_block_still_records`.
- O3: `test_a_failed_assignment_blocks_nothing` (raised failures only).
- Flags only in `requirements.json`:
  `test_flags_only_in_requirements_still_record`.
- Recover: `test_recover_on_an_open_delegation_resets_and_builds_nothing` and
  `test_recover_refuses_a_local_restart_after_a_delegation`.
