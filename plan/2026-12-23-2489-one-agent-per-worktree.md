---
status: approved
issue: 2489
spec: spec/2026-12-23-2489-one-agent-per-worktree.md
tiers:
  1: "heavy — concurrency: the claim and build admission across replicas"
  2: "heavy — concurrency: route, fixer lifetime and Start/Recover refusals"
  3: "heavy — concurrency: the watcher's fixer, rebase and push"
  4: "light — changelog, guide and regenerated OpenAPI text"
reviewers:
  - agy   # plan review: heavy concurrency change
  - agy   # diff review: a provider other than the implementer
files:
  - intent/2026-12-23-2489-one-agent-per-worktree.md
  - spec/2026-12-23-2489-one-agent-per-worktree.md
  - plan/2026-12-23-2489-one-agent-per-worktree.md
  - apps/backend/qa/correction.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/routes/plan_approval.py
  - apps/web-server/server/routes/task_service.py
  - apps/web-server/server/services/agent_job_backend.py
  - apps/web-server/server/services/agent_queue.py
  - apps/web-server/server/services/agent_service.py
  - apps/web-server/server/services/completion_orchestration.py
  - apps/web-server/server/services/fixer_claim.py
  - apps/web-server/server/services/job_state_store.py
  - apps/web-server/server/services/pr_endgame.py
  - apps/web-server/openapi.yaml
  - apps/web-server/tests/test_approve_delegated.py
  - apps/web-server/tests/test_correction_job_backend.py
  - apps/web-server/tests/test_delegation_queue.py
  - apps/web-server/tests/test_double_start_2484.py
  - apps/web-server/tests/test_pause_copilot_guard.py
  - apps/web-server/tests/test_plan_approval_resume.py
  - apps/web-server/tests/test_question_guards.py
  - apps/web-server/tests/test_queue_start_status.py
  - apps/web-server/tests/test_scan_hold_board.py
  - apps/web-server/tests/test_start_task_tfactory_route.py
  - apps/web-server/tests/test_unreadable_control.py
  - apps/web-server/tests/test_w2_approved_branch_handoff.py
  - tests/audit/test_task_action_audit.py
  - tests/test_agent_service_kubejob_backend.py
  - tests/test_build_backend_503.py
  - tests/test_one_fixer_per_task.py
  - tests/test_pfactory_routing.py
  - tests/test_recover_refuses_live_build.py
  - tests/test_running_task_correction.py
  - guides/pr-endgame.md
  - CHANGELOG.md
dependencies: []
---

# Plan: one agent per task worktree (#2489)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Decisions

- One fixer claim per task. Build admission and the claim exclude each other.
- Durable store on: a `job_states` row `fixer:<task_id>` with
  `service="aifactory-fixer"`, `kind="fixer"`, `lifecycle_state="running"`,
  `admission={"token", "expires_at"}`. No new table. Under the same advisory
  lock as `admit`. TTL 120 s, renewed every 30 s. Release only with the token.
- Store off: `AgentService._fixers`, a set, under `_admission_lock`.
- No lock file, session lock or reuse of the build row (see the spec).
- Correction refusal: the #2488 409 text, unchanged, because TFactory retries
  "waits in the build queue".
- A fixer task is cancelled after `MAX_FIXER_SECONDS` (7200), a constant.
- Start, Recover (also forced) and plan approval with `auto_restart`: 409 "A fixer is working on this task;
  nothing was changed. Try again after it ends.", before any write. A Start that loses at admission drops "nothing was
  changed".
- A failed store read or claim refuses.
- `is_running_anywhere` does not change.
- Drains do not change: no claim is granted while a build is queued.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 One of two corrections starts a fixer | test_two_corrections_start_one_fixer | pre-merge |
| O2 No build while a fixer works, across replicas | test_no_build_while_a_fixer_works, test_the_claim_holds_on_another_replica, test_no_claim_while_a_build_runs, test_a_failed_store_refuses, test_approve_plan_is_refused_while_a_fixer_works | pre-merge |
| O3 Watcher and correction exclude each other | test_the_watcher_starts_no_fixer_next_to_a_correction, test_a_correction_is_refused_while_the_watcher_fixes, test_the_watcher_does_not_merge_under_a_correction | pre-merge |
| O4 Claim ends with the fixer and expires | test_a_dead_replica_does_not_block_the_task, test_a_live_claim_is_renewed_past_its_ttl, test_a_correction_that_starts_nothing_keeps_no_claim, test_a_hung_fixer_is_cancelled, the hook assertion in test_correction_job_backend.py | pre-merge |
| O5 Next cycle, next build and the watcher's cycles still run | the ends of the O1 and O2 tests, the two fix cycles in the O3 test | pre-merge |

## Steps

The tried change is `aif2489.patch` in the manager's wave4 folder. It applies to
the worktree with `git apply` and holds everything below except `openapi.yaml`.

1. The claim.
   - `services/job_state_store.py`: `_FIXER_SERVICE`, `_fixer_id`,
     `_claim_live`; methods `claim_fixer`, `renew_fixer`, `release_fixer`,
     `fixer_claimed`; `admit` raises `ValueError` on a live claim, after the
     "already active" check.
   - New `services/fixer_claim.py`: `FixerClaim` (heartbeat, `release`,
     `follow(task)`, which also cancels a hung task), `TTL_SECONDS`,
     `MAX_FIXER_SECONDS`.
   - `services/agent_queue.py`: `QueueMixin.claim_fixer` and `fixer_works`.
   - `services/agent_service.py`: `self._fixers`, and the check inside
     `start_task_execution`'s `_admission_lock` block.
   -> verify: the dead-replica and renewal tests.
   Deps: none
   Traps: the refusal says "has a fixer working". It must not contain "already
   running" or "already queued": Auto-Fix and the delegation planner swallow
   those. `follow(task)` releases when the task has ended, never at the cancel.
   `service` is `String(16)`. Every build query filters on `SERVICE`;
   keep the claim out of it.
   Skills: none
2. Fixers and routes.
   - `apps/backend/qa/correction.py`: `on_fixer_task` (ContextVar) and
     `follow_fixer(task)`; `_default_fixer` calls it. Signatures do not change.
   - `services/agent_job_backend.py`, `dispatch_correction_fixer`: call
     `follow_fixer` on the waiter task. `_await_correction` answers a cancel by
     stopping the Job and waiting for it to end, so the claim outlives the Job.
   - `routes/execution.py`: `_correction_busy()` and `_refuse_while_fixing()`.
     `apply_task_correction` claims when `confirm`, after every other refusal
     and directly before the `try`, sets the hook around
     `apply_correction`, and releases in `finally` unless a task followed.
     `routes/task_service.py`: `refuse_while_fixing(task_id,
     service, late=False)`. `start_task` asks it right after the queued check,
     and again with `late=True` in the `ValueError` path; `approve_plan`
     (`routes/plan_approval.py`) asks it in the `auto_restart` block before any
     write; `recover_task` asks after
     `_refuse_recovery_while_running`. Update the route docstring.
   - Stub `fixer_works` / `claim_fixer` in the existing fake services and
     stores (the listed test files).
   -> verify: the O1, O2 and O4 tests.
   Deps: 1
   Traps: the route imports `_default_fixer` by name, but tests fake
   `qa.correction._default_fixer`. Keep passing `fixer=None` for the in-pod
   case, or a test starts a real agent.
   Skills: none
3. The watcher.
   - `services/pr_endgame.py`: `claim` argument on `run_pr_endgame` and
     `watch_and_finish`; claim before `fix_cycles += 1` and before
     `conflict_cycles += 1`, release in `finally` (after the push on the
     conflict path). No claim: `paused = True; continue`.
   - `services/completion_orchestration.py`: `_task_has_build` also asks
     `fixer_works`; new `_claim_fixer`; pass `claim=` next to `busy=`.
   -> verify: the O3 tests.
   Deps: 1
   Traps: `_fix_fn` and `_conflict_fixer` run in a worker thread with their own
   loop; take the claim in the watcher, on the main loop, not in them.
   Skills: none
4. `CHANGELOG.md` (Unreleased / Fixed), one paragraph in `guides/pr-endgame.md`,
   and `APP_DISABLE_AUTH=true <web-server venv>/bin/python scripts/generate-openapi-spec.py`.
   -> verify: only the apply-correction description changes in `openapi.yaml`.
   Deps: 2
   Traps: do not edit `openapi.yaml` by hand.
   Skills: none

## Tests

- `pytest tests/test_one_fixer_per_task.py`: 18 fail with the code of `dev`, 18
  pass with the change. The plan-approval test also fails on `dev`.
- `pytest tests -o asyncio_mode=auto` in `apps/web-server`: 2854 passed, 1
  skipped. Without the option pytest does not find `tests/pytest.ini` there and
  205 tests fail and 74 error on `dev` too.
- The related root files (every `tests/` file that names a changed module, 109)
  with `DATABASE_URL=postgresql+asyncpg://nobody@127.0.0.1:1/none`, no `-n`
  (collection differs between workers): only the 6 `tests/rmux/` tests fail
  after the stub in `test_pfactory_routing.py`. `tests/rmux` alone on `dev`
  also fails 6.
- `ruff check` and `ruff format --check` on the changed Python files: clean.
  `mypy` in `apps/web-server` on the changed sources: same 252 errors as `dev`.
- The CI ratchets run in CI only; they were not run here.

## Rollback

Revert the commit. No schema change. Leftover claim rows are ignored by the old
code.

## Post-merge

1. File a follow-up: worktree merge and discard, task delete and archive, and
   Copilot dispatch do not ask for the claim.
2. Otherwise only the normal release.

## Deviations

- `docs/docs/compliance/autonomy-matrix.md` and
  `docs/static/compliance/autonomy-matrix.json` also change: they are generated
  from the code, and the change moves what `pr_endgame.py` imports.
- `apps/web-server/tests/test_correction_job_backend.py` also gets
  `test_a_cancelled_waiter_ends_after_its_job`, for the answer to agy-plan r1 F2.
- One `refuse_while_fixing` in `routes/task_service.py` serves all routes; there
  is no second helper in `routes/execution.py`.
- `release` is protected against a cancelled request, with one more test: the
  new file has 19 tests.

## Evidence

- 1 red: `pytest tests/test_one_fixer_per_task.py` with the code of dev → 19 failed
- 1: 0e6ac445
- 1: `pytest tests/test_one_fixer_per_task.py` → 19 passed
- 2 red: `pytest tests/test_one_fixer_per_task.py` with the code of dev → 19 failed
- 2: 0e6ac445
- 2: `pytest tests` in apps/web-server → 2855 passed, 1 skipped
- 2: `pytest` on 101 related root test files with an unreachable database → 1603 passed
- 3 red: `pytest tests/test_one_fixer_per_task.py` with the code of dev → 19 failed
- 3: 0e6ac445
- 4: CHANGELOG.md
- 4: guides/pr-endgame.md
- 4: apps/web-server/openapi.yaml
- O1: `pytest tests/test_one_fixer_per_task.py` → 19 passed
- O2: `pytest tests/test_one_fixer_per_task.py` → 19 passed
- O3: `pytest tests/test_one_fixer_per_task.py` → 19 passed
- O4: `pytest tests/test_one_fixer_per_task.py` → 19 passed
- O5: `pytest tests/test_one_fixer_per_task.py` → 19 passed

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 the wording of the refusal must not match what callers swallow => fixed (a3ed22ba)
- agy-plan r1 F2 the two hour cap leaves a Job runner working after the claim ends => fixed (a3ed22ba)
- agy-plan r1 F3 where the claim is taken is not exact => fixed (a3ed22ba)
- agy-diff r1: 4 findings
- agy-diff r1 F1 a client that disconnects can leave the claim for two minutes => fixed (apps/web-server/server/services/fixer_claim.py)
- agy-diff r1 F2 a cancelled watcher releases the claim while its thread still works => rejected: watchers are only cancelled when the server stops, and the thread ends with it
- agy-diff r1 F3 the push after a rebase is not tested under the claim => rejected: it is inside the same try block as the rebase, which is tested
- agy-diff r1 F4 the plan names a helper that does not exist => fixed (plan/2026-12-23-2489-one-agent-per-worktree.md)
