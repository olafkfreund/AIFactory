---
status: approved
issue: 2494
spec: spec/2026-12-23-2494-stop-detached-process.md
tiers:
  1: "heavy — process stop and monitor concurrency"
  2: "heavy — concurrency on the durable job row"
  3: "heavy — recover and process kill, concurrency"
  4: "light — changelog"
reviewers:
  - agy   # plan review: heavy concurrency change
  - agy   # diff review: a provider other than the implementer
files:
  - intent/2026-12-23-2494-stop-detached-process.md
  - spec/2026-12-23-2494-stop-detached-process.md
  - plan/2026-12-23-2494-stop-detached-process.md
  - apps/web-server/server/services/agent_service.py
  - apps/web-server/server/services/process_monitor.py
  - apps/web-server/server/services/agent_credential.py
  - apps/web-server/server/routes/execution.py
  - apps/backend/runners/github/gh_client.py
  - apps/backend/runners/github/test_gh_client.py
  - tests/test_stop_detached_process.py
  - tests/test_agent_service_durable_admission.py
  - CHANGELOG.md
dependencies: []
---

# Plan: Stop ends the run, whatever a detached process does (#2494)

Decided by the manager on the owner's pre-approval of 2026-12-23.

Facts: on the standard asyncio loop `proc.wait()` returns only when the process
ended and its pipes closed. On uvloop (the shipped server) it returns at exit.
The manager implements all steps in one session. Test both loops. CI runs the
root suite against a real, empty Postgres, so the new tests set their own store.

## Done when

| Outcome | Proven by | When |
| ------- | --------- | ---- |
| O1 Stop is bounded, writes all state, queue moves | `tests/test_stop_detached_process.py` | pre-merge |
| O2 no further step, no left-over task | same file, retry and pending-task checks | pre-merge |
| O1, O2 a late old monitor leaves a queued restart alone | same file, `test_late_monitor_leaves_a_queued_restart_queued` | pre-merge |
| O1 Stop signals only the run's group | same file, `test_a_retried_build_leads_its_own_group` | pre-merge |
| O3 other sites bounded | rate-limit and recover tests, `test_gh_client.py` | pre-merge |
| O4 cancelled start frees its row | `test_durable_cancelled_start_frees_the_row` | pre-merge |

## Steps

1. Bounded stop. Add `tests/test_stop_detached_process.py` first and see it
   fail. In `agent_service.py`:
   - import `kill_descendants` from `core.proc_tree` next to the `core.auth`
     import (`subprocess_env` puts `apps/backend` on the path before it);
   - add `_STOP_GRACE_S = 5.0` next to `_UNWATCHED_GRACE_S`;
   - add `async def _ended(proc)`: `await proc.wait()`, then sleep 0.05 s until
     `at_eof()` on `getattr(proc, "stdout", None)` and `stderr` (test fakes have
     neither);
   - add method `_stop_process(proc)`: `_signal_process_tree` SIGTERM; wait
     `_STOP_GRACE_S` on `_ended`, and on success `_kill_group` and return;
     `kill_descendants` unless `SpecJobProcess`;
     `_signal_process_tree` SIGKILL plus `_kill_group`; wait again; then `proc._transport.close()` if present;
     a `SpecJobProcess` has none, so Stop returns after both graces (about 10 s)
     while its runner may still be deleting the Job (accepted, spec Risks);
   - add static `_kill_group(proc)`: `os.killpg(pid, SIGKILL)` for a positive
     int pid; use it in `_kill_process_group` too;
   - end `stop_task` with `await self._drain_queue()` (it never raises);
   - in `stop_task` (about line 1590) replace the SIGTERM/wait/SIGKILL/wait
     block with `proc.stopped_by_user = True` and `await self._stop_process(proc)`.
   In `process_monitor.py`:
   - after the final `_sync_worktree_files` and before `exit_model`: if
     `getattr(proc, "stopped_by_user", False) is True`, discard the id from
     `_task_stopped` and return (`is True` because tests pass `MagicMock`
     processes). Keep the later `_task_stopped` check;
   - in the rate-limit branch (about line 221) replace terminate and wait with
     `await service._stop_process(proc)` and `return_code = proc.returncode`,
     inside one `try` that sets `return_code = 1`.
   In `agent_service.py` `_monitor_process`: right after `monitor_process`
   returns, return if `getattr(proc, "stopped_by_user", False) is True`, before
   `_free_durable_slot_on_exit` and `_drain_queue`. `stop_task` did both, and a
   new start of the task may be queued by then; `mark_terminal` would write over
   its row. Test with a real SQLite store, cap 1 and one waiting task: Stop then
   Start, and Recover with `autoRestart`, the old monitor held in its final sync.
   In `agent_credential.py`: add `start_new_session=True` to the two retry
   spawns (`_retry_task_with_fallback_model`, `_retry_task_with_profile`). Without
   it Stop signals the web server's own group, and Recover now calls Stop.
2. Cancelled durable start. Add the parametrised
   `test_durable_cancelled_start_frees_the_row` (no owner, local process, k8s
   Job) and see `[None]` fail. In
   `_start_task_execution_durable` change `except Exception` to
   `except BaseException`, and call `mark_terminal` only when the task is not in
   `running_tasks` and `_k8s_job_owns(task_id)` is false. Still re-raise.
3. Other sites. Add the recover test (real shell, non-Claude model) and see it
   fail. `routes/execution.py` recover (about line 1311): replace
   `proc.terminate()` and `await proc.wait()` with
   `await agent_service.stop_task(task_id)`; keep the `del` fallback.
   `gh_client.py` (about line
   170): replace `proc.kill()` and `await proc.wait()` with
   `await kill_tree(proc)`, import from `core.proc_tree`. Add the detached-child
   test to `test_gh_client.py`.
4. `CHANGELOG.md`, Unreleased, Fixed: one line for #2494. No guide or OpenAPI
   change: no route, field or setting changes.

## Tests

Run with a temporary HOME. The new and durable tests also with
`DATABASE_URL=postgresql+asyncpg://nobody@127.0.0.1:1/none`.

- `pytest tests/test_stop_detached_process.py tests/test_agent_service_durable_admission.py`
- `pytest apps/web-server/tests -o asyncio_mode=auto`
- `pytest tests -m "not slow"`
- `pytest apps/backend/runners/github/test_gh_client.py -o asyncio_mode=auto -o "pythonpath=apps/backend/runners/github apps/backend"`
- `ruff check` and `ruff format --check` on the changed Python files. CI also
  runs the `cq_ratchet.py` gate (`cq-ratchet.yml`) on touched files.

## Rollback

Revert the commit. No data, schema or setting changes.

## Deviations

- `docs/docs/compliance/autonomy-matrix.md`, `docs/static/compliance/autonomy-matrix.json`:
  regenerated, because `agent_service.py` now imports `core.proc_tree`, which the
  script counts.

- Step 3 without `gh_client.py` and its test: that file is a copy of the hub's and
  must stay equal to it, so the fix goes there first (Factory#4068). Until then a
  timed-out `gh` call can still wait on a detached child. The evidence lines about
  `test_gh_client.py` describe the earlier state of this branch.

## Evidence

- 1 red: `pytest tests/test_stop_detached_process.py` on dev → 23 failed, 1 passed
- 1: `pytest tests/test_stop_detached_process.py tests/test_agent_service_durable_admission.py` → 33 passed
- 1: `pytest --asyncio-mode=auto -n 4 tests` in apps/web-server → 2855 passed, 1 skipped
- 1: `pytest` on the related root tests → 1771 passed, 4 skipped, 1 failed (test_network_check_accepts_chart_and_rejects_broad_policies, which fails on dev here too)
- 2 red: `pytest tests/test_stop_detached_process.py` on dev → 23 failed, 1 passed
- 2: `DATABASE_URL=<unreachable> pytest tests/test_stop_detached_process.py tests/test_agent_service_durable_admission.py` → 33 passed
- 3 red: `pytest tests/test_stop_detached_process.py` on dev → 23 failed, 1 passed
- 3: `pytest apps/backend/runners/github/test_gh_client.py` → 5 passed
- 3: `cq_ratchet.py --base origin/dev` for ruff and mypy → 0 regressed
- 4: CHANGELOG.md
- O1: `pytest tests/test_stop_detached_process.py` → passed within the 33
- O2: `pytest tests/test_stop_detached_process.py` → passed within the 33
- O3: `pytest tests/test_stop_detached_process.py` and `pytest apps/backend/runners/github/test_gh_client.py` → passed
- O4: `pytest tests/test_agent_service_durable_admission.py` → passed within the 33

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 [blocker] old monitor of a stopped run writes over a queued restart's job row => fixed (apps/web-server/server/services/agent_service.py, `_monitor_process` returns early for a stopped process; tests/test_stop_detached_process.py::test_late_monitor_leaves_a_queued_restart_queued)
- agy-plan r1 F2 `_ended` uses at_eof on fakes and on unread bytes => rejected: no test double used with Stop has AsyncMock or non-StreamReader streams (the fakes have no stdout or stderr, and 168 targeted tests pass). Unread bytes need a dead reader, because readers drain every stopped process. Even then Stop ends within both graces (10 s) and closes the transport. Noted under spec Risks.
- agy-plan r1 F3 retry spawns lack start_new_session, so Stop signals the web server's group => fixed (apps/web-server/server/services/agent_credential.py, both retry spawns; tests/test_stop_detached_process.py::test_a_retried_build_leads_its_own_group)
- agy-diff r1: 1 finding
- agy-diff r1 F1 the deviation names the wrong reason for the matrix change => fixed (plan/2026-12-23-2494-stop-detached-process.md)
