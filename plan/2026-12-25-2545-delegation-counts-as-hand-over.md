---
status: approved
issue: 2545
spec: spec/2026-12-25-2545-delegation-counts-as-hand-over.md
tiers:
  1: "heavy - decides whether a second, paid worker may start beside a running one"
  2: "light - changelog, guide, docstring and generated OpenAPI"
reviewers:
  - agy  # plan review; where the record is written and how long it holds
  - agy  # diff review; provider other than the implementer
files:
  - plan/2026-12-25-2545-delegation-counts-as-hand-over.md
  - apps/web-server/server/services/copilot_dispatch_service.py
  - apps/web-server/server/services/delegation_runner.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/openapi.yaml
  - tests/test_delegation_records_hand_over_2545.py
  - guides/pr-endgame.md
  - CHANGELOG.md
dependencies: []
---

# Plan: a delegation counts as a hand-over (#2545)

The delegation setting assigns the issue and records nothing that the start
paths read. A local build then starts beside the agent when the queue says
`in_review` or `declined`, or delegation is turned off on the task. The fix
writes the same record as "send to Copilot" (#2533), so `copilot_refusal`
refuses for 59 minutes. Decided by the manager on the owner's pre-approval of
2026-12-23.

#2533 is merged into the base (`copilot_refusal` raises `SpecRoutingError`, a
409). A tried diff of this plan applies to this branch.

Border: an assignment the provider ignores without raising still counts as a
hand-over here. That is #2557, not this plan.

Not covered: apply-correction with confirm still starts a QA fixer (a paid
agent) after a delegation, as after a Copilot send (#2533). O1 covers local
builds.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 no local build while the agent may work, with the reason | test_no_local_build_right_after_a_delegation | pre-merge |
| O1 no second agent is assigned, and the block is not extended | test_a_second_delegation_assigns_nobody_again | pre-merge |
| O1 "send to Copilot" assigns no second agent after a delegation | test_a_delegated_task_is_not_sent_to_copilot_by_hand | pre-merge |
| O1 an empty `copilot_dispatch` block still records | test_an_empty_dispatch_block_still_records | pre-merge |
| O2 the block ends by itself | test_no_local_build_right_after_a_delegation (recorded time is now) and test_start_goes_on_after_the_session_limit | pre-merge |
| O3 a raised assignment failure blocks nothing | test_a_failed_assignment_blocks_nothing | pre-merge |

## Steps

1. Write `tests/test_delegation_records_hand_over_2545.py` first; it uses the
   fixtures of `tests/test_stop_queued_task.py` (and patches `load_projects` in
   `server.routes.execution` and `server.routes.task_service`, which they do
   not) and `_copilot` and `_dispatch` of `tests/test_status_edit_queued.py`.
   Cases: delegate with a fake
   provider, then Start after (a) the queue item is `in_review` and (b)
   `enableDelegation` is turned off: 409 naming GitLab Duo too, nothing spawned,
   the task's own metadata kept, `dispatched_at` the time of the call. Flags only
   in `requirements.json[metadata]` and no `task_metadata.json`: refused. Recover
   with auto-restart: an open delegation resets and spawns nothing; turned off it
   answers 409. Assignment raising `RuntimeError` or `NotImplementedError`:
   `copilot_refusal` is None. A second
   delegation: one assignment in all, the record unchanged. "Send to Copilot"
   after a delegation: 409, nothing handed over, the record unchanged.
   `"copilot_dispatch": null` in the metadata: still recorded. Then:
   - `services/copilot_dispatch_service.py`: add, before `is_dispatch_enabled`,
     `record_hand_over(spec_dir: Path, at: str)`: if `task_metadata.json` is
     absent write `{}`, then `_update_task_metadata(path, {"dispatched_at": at})`.
     In `_update_task_metadata`, replace a `copilot_dispatch` that is not a
     dict with `{}` before the merge (`setdefault` kept a `null` and the record
     was lost). Change the refusal text to "This task was handed to Copilot (or GitLab
     Duo), which may still be working on it; nothing was changed. Try again
     after HH:MM UTC."
   - `services/delegation_runner.py` `_post_and_assign`: after `delegated_at`,
     `if assigned and not handed_over: record_hand_over(spec_dir, delegated_at)`.
     Just before the assignment, `handed_over = copilot_refusal(spec_dir) is not
     None`; when set, skip `assign_to_user` and report it assigned. Import both.
   - `routes/execution.py` `recover_task`: move the `delegation_issue` import and
     the `auto_restart` computation up to the #2533 refusal and refuse only
     `if auto_restart`. Computed once, so the two cannot disagree.
   - `routes/execution.py` `dispatch_task_to_copilot`: first line under
     `hold_worktree`, before `drop_delegation`,
     `refuse_while_copilot_works(spec_dir)`. #2533 does not guard this route.
     → verify by the commands below
   Deps: none
   Traps: record as soon as `assign_to_user` returns. Never write over a
   damaged `task_metadata.json`.
   Skills: none
2. Docs: `CHANGELOG.md` (Unreleased, Fixed, after the #2533 entry);
   `guides/pr-endgame.md` (after the "For 59 minutes after a Copilot hand-over"
   paragraph: delegation counts the same, no second assignment is made within
   that time, and Start does not retry a failed plan comment; Recover on an open
   delegation still resets the card; only a raised assignment failure records
   nothing, a silently ignored one still blocks); `start_task` docstring in
   `routes/execution.py` ("sent or delegated to Copilot (GitLab: Duo)") and the
   `dispatch_task_to_copilot` docstring ("after a hand-over or a delegation,
   this and Start on the task answer 409"). The guide and changelog also say
   "send to Copilot" answers 409, list the issue that is deleted or not
   accessible among the ignored assignments, and name #2557. The guide also says
   apply-correction still starts a QA fixer. Then
   regenerate with
   `APP_DISABLE_AUTH=true python scripts/generate-openapi-spec.py` under a
   temporary HOME → verify by `git diff --stat apps/web-server/openapi.yaml`
   Deps: 1
   Traps: the OpenAPI file is generated, not hand-edited.
   Skills: none

## Tests

With a temporary HOME:

- `pytest tests/test_delegation_records_hand_over_2545.py` → on the code
  without this change 7 fail and 3 pass (the two failed-assignment cases and
  Recover on an open delegation); 10 pass after.
- `pytest tests/test_dispatch_to_copilot_running.py tests/test_status_edit_queued.py tests/test_stop_queued_task.py`
  plus every test file that mentions delegation → all pass.
- `ruff check` and `ruff format --check` on the changed Python files → clean.

## Rollback

Revert the commit. No schema change; a leftover record expires within the hour.

## Evidence

- 1 red: `pytest tests/test_delegation_records_hand_over_2545.py` with the new test on dev's code → 7 failed, 3 passed
- 1: `pytest tests/test_delegation_records_hand_over_2545.py` → 11 passed
- 1: `pytest` on every tests/ file that names delegat, copilot_dispatch or execution → 1459 passed, 26 skipped
- 1: `pytest` on every apps/web-server/tests file that names delegat, copilot or execution → 1312 passed
- 2: CHANGELOG.md
- 2: guides/pr-endgame.md
- O1: `pytest tests/test_delegation_records_hand_over_2545.py` → 11 passed
- O2: `pytest tests/test_delegation_records_hand_over_2545.py` → 11 passed
- O3: `pytest tests/test_delegation_records_hand_over_2545.py` → 11 passed

## Review triage

Three reviews of the draft (design, operations, proof).

- Silently ignored assignment still blocks (GitHub, GitLab Duo): confirmed.
  Text, spec risk and O3 fixed; code kept, the block ends by itself. Follow-up:
  `assign_to_user` should report a skip.
- Recover on an open delegation answered 409: confirmed, fixed in step 1.
- Untested: end of the block, creating `task_metadata.json`, the GitLab Duo
  wording: confirmed, tests added.
- Plan comment not retried for 59 minutes: confirmed, accepted and documented.
- Second check: plan approval, Auto-Fix and the run after a planning Job could
  assign again within the hour: confirmed by test, fixed in step 1. Guide and
  changelog wording on GitLab Duo error answers: fixed. The comment "nothing
  starts in between" overstated: reworded, window listed in the spec risks.

- agy-plan r1: 7 findings
- agy-plan r1 F1 a null or non-dict copilot_dispatch block loses the record => fixed (apps/web-server/server/services/copilot_dispatch_service.py, tests/test_delegation_records_hand_over_2545.py::test_an_empty_dispatch_block_still_records)
- agy-plan r1 F2 auto-fix queue item may be left at 'building' on refusal => rejected: refuse_while_copilot_works raises SpecRoutingError (copilot_dispatch_service.py), an HTTPException 409, and _queued in services/auto_fix_service.py catches SpecRoutingError and restores the queue item
- agy-plan r1 F3 'Send to Copilot' after a delegation assigns a second agent => fixed (apps/web-server/server/routes/execution.py dispatch_task_to_copilot; #2533 did not guard it)
- agy-plan r1 F4 'dependencies: []' although the plan needs #2533 => fixed (plan/2026-12-25-2545-delegation-counts-as-hand-over.md; #2533 is merged, so the text now says so and the field stays empty)
- agy-plan r1 F5 spec risks omit GitHub's silent return for a deleted or inaccessible issue => fixed (spec/2026-12-25-2545-delegation-counts-as-hand-over.md, guides/pr-endgame.md, CHANGELOG.md)
- agy-plan r1 F6 the borrowed fixtures do not patch the routes' load_projects => fixed (plan/2026-12-25-2545-delegation-counts-as-hand-over.md step 1; the test patches server.routes.execution and server.routes.task_service)
- agy-plan r1 F7 a second delegation with no subtasks errors instead of answering 'delegated' => rejected: the 409 with its reason is what O1 asks for, no second planner or agent is paid for, and it ends within 59 minutes; noted as a risk in spec/2026-12-25-2545-delegation-counts-as-hand-over.md
- agy-diff r1: 1 finding
- agy-diff r1 F1 a record that cannot be written skips the steps after the assignment => fixed (apps/web-server/server/services/copilot_dispatch_service.py)
