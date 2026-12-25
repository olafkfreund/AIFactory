---
status: draft
issue: 2495
spec: spec/2026-12-25-2495-spec-creation-claim.md
tiers:
  1: "heavy — concurrency: claim taken, handed over and released around spec creation"
  2: "heavy — concurrency: watchdog skips a task another replica holds"
  3: "light — 409 texts, changelog and guide"
reviewers:
  - agy (plan)   # heavy concurrency change
  - agy (diff)   # a provider other than the implementer
files:
  - intent/2026-12-25-2495-spec-creation-claim.md
  - spec/2026-12-25-2495-spec-creation-claim.md
  - plan/2026-12-25-2495-spec-creation-claim.md
  - apps/web-server/server/services/agent_spec_creation.py
  - apps/web-server/server/services/agent_service.py
  - apps/web-server/server/services/agent_queue.py
  - apps/web-server/server/services/process_monitor.py
  - apps/web-server/server/services/agent_kubejob.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/routes/task_service.py
  - apps/web-server/server/routes/projects.py
  - tests/test_spec_creation_claim.py
  - tests/test_reap_abandoned_tasks.py
  - tests/test_spec_job_backend.py
  - tests/test_agent_service_kubejob_backend.py
  - tests/test_build_backend_503.py
  - tests/audit/test_task_action_audit.py
  - CHANGELOG.md
  - guides/pr-endgame.md
---

# Plan: spec creation holds the task's claim (#2495)

## Decisions

Decided by the manager on the owner's pre-approval of 2026-12-23:

- Reuse the fixer claim (`claim_fixer`). No new table, setting or claim kind.
- `start_spec_creation` takes it; Start hands its own over with `claim=`; the
  old body is renamed `_spawn_spec_creation`.
- Release with `end_spec_claim`: in `_monitor_process` (only when
  `task_id not in running_tasks` and the claim is the one seen at monitor
  start), before the build start in `monitor_process`, in `stop_task` and in
  Recover.
- No two-hour limit on this claim: the process may chain into the build.
- `fixer_works` is False for a spec this server writes once its process is in
  `running_tasks`, so one replica behaves as today. During the spawn it is True.
- After a restart the task stays busy for up to two minutes, also with one
  replica. Accepted and written in the CHANGELOG; so is the unprotected kubejob
  spec Job after those two minutes.
- The watchdog skips a claimed task only when the durable store is on.
- Stop from another replica is out of scope. #2494 is not touched;
  `agent_service.py` stays a small change.
- The correction 409 keeps "waits in the build queue" (TFactory retries on it).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 other replica refuses spec, fixer, build, delete | tests/test_spec_creation_claim.py | pre-merge |
| O2 released at process end or failed start, kept across a retry | tests/test_spec_creation_claim.py | pre-merge |
| O3 writing replica unchanged | tests/test_spec_creation_claim.py and the root suite | pre-merge |
| The build after the spec is not refused | `test_the_build_after_the_spec_is_not_refused` | pre-merge |
| Start hands its claim over and it stays after the route returns | `test_the_start_route_hands_its_claim_over` | pre-merge |
| O4 watchdog leaves the task alone | tests/test_reap_abandoned_tasks.py | pre-merge |

## Steps

Base: origin/dev at 5a9b9226.

1. Add `tests/test_spec_creation_claim.py` (cases under Tests) and see it fail.
   - `agent_spec_creation.py`: rename the body to `_spawn_spec_creation`. The new
     `start_spec_creation(..., claim=None)` takes `claim or claim_fixer(task_id)`
     (None raises `ValueError` "is busy"), stores it in `_spec_claims` before the
     spawn, and on an exception with the task not in `running_tasks` drops it
     (releasing only a claim it took itself). On success set
     `claim.followed = True`. Add `end_spec_claim(task_id)`: pop and release.
   - `agent_service.py`: `_spec_claims` in `__init__`; `_monitor_process` reads
     the claim first and releases it in a `finally` around `monitor_process` when
     `task_id not in running_tasks` and the claim is still that one; `stop_task`
     calls `end_spec_claim` after popping `running_tasks`.
   - `process_monitor.py`: `end_spec_claim` just before the build start.
   - `agent_queue.py`: `fixer_works` returns False when the task is in both
     `_spec_claims` and `running_tasks`.
   - `task_service.py`: `hold_worktree` yields the claim and does not release a
     followed one. `execution.py`: Start passes `claim=`; Recover calls
     `end_spec_claim` after it removes the stale process.
   Test fakes: `followed=False` on fake claims (`test_build_backend_503.py`,
   `audit/test_task_action_audit.py`), `_spec_claims` on the `__new__` service
   in `test_agent_service_kubejob_backend.py`, a fake `claim_fixer` in the
   store-less fixture of `test_spec_job_backend.py`. Deps: none.
2. In `reap_abandoned_tasks`, skip a task for which `fixer_works` is True, with
   its test in `tests/test_reap_abandoned_tasks.py`. Deps: 1.
3. 409 texts (`task_service.py`, `projects.py`, `execution.py`), CHANGELOG
   Unreleased Fixed, and the paragraph in `guides/pr-endgame.md`. Deps: 1.

## Tests

- `tests/test_spec_creation_claim.py`, two services on one SQLite store, fake
  process (`terminate` too) and fake monitor: another replica is refused and
  freed when the process ends; the writing replica, with and without a store,
  hands over Start's claim, still holds it in the store afterwards, stops and
  builds; a retry keeps the claim; a failed spawn releases it; `fixer_works` is
  True while the spawn is blocked; a monitor that raises releases; with the real
  `monitor_process` and a spec on disk the build is spawned; the real
  `execution.start_task` succeeds and another replica is refused; a forced
  `recover_task` releases.
- `pytest tests/test_spec_creation_claim.py tests/test_reap_abandoned_tasks.py`
  On the old code seven fail and twelve pass; the new ones that pass there guard
  behaviour that must not change.
- The same files with
  `DATABASE_URL=postgresql+asyncpg://nobody@127.0.0.1:1/none`.
- The root suite; `ruff check`, `ruff format --check`,
  `python scripts/gen_autonomy_matrix.py --check`.

## Rollback

Revert the PR. A leftover claim row expires after two minutes.

## Deviations

## Evidence

## Review triage
