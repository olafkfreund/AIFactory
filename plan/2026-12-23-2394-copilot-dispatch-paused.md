---
status: approved
issue: 2394
spec: spec/2026-12-23-2394-copilot-dispatch-paused.md
tiers:         # every implementation step
  1: "heavy - concurrency and security: a pause can land while the planner or the comment runs, and the guard decides whether unapproved work goes to an outside agent"
  2: "heavy - concurrency: it changes when a plan approval clears the pause that the guards read"
  3: "standard - new tests with a clear check"
reviewers:
  - agy (plan)   # an independent check of the guard placement
  - agy (diff)   # the implementer's blind spots
files:
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/routes/plan_approval.py
  - apps/web-server/server/services/delegation_runner.py
  - apps/web-server/server/services/auto_fix_service.py
  - apps/web-server/server/services/question_answers.py
  - apps/web-server/tests/test_pause_copilot_guard.py     # new
  - intent/2026-12-23-2394-copilot-dispatch-paused.md
  - spec/2026-12-23-2394-copilot-dispatch-paused.md
  - plan/2026-12-23-2394-copilot-dispatch-paused.md
dependencies: []
---

# Plan: a paused task is not handed to GitHub Copilot

A paused task is one whose control state has `reviewReason` `needs_input`,
`plan_review` or `approval_rejected`, or cannot be read.
`services/question_guards.require_unpaused(spec_dir)` answers 409 for it. Use it.
No new state, setting or lock.

Approved decisions:

- The dispatch route calls it after `require_approval_clear`.
- The delegation runner checks three times: at entry, after the planner wait,
  and before the assignment. It also refuses on a question the agent wrote that
  the monitor has not recorded yet (`question_pause.local_pause_claimed` and
  `confirm_local`).
- Approve-plan clears the reason with or without a plan file. `/start` writes
  `plan_review` before any planner runs, so without this the new guard would
  strand an approved delegated task that has no plan file. Decided by the manager under the owner's
  delegation of 2026-12-23: the fix must not strand such a task.
- Answer delivery restarts a task while it is still `needs_input`. The runner
  lets that one reason pass while `question_answers.answers_resuming(spec_dir)`
  is true, at all three checks. Delivery counts `delegated` as started.
- No changelog entry: task PRs here do not add one.

Accepted limits: a pause written after GitHub has the request is not stopped.
When delegation does not wait for its planner (kubejob backend, queued build),
a later question is not seen. Not changed: the coder's `stop_after_planning`,
auto-restart after approval, Auto-Fix skipping review-before-coding.

A trial of this design is in the planner's scratch folder
(`wave3/aif2394.patch`, `wave3/aif2394-tests/`). The steps below are complete
without it.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Dispatching a paused task answers 409 and sends nothing | `test_route_refuses_a_paused_task` | pre-merge |
| O2 Delegation starts no planner and Auto-Fix records nothing for a paused task | `test_delegation_does_not_plan_a_paused_task`, `test_auto_fix_records_no_admission_for_a_paused_spec` | pre-merge |
| O3 No comment and no Copilot after the planner asked a person | `test_delegation_stops_when_the_planner_pauses`, `test_delegation_stops_on_a_question_the_monitor_has_not_recorded`, `test_delegation_stops_when_paused_during_the_comment` | pre-merge |
| O4 An approved plan leaves no pause and can be delegated | `test_an_approved_task_is_delegated` | pre-merge |
| O6 An answered question resumes a delegated task; a new one stops it, and its answer resumes it again | `test_an_answer_resumes_a_delegated_task`, `test_an_unreadable_question_keeps_the_pause` | pre-merge |
| O5 Unpaused tasks behave as today | `test_route_dispatches_an_unpaused_task`, `test_delegation_ignores_a_stale_claim`, existing delegation tests | pre-merge |

## Steps

1. Add the guards.
   - `apps/web-server/server/routes/execution.py`: add `require_unpaused` to the
     `question_guards` import (line 48, after `require_recover_clear`, or ruff
     fails with I001), and call `require_unpaused(spec_dir)`
     right after `require_approval_clear(spec_dir)` in
     `dispatch_task_to_copilot` (line 2020).
   - `apps/web-server/server/services/question_answers.py`: add above
     `_finish_delivery`:

     ```python
     class PausedAfterPlanningError(HTTPException):
         """A delegated run paused again after its planner ran with the answers."""


     def answers_resuming(spec_dir: Path) -> bool:
         """True while a claimed delivery restarts the task and no question blocks."""
         try:
             records = list(list_records(spec_dir, strict=True))
         except (HTTPException, OSError, ValueError, RecursionError):
             return False
         return not any(map(_blocks_launch, records)) and any(
             "_launch_claimed_at" in record and record.get("delivery") == "inboxed"
             for record in records
         )
     ```

     In `_admit_delivery`, change `result.get("status") == "queued"` to
     `result.get("status") in ("queued", "delegated")`. Before its
     `except Exception`, add `except PausedAfterPlanningError:` that sets
     `result = {"success": True, "status": "delegated"}`: the planner used the
     answers, and answers left claimed would block the answer to its next
     question.
   - `apps/web-server/server/services/delegation_runner.py`: import
     `HTTPException`, `question_answers`, `question_pause` and `paused_reason`;
     keep `task_control`. Add below `PLANNER_TIMEOUT_SECONDS` (line 48):

     ```python
     def _require_not_paused(
         spec_dir: Path, error: type[HTTPException] = HTTPException
     ) -> None:
         """Refuse with 409 while the task waits for a person (#2394)."""
         reason = paused_reason(task_control.read_control(spec_dir))
         # An answer restarts the task before it clears needs_input.
         if reason and not (
             reason == "needs_input" and question_answers.answers_resuming(spec_dir)
         ):
             raise error(409, f"task is paused: {reason}")
         # The planner writes its question before it exits; the monitor records
         # the pause later, so the control state alone is too early here.
         if question_pause.local_pause_claimed(spec_dir) and (
             question_pause.confirm_local(spec_dir) is not None
         ):
             raise error(409, "task is paused: needs_input")
     ```

     Call it in place of `task_control.read_control(spec_dir)` (line 76), before
     `posted = False` (line 122), and after `assigned = False` (line 148). The two later
     calls pass `question_answers.PausedAfterPlanningError`. Keep
     both later calls outside the `try` blocks: the comment block catches every
     `Exception`.
   - `apps/web-server/server/services/auto_fix_service.py:541`: replace
     `task_control.read_control(spec_dir)` with
     `require_unpaused(spec_dir)` when `delegate`, else the old call. Import it
     from `server.services.question_guards`.
   - Verify: `ruff check apps/web-server/server`.

   Deps: none.
   Traps: do not reorder the two checks in the route; the existing approval
   message must stay. Never add `local_pause_claimed` without `confirm_local`:
   a stale plan file would block for ever.
   Skills: none.
2. `apps/web-server/server/routes/plan_approval.py:146-182`: move the
   `task_control.write_control(status="in_progress", clear_review_reason=True,
   updated_by="web_user")` call (with its comment) out of the
   `if plan_file.exists():` / `try` block, to just before
   `# Emit status change via WebSocket` (line 183) → verify by
   `test_an_approved_task_is_delegated`.
   Deps: none.
   Traps: `record_plan_approval` (line 142) stays where it is.
   Skills: none.
3. Add `apps/web-server/tests/test_pause_copilot_guard.py` with the tests named
   in "Done when". Reuse `_client`, `_delegated`, `_quiet`, `_spec` from
   `test_unreadable_control`, and the `app` fixture of `test_questions_api`. Fake `agent_service.get_agent_service`, the
   provider and `CopilotDispatchService.dispatch`. → verify by the Tests
   commands.
   Deps: 1, 2.
   Traps: pytest needs `--asyncio-mode=auto`. Run with a temporary HOME.
   `write_control` without `clear_review_reason` copies a legacy
   `reviewReason` out of the plan file.
   Skills: none.

## Tests

In `apps/web-server`, with `HOME=$(mktemp -d)`:

- `pytest --asyncio-mode=auto tests/test_pause_copilot_guard.py` → 18 passed.
  On the old code 14 fail and 4 pass. Without the `delegated` change, or
  without the resume allowance, `test_an_answer_resumes_a_delegated_task[False]`
  fails.
- `pytest --asyncio-mode=auto tests/test_pause_copilot_guard.py tests/test_unreadable_control.py tests/test_question_guards.py tests/test_questions_api.py ../../tests/test_delegation_v1_gaps.py ../../tests/test_delegation_v1b.py`
  → all pass (227 in the trial).
- `pytest --asyncio-mode=auto tests/test_plan_approval_resume.py tests/test_org_installation_wiring.py tests/test_path_containment.py ../../tests/test_auto_fix_pull_on_poll.py ../../tests/test_auto_fix_review_gate.py ../../tests/test_copilot_mcp_authz.py ../../tests/test_kubejob_build_ownership.py ../../tests/audit/test_task_action_audit.py ../../tests/test_backlog_ingestion_e2e.py`
  → all pass.
- `pytest --asyncio-mode=auto tests/test_question_checker.py tests/test_question_notice_wiring.py tests/test_questions_mcp.py ../../tests/test_question_resume.py ../../tests/test_questions_store.py ../../tests/test_question_checkpoint_git.py`
  → all pass (82 in the trial).
- `ruff check` and `ruff format --check` on the changed files → clean.

## Rollback

Revert the commit. No data changes.

## Deviations

- Tests: the guard file has 19 tests (15 fail on the old code), not 18 and 14. The
  test for an unreadable question was added after the plan review.

## Evidence

- 1 red: `pytest apps/web-server/tests/test_pause_copilot_guard.py` on the old server code → 15 failed, 4 passed
- 1: `pytest apps/web-server/tests/test_pause_copilot_guard.py apps/web-server/tests/test_unreadable_control.py` → 140 passed
- 2: `pytest -k test_an_approved_task_is_delegated` → passed
- 3: `pytest` over the question, delegation, plan approval, Auto-Fix and Copilot test files → 177 passed
- O1: `pytest apps/web-server/tests/test_pause_copilot_guard.py -k test_route_refuses_a_paused_task` → passed
- O2: `pytest apps/web-server/tests/test_pause_copilot_guard.py -k "does_not_plan_a_paused_task or records_no_admission"` → passed
- O3: `pytest apps/web-server/tests/test_pause_copilot_guard.py -k test_delegation_stops` → passed
- O4: `pytest apps/web-server/tests/test_pause_copilot_guard.py -k test_an_approved_task_is_delegated` → passed
- O5: `pytest apps/web-server/tests/test_pause_copilot_guard.py -k "unpaused_task or stale_claim"` → passed
- O6: `pytest apps/web-server/tests/test_pause_copilot_guard.py -k "answer_resumes or unreadable_question"` → passed

## Review triage

- agy-plan r1: 2 findings
- agy-plan r1 F1 [blocker] a second question on a resumed task strands it => fixed (7e186ba6)
- agy-plan r1 F2 an unreadable question file answers 404 instead of keeping the pause => fixed (7e186ba6)
- agy-diff r1: 1 finding
- agy-diff r1 F1 the plan's test counts are one short => fixed (plan/2026-12-23-2394-copilot-dispatch-paused.md)
