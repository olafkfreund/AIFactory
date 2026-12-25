---
status: draft
issue: 2533
spec: spec/2026-12-25-2533-copilot-running-build.md
tiers:
  1: "heavy — concurrency: the worktree claim around dispatch and the Start refusal, with regression tests"
  2: "light — changelog line and regenerated OpenAPI"
reviewers:
  - agy (plan)   # heavy concurrency change
  - agy (diff)   # a provider other than the implementer
files:
  - intent/2026-12-25-2533-copilot-running-build.md
  - spec/2026-12-25-2533-copilot-running-build.md
  - plan/2026-12-25-2533-copilot-running-build.md
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/services/copilot_dispatch_service.py
  - apps/web-server/server/services/agent_service.py
  - guides/pr-endgame.md
  - apps/web-server/openapi.yaml
  - CHANGELOG.md
  - tests/test_dispatch_to_copilot_running.py
  - tests/test_status_edit_queued.py
  - tests/test_kubejob_delegation.py
dependencies: []
---

# Plan: a task is not worked on by a local build and by Copilot at once (#2533)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Decisions

- Dispatch holds `hold_worktree(task_id, get_agent_service())` from before
  `drop_delegation` until `copilot_dispatch` is written to `task_metadata.json`.
  This covers queued, starting and running builds, Kubernetes jobs and other
  replicas (store rows), and fixers. A store failure answers 409.
- It runs after the enabled, approval, pause and repository checks, so their
  answers do not change.
- `refuse_while_fixing` and `keeps_queued_place` leave that route. A queued task
  is refused, not dequeued (changes #2442 for this route only).
- No local build starts for `_MAX_POLL_MINUTES` after
  `copilot_dispatch.dispatched_at`, with or without a pull request. Missing or
  unreadable values do not refuse.
- The refusal lives in `start_task_execution`, beside the approval check, as
  `GatedTaskRefusedError`. Recover, plan approval, auto-fix and the other callers
  get it there. Start also checks before any write and again under the
  spec-creation claim.
- Recover with `autoRestart` calls `refuse_while_copilot_works` before any
  write. Without it, Recover works as before.
- Known limits (see the spec risks): a spec-creation run on another replica
  writes no store row and is not refused; a `gh` timeout after GitHub accepted
  the assignment records nothing, so Start is not refused. Neither is fixed here.
- No new setting.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 no hand-over beside a queued, starting or running build | tests/test_dispatch_to_copilot_running.py, test_dispatch_to_copilot_refuses_a_queued_task | pre-merge |
| O2 a finished or stopped task can be sent | test_a_finished_build_is_sent_and_the_claim_freed | pre-merge |
| O3 Start refused while Copilot may work | test_start_is_refused_while_copilot_may_work, test_start_goes_on_after_the_session_limit, test_no_other_path_starts_a_build_of_a_sent_task, test_start_does_not_create_a_spec_after_a_late_hand_over, test_recover_with_restart_is_refused_before_any_write | pre-merge |
| The claim covers the GitHub call and the metadata write | test_the_claim_is_held_until_the_dispatch_is_recorded | pre-merge |

## Steps

1. Guard both directions, tests first.
   - `services/copilot_dispatch_service.py`: add
     `copilot_refusal(spec_dir: Path) -> str | None` ("This task was sent to
     Copilot, which may still be working on it; nothing was changed. Try again
     after HH:MM UTC.") and `refuse_while_copilot_works`, its 409 form.
   - `services/agent_service.py` `start_task_execution`: after the approval
     check, raise `GatedTaskRefusedError(copilot_refusal(spec_dir))` when set.
   - `routes/execution.py` `start_task`: call `refuse_while_copilot_works` after
     `require_approval_clear`, and again inside the `hold_worktree` around
     `start_spec_creation`; add one docstring sentence.
   - `routes/execution.py` `recover_task`: after `require_recover_clear`, call
     `refuse_while_copilot_works` when `request.autoRestart`.
   - `routes/execution.py` `dispatch_task_to_copilot`: wrap dispatch and
     `_patch_task_metadata` in `hold_worktree`; remove `refuse_while_fixing` and
     `keeps_queued_place`; describe the 409s in the docstring. The status emit,
     watcher and audit stay after the claim.
   - New `tests/test_dispatch_to_copilot_running.py` (GitHub and Copilot are
     stand-ins).
   - `tests/test_status_edit_queued.py`: `test_dispatch_to_copilot_dequeues`
     becomes `..._refuses_a_queued_task`; drop `dispatch` from
     `test_unreadable_queue_refuses_the_edit` (the route no longer removes from
     the queue).
   - `tests/test_kubejob_delegation.py`: the `copilot` case stubs `claim_fixer`,
     which its fake store lacks.
   → verify by the commands under Tests
   Deps: none
   Traps: run tests with a temporary HOME
   Skills: none
2. `CHANGELOG.md` `[Unreleased]` `### Fixed`; `guides/pr-endgame.md`; regenerate
   `apps/web-server/openapi.yaml` with
   `APP_DISABLE_AUTH=true python scripts/generate-openapi-spec.py` → verify by
   `git diff apps/web-server/openapi.yaml` showing only the two descriptions.
   Deps: 1
   Traps: none
   Skills: none

## Tests

- `pytest tests/test_dispatch_to_copilot_running.py tests/test_status_edit_queued.py tests/test_stop_queued_task.py tests/test_worktree_actions_ask_fixer.py tests/test_one_fixer_per_task.py tests/test_mcp_task_control.py tests/test_kubejob_delegation.py tests/test_build_backend_503.py tests/audit/test_task_action_audit.py`
  → all pass.
- In `apps/web-server`: `pytest $(grep -lE 'start_task|dispatch|recover' tests/test_*.py) --asyncio-mode=auto`
  → all pass.
- `ruff check` and `ruff format --check` on the changed Python files.

## Rollback

Revert the commit. No data or schema change.

## Deviations

None yet.

## Evidence

## Review triage
