---
status: approved
issue: 2533
intent: intent/2026-12-25-2533-copilot-running-build.md
---

# Spec: a task is not worked on by a local build and by Copilot at once (#2533)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

- Dispatch takes the existing worktree claim (`hold_worktree`, #2489/#2491) in
  `routes/execution.py`, around the GitHub call and the metadata write. The
  claim is refused while a build is queued or running here or in the store
  (Kubernetes jobs and other replicas), while a fixer works, and when the store
  fails. While it is held, admission starts no build of the task.
- It replaces `refuse_while_fixing` and `keeps_queued_place` in that route. A
  queued task now keeps its place and gets 409. Stop it first.
- `copilot_refusal(spec_dir)` in `services/copilot_dispatch_service.py` reads
  `task_metadata.json` `copilot_dispatch.dispatched_at`. It refuses while that
  is less than `_MAX_POLL_MINUTES` (59, GitHub's session limit) old, and names
  the end time (UTC).
- `refuse_while_copilot_works` raises it as `SpecRoutingError` ("the coder is
  refused for this spec", 409). Routes already pass that on, auto-fix takes its
  queue item back, plan approval and Recover report the reason, and the
  automatic start after spec creation leaves the card in Backlog.
- `start_task_execution` calls it beside the approval check. Every coder start
  passes there: Start, Recover, plan approval, auto-fix, from-issue, trusted
  plan, delegation and the automatic start after spec creation.
- `_start_build_unit` calls it again after admission, beside the TFactory check,
  so a hand-over that began and ended during admission is still seen. The queue
  drains pass there too.
- Start also answers 409 before any write, again before the simple-task fast
  path writes its spec and plan, and again under the spec-creation claim,
  because spec creation can run the build itself.
- Recover with `autoRestart` answers 409 before any write. Without it, Recover
  works as before.
- `guides/pr-endgame.md` describes the new refusals.

## Alternatives rejected

- `is_running_anywhere` plus `keeps_queued_place`: a check without a claim, so a
  build can start during the GitHub call.
- Stop the local build on dispatch: the issue asks for a refusal.
- Release Start when the watcher finds a pull request: Copilot opens its pull
  request while it still works.
- Guard the Start route only: Recover, plan approval, auto-fix and the other
  callers would still start a second worker.
- Block Start until a session-end signal: there is none, so a task would be
  locked for good.

## Risks

- A spec-creation run on another replica writes no store row, so a dispatch
  handled elsewhere is not refused. On kubejob the build that follows is then
  refused; a subprocess spec run goes on to build. No new tracking is added.
- A queued task could be handed over before this change. It now needs Stop first.
- After a hand-over, no build starts for 59 minutes even if Copilot ended early.
  There is no override.
- A second dispatch of the same task is not refused.
- A hand-over by delegation (#2422) is not covered. It assigns Copilot without
  taking the claim or recording `dispatched_at`, so this change refuses neither
  it nor a local build after it. The issue names only the dispatch route; a
  follow-up can cover delegation.
- If the server restarts, or the `gh` call times out, after GitHub accepted the
  assignment, nothing is recorded and a local build is not refused.
- Apply-correction starts a QA fixer, not a coder build. It is refused while a
  dispatch holds the claim, but not afterwards.
- The portal writes `in_progress` before it calls Start, so a refused Start can
  still have changed the card (read from code, not run).
- A task sent while a Start request is already running is refused, but what
  that request wrote before the refusal stays.

## Verification

- O1: `tests/test_dispatch_to_copilot_running.py`,
  `tests/test_status_edit_queued.py`
- O2: `test_a_finished_build_is_sent_and_the_claim_freed`
- O3: `test_start_is_refused_while_copilot_may_work`,
  `test_start_goes_on_after_the_session_limit`,
  `test_no_other_path_starts_a_build_of_a_sent_task`,
  `test_start_does_not_create_a_spec_after_a_late_hand_over`,
  `test_recover_with_restart_is_refused_before_any_write`,
  `test_a_late_hand_over_is_a_409_not_a_500`,
  `test_a_build_past_the_first_check_is_refused_once_admitted`
- An unreadable or zone-less record refuses nothing:
  `test_an_unreadable_record_refuses_nothing`
- The claim is held across the GitHub call and the metadata write:
  `test_the_claim_is_held_until_the_dispatch_is_recorded`
