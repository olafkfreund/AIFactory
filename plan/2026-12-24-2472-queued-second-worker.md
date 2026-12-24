---
status: approved
issue: 2472
spec: spec/2026-12-24-2472-queued-second-worker.md
tiers:
  1: "heavy — concurrency between hand-over paths and the queue drain"
  2: "light — changelog and delegation guide"
reviewers:
  - agy   # plan review: heavy concurrency change
  - agy   # diff review: a provider other than the implementer
files:
  - intent/2026-12-24-2472-queued-second-worker.md
  - spec/2026-12-24-2472-queued-second-worker.md
  - plan/2026-12-24-2472-queued-second-worker.md
  - apps/web-server/server/services/auto_fix_service.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/openapi.yaml
  - tests/test_queued_second_worker.py
  - tests/test_auto_fix_review_gate.py
  - tests/test_backlog_ingestion_e2e.py
  - tests/test_delegation_v1b.py
  - apps/web-server/tests/test_correction_job_backend.py
  - apps/web-server/tests/test_inpod_slice_d.py
  - apps/web-server/tests/test_w2_approved_branch_handoff.py
  - docs/docs/concepts/delegation.md
  - CHANGELOG.md
dependencies: []
---

# Plan: no second worker on a queued task (#2472)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

Confirmed by test on `dev`. On a task in the local build queue, Auto-Fix with
delegation assigns Copilot, and a confirmed apply-correction starts the QA
fixer. The queued build still starts. Auto-Fix without delegation answers 404.

## Proposed outcome

Neither path puts a second worker on a queued task.

## Design

Use `keeps_queued_place(task_id, "in_progress", service)` from
`routes/task_service.py` (#2442). No other mechanism.

- Auto-Fix keeps the place and answers `queued`, as Start does.
- A confirmed apply-correction answers 409 and writes nothing. It does not
  dequeue: that would drop a build. A preview still works.
  Cost: TFactory does not retry a refused hand-back (see the spec Risks).
- A queue that cannot be read gives 503.
- Out of scope: both paths on a running task, and the early `in_progress` live
  event of from-issue and from-plan (see the spec).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Auto-Fix on a queued task keeps its place, one build | test_auto_fix_on_a_queued_task_keeps_its_place | pre-merge |
| O2 Apply-correction on a queued task is refused, nothing changed | test_apply_correction_on_a_queued_task_is_refused | pre-merge |

## Steps

1. Code and tests.
   - `services/auto_fix_service.py`, `start_auto_fix`: after
     `agent_service = get_agent_service()`, before `with _queued(...)`: when
     `not created`, lazy-import `keeps_queued_place` from
     `..routes.task_service`. If it returns True, return `specId`, `taskId` and
     `"status": "queued"`.
   - `routes/execution.py`, `apply_task_correction`: first thing in the second
     `if request.confirm:` block, raise 409 when
     `keeps_queued_place(task_id, "in_progress", get_agent_service())` is True:
     "The task waits in the build queue; nothing was changed. Stop it, or send
     the correction after its build." Add to the docstring: "A confirmed
     correction for a task that waits in the build queue is a 409."
   - `openapi.yaml`: the same sentence in that operation's description.
   - New `tests/test_queued_second_worker.py`.
   - Give the fake agent services in `test_auto_fix_review_gate.py`,
     `test_delegation_v1b.py` and `test_backlog_ingestion_e2e.py` an async
     `is_queued_anywhere` that returns False.
   - In `apps/web-server/tests/` `test_correction_job_backend.py`,
     `test_inpod_slice_d.py` and `test_w2_approved_branch_handoff.py`, stub
     `execution.keeps_queued_place` to return False, so they read no queue
     store when `DATABASE_URL` is set.
   -> verify: `pytest` on those four files and
   `tests/test_status_edit_queued.py`. Then, with `-o asyncio_mode=auto`, the
   three web-server files and `apps/web-server/tests/test_question_guards.py`,
   with and without an unreachable `DATABASE_URL`.
   Deps: none
   Traps: tests use a temporary HOME and no real database; do not run tests/helm.
   Skills: none
2. `CHANGELOG.md` under Unreleased / Fixed, and one paragraph in
   `docs/docs/concepts/delegation.md` after the Auto-Fix status table.
   -> verify: read both.
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

1. File a TFactory follow-up: retry a hand-back that AIFactory refused with 409.
2. Otherwise only the normal release.

## Tests

`pytest tests/test_queued_second_worker.py` fails 7 of 7 before step 1 and
passes after it. With an unreachable `DATABASE_URL`, `test_question_guards.py`
and `test_pause_copilot_guard.py` have 5 failures that `dev` already has.

## Rollback

Revert the commit. No data or schema changes.

## Deviations

- `tests/audit/test_task_action_audit.py` is changed too: it calls apply-correction,
  which now reads the build queue, and CI also runs it with a database address.

## Evidence

- 1 red: `pytest tests/test_queued_second_worker.py` with the code of dev → 7 failed
- 1: 90950341
- 1: `pytest` over the files in tests/ that use Auto-Fix, apply-correction or the hand-back, without and with an unreachable DATABASE_URL → 413 passed both times
- 1: `pytest --asyncio-mode=auto` over the matching files in apps/web-server/tests → 570 passed, 1 skipped
- 2: CHANGELOG.md
- 2: docs/docs/concepts/delegation.md
- O1: `pytest tests/test_queued_second_worker.py` → 7 passed
- O2: `pytest tests/test_queued_second_worker.py` → 7 passed

## Review triage

- agy-plan r1: 1 finding
- agy-plan r1 F1 low [apps/web-server/tests/test_correction_job_backend.py]: `test_route_dispatch_failure_propagates_without_fallback` calls `execution.apply_task_correction(..., confirm= => rejected: the tried change already stubs that call
- agy-diff r1: 2 findings
- agy-diff r1 F1 low [tests/test_queued_second_worker.py]: `test_unreadable_queue_blocks_only_an_existing_task` declares the async `factory` fixture parameter without using it (it passes  => fixed (d57a5e6c)
- agy-diff r1 F2 low [tests/test_queued_second_worker.py]: Only `start_auto_fix` is directly tested for a 503 when the queue store is unreadable; `apply_task_correction` has no dedicated  => fixed (d57a5e6c)
