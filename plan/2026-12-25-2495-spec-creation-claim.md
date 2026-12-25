---
status: approved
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
- Release with `end_spec_claim`: in `_monitor_process`, in `monitor_process`
  as soon as the spec process's tracking is cleared (before the delegation or
  the build), in `stop_task` and in Recover.
- `_monitor_process` releases in a `finally` unless a retry put another process
  in `running_tasks`, and only the claim seen at monitor start. It waits for the
  process to end first: `monitor_process` catches its own errors (#1771) and can
  return, or raise, while the process runs.
- A cancelled monitor (server shutdown) does not release: a spec Job may
  outlive the server, so the claim expires by itself. `monitor_process`
  swallows the cancel, so the check is `current_task().cancelling()`.
- The exit monitor is spawned in the same step that fills `running_tasks`, with
  no await between. From then on the monitor releases, also when the start
  fails or is cancelled. Before that, the failed start releases.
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
| O1 other replica refuses spec, fixer, build, delete, discard, correction, and the 409 says why | `test_another_replica_is_refused_while_a_spec_is_written`; merge takes the same `hold_worktree`, covered by tests/test_worktree_actions_ask_fixer.py | pre-merge |
| O2 released at process end or failed start, kept across a retry | tests/test_spec_creation_claim.py | pre-merge |
| O2 expires by itself when its server dies (same claim as #2489) | `test_a_dead_replica_does_not_block_the_task` and `test_a_live_claim_is_renewed_past_its_ttl` in tests/test_one_fixer_per_task.py | pre-merge |
| O3 writing replica unchanged | tests/test_spec_creation_claim.py and the root suite | pre-merge |
| The build after the spec is not refused | `test_the_build_after_the_spec_is_not_refused` | pre-merge |
| The delegation after the spec is not refused | `test_the_delegation_after_the_spec_is_not_refused` | pre-merge |
| The stale spec restart still works | `test_a_stale_spec_restart_is_not_refused` | pre-merge |
| Start hands its claim over and it stays after the route returns | `test_the_start_route_hands_its_claim_over` | pre-merge |
| O4 watchdog leaves the task alone | tests/test_reap_abandoned_tasks.py | pre-merge |

## Steps

Base: origin/dev at 5a9b9226.

1. Add `tests/test_spec_creation_claim.py` (cases under Tests) and see it fail.
   - `agent_spec_creation.py`: rename the body to `_spawn_spec_creation` and
     move its first `_emit_progress` below the three `spawn` calls. The new
     `start_spec_creation(..., claim=None)` takes `claim or claim_fixer(task_id)`
     (None raises `ValueError` "is busy") and stores it in `_spec_claims` before
     the spawn. In a `finally`: task in `running_tasks` sets
     `claim.followed = True`; else drop it from `_spec_claims` and release a
     claim it took itself. Add `end_spec_claim(task_id)`: pop and release.
   - `agent_service.py`: `_spec_claims` in `__init__`; `_monitor_process` reads
     the claim first. `finally`: with a claim, the task not cancelled and
     `running_tasks.get(task_id, proc) is proc`, `await proc.wait()`, then
     `end_spec_claim` if the claim is still that one. `stop_task` calls
     `end_spec_claim` after popping `running_tasks`.
   - `process_monitor.py`: `end_spec_claim` right after the spec process's
     tracking is cleared, before the delegation check.
   - `agent_queue.py`: `fixer_works` returns False when the task is in both
     `_spec_claims` and `running_tasks`.
   - Type-only declarations for the CI ratchet: `claim_fixer` in
     `SpecCreationMixin`, a `fixer_works` method stub in `KubejobMixin`;
     `FixerClaim` imported under `TYPE_CHECKING` in `task_service.py`.
   - `task_service.py`: `hold_worktree` yields the claim and does not release a
     followed one. `execution.py`: Start passes `claim=`; Recover calls
     `end_spec_claim` after it removes the stale process.
   Test fakes: `followed=False` on fake claims (`test_build_backend_503.py`,
   `audit/test_task_action_audit.py`), `_spec_claims` on the `__new__` service
   in `test_agent_service_kubejob_backend.py`, a fake `claim_fixer` in the
   store-less fixture of `test_spec_job_backend.py`. Deps: none.
2. In `reap_abandoned_tasks`, when the durable store is on
   (`getattr(self, "_store_enabled", False)`, so the `KubejobMixin`-only test
   fakes keep working), skip a task for which `fixer_works` is True, with its
   test in `tests/test_reap_abandoned_tasks.py`. Deps: 1.
3. 409 texts (`task_service.py`, `projects.py`, `execution.py`), CHANGELOG
   Unreleased Fixed, and the paragraph in `guides/pr-endgame.md`. Deps: 1.

## Tests

- `tests/test_spec_creation_claim.py`, two services on one SQLite store, fake
  process and fake monitor: another replica is refused (spec, build, delete,
  discard, correction) and freed when the process ends; the writing replica,
  with and without a store, hands over Start's claim, still holds it in the
  store afterwards, stops and builds; a retry keeps the claim; a failed or
  cancelled start releases it before the process exists and keeps it until the
  process ends after; `fixer_works` is True while the spawn is blocked; a
  monitor that raises, or returns, on a live process releases at process end; a
  cancelled monitor keeps the claim; an old monitor does not release a new
  start's claim; with the real `monitor_process`
  and a spec on disk the build, and the delegation, are started; a stale spec
  restart works; the real `execution.start_task` succeeds and another replica
  is refused; a forced `recover_task` releases.
- `pytest tests/test_spec_creation_claim.py tests/test_reap_abandoned_tasks.py`
  On the old code fifteen fail and sixteen pass; the new ones that pass there
  guard behaviour that must not change.
- The same files and tests/test_one_fixer_per_task.py,
  tests/test_worktree_actions_ask_fixer.py with
  `DATABASE_URL=postgresql+asyncpg://nobody@127.0.0.1:1/none`.
- The root suite; `ruff check`, `ruff format --check`,
  `python scripts/gen_autonomy_matrix.py --check`.
- `mypy --config-file standards/mypy.ini` and
  `ruff check --config standards/ruff.toml`, per changed source file: no count
  higher than on the base (the cq-ratchet CI job).

## Rollback

Revert the PR. A leftover claim row expires after two minutes.

## Deviations

- `apps/web-server/tests/test_subprocess_gate_refusal.py` and `tests/test_marker_nonce.py`
  get a stand-in claim: they start a spec without a job store of their own. CI found it.

## Evidence

- 1 red: `pytest tests/test_spec_creation_claim.py` on dev → 14 failed, 8 passed
- 1: `pytest` on the six changed root files → 152 passed
- 1: `pytest` on the related root tests → 730 passed
- 1: `pytest --asyncio-mode=auto` on the related web-server tests → 654 passed
- 1: `DATABASE_URL=<unreachable> pytest` on the affected files → 50 passed
- 2 red: `pytest tests/test_reap_abandoned_tasks.py tests/test_spec_creation_claim.py` on dev → 16 failed, 15 passed
- 2: `pytest tests/test_reap_abandoned_tasks.py` → passed within the 152
- 3: CHANGELOG.md
- O1: `pytest tests/test_spec_creation_claim.py` → passed within the 152
- O2: `pytest tests/test_spec_creation_claim.py` → passed within the 152
- O3: `pytest tests/test_spec_creation_claim.py` → passed within the 152
- O4: `pytest tests/test_reap_abandoned_tasks.py` → passed within the 152

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] claim still held when the delegation planner starts => fixed (apps/web-server/server/services/process_monitor.py releases right after the spec process's tracking is cleared; tests/test_spec_creation_claim.py::test_the_delegation_after_the_spec_is_not_refused)
- agy-plan r1 F2 a start that fails or is cancelled after running_tasks is set leaks the claim or drops it under a live process => fixed (apps/web-server/server/services/agent_spec_creation.py: first progress event moved after the monitor spawn, and a finally keyed on running_tasks; tests for failed and cancelled starts before and after the process)
- agy-plan r1 F3 monitor raising before it frees the slot leaks the claim, as does the stale-stop fallback => fixed (apps/web-server/server/services/agent_service.py: the monitor's finally waits for the process to end and then releases, unless a retry took the slot or the monitor was cancelled; test_a_monitor_that_gives_up_releases_the_claim_at_process_end; the fallback is unchanged)
- agy-plan r1 F4 expiry, merge/discard and 409 text, and stale spec restart not verified => fixed (plan/2026-12-25-2495-spec-creation-claim.md Done when and Tests; asserts and test_a_stale_spec_restart_is_not_refused in tests/test_spec_creation_claim.py; expiry is covered by the existing tests/test_one_fixer_per_task.py)
- agy-plan r1 F5 plan step 2 omits the durable-store guard on the watchdog => fixed (plan/2026-12-25-2495-spec-creation-claim.md step 2; the code already had the guard)
- agy-diff r1: 3 findings
- agy-diff r1 F1 the recover test never proves that the claim was held => fixed (tests/test_spec_creation_claim.py)
- agy-diff r1 F2 two tests leave a claim renewing => fixed (tests/test_spec_creation_claim.py)
- agy-diff r1 F3 the red lines count one file of two => fixed (plan/2026-12-25-2495-spec-creation-claim.md)
