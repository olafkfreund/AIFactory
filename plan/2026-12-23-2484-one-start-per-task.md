---
status: approved
issue: 2484
spec: spec/2026-12-23-2484-one-start-per-task.md
tiers:
  1: "heavy - concurrency: process lifetime against slot release"
  2: "heavy - concurrency: admission lock"
  3: "light - documentation"
reviewers:
  - agy (plan)   # a second look at the two race windows
  - agy (diff)   # the implementer's blind spots
files:
  - apps/web-server/server/services/agent_service.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/tests/test_double_start_2484.py   # new
  - CHANGELOG.md
  - docs/docs/task-lifecycle.md
  - intent/2026-12-23-2484-one-start-per-task.md
  - spec/2026-12-23-2484-one-start-per-task.md
  - plan/2026-12-23-2484-one-start-per-task.md
dependencies: []
---

# Plan: one task must not be able to start twice

Decided by the manager on the owner's pre-approval of 2026-12-23. This covers
every decision below.

A build start that fails after its process was launched must stop that process
before the slot is freed. The memory queue must check for a duplicate inside the
admission lock. The durable admit logic and Kubernetes dispatch do not change
(Kubernetes has neither gap: #1677 deletes the Job when `dispatch` cannot record
it, and nothing raises after a successful dispatch). A tried patch and the test
file exist from planning; the steps below are complete without them.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A failed start leaves no process, then frees its slot | `test_failed_start_leaves_no_process`, `test_failed_start_cleanup_is_bounded_and_kills_the_group`, `test_a_second_cancel_does_not_stop_the_cleanup`, `test_the_cleanup_never_signals_group_zero` | pre-merge |
| O2 Two Starts at once give the task one place | `test_two_starts_at_once_take_one_place` | pre-merge |
| O3 The second Start gets the queued answer | `test_start_route_answers_the_second_start` | pre-merge |

## Steps

1. `services/agent_service.py`, with `tests/test_double_start_2484.py` written
   first. In `_spawn_task_execution`, wrap everything from
   `self.running_tasks[task_id] = proc` up to the comment "Start output
   processing in background" in `try` / `except BaseException:
   await self._discard_unwatched_process(task_id, proc); raise`. Inside it,
   move the "Emit initial progress" block after the two
   `set_phase_status(..., "active")` calls. Add the method
   `_discard_unwatched_process` before `stop_stale_spec_creation`:
   `_signal_process_tree(proc, SIGTERM)`; `wait_for(proc.communicate(),
   _UNWATCHED_GRACE_S)` with `TimeoutError` suppressed (communicate, not wait:
   nothing else reads the pipes yet); then always
   `os.killpg(proc.pid, SIGKILL)` with `ProcessLookupError` and
   `PermissionError` suppressed (by group id, because the leader may already be
   reaped), only when `proc.pid` is an int above 0, because group 0 is the
   server's own; then the same bounded `communicate` again. The SIGKILL is in
   a `finally` of the first wait, and the clean-up below in a `finally` of
   both, so a second cancel cannot skip them. Add
   `_UNWATCHED_GRACE_S = 5.0` at module level. Then pop `running_tasks`, `_spec_stderr_logs`,
   `_task_sequence_numbers`, `_last_emitted_task_update`, `_task_start_times`,
   `_spec_dirs`, `_task_log_writers`, `_task_current_phases`,
   `_task_marker_nonces`, `_task_user_ids`, and call
   `_release_task_credential(task_id)`
   → verify by `pytest apps/web-server/tests/test_double_start_2484.py -k failed_start -o asyncio_mode=auto`
   Deps: none
   Traps: do not call `stop_task` (it writes "stopped by user" and `failed`,
   against #2476); tests start only `sleep` (some under `sh -c`), through
   `AIFACTORY_TEST_AGENT_CMD`.
   Skills: none
2. `services/agent_service.py`, `start_task_execution`: first lines inside the
   memory path's `async with self._admission_lock:` raise
   `ValueError(f"Task {task_id} is already queued")` if an entry exists, and
   `... is already running` if the task is in `running_tasks`. Keep the check
   above the lock. `routes/execution.py`, `start_task`: in the
   `except Exception` of the `start_task_execution` call, if the error is a
   `ValueError` (any other error still answers 500, for both answers here):
   if `await keeps_queued_place(task_id, "in_progress",
   agent_service)`, return `_queued_response(task_id)`; else, if
   `await agent_service.is_running_anywhere(task_id)`, raise the same 409
   "Task is already running" as above
   → verify by `pytest apps/web-server/tests/test_double_start_2484.py -o asyncio_mode=auto`
   Deps: 1
   Traps: do not touch `_start_task_execution_durable` or the job store.
   Skills: none
3. `CHANGELOG.md` `[Unreleased]` / `Fixed`: two bullets (#2484).
   `docs/docs/task-lifecycle.md`, the queued-build bullet: a task takes one
   place; a build whose start fails part way is stopped before its slot is freed
   → verify by `git diff --stat` shows both files
   Deps: 2
   Traps: none
   Skills: none

## Tests

`pytest apps/web-server/tests -q -o asyncio_mode=auto -n 4` passes (as CI, with a
temporary HOME). `ruff check` and `ruff format --check` pass on the changed
files. On the old code all 12 cases of the new test file fail.

## Rollback

Revert the merge commit. No data or schema change.

## Deviations

None yet.

- The test file has 14 cases, not 12: the plan review added two.

## Evidence

- 1 red: `pytest tests/test_double_start_2484.py` in apps/web-server with the code of dev → 14 failed
- 1: a2aa2c01
- 1: `pytest tests/test_double_start_2484.py` → 14 passed
- 2 red: `pytest tests/test_double_start_2484.py` in apps/web-server with the code of dev → 14 failed
- 2: a2aa2c01
- 2: `pytest tests` in apps/web-server → 2837 passed, 1 skipped
- 2: `pytest` on the 106 root test files that name the service, with an unreachable database → 1727 passed, 26 skipped
- 3: CHANGELOG.md
- 3: docs/docs/task-lifecycle.md
- O1: `pytest tests/test_double_start_2484.py` → 14 passed
- O2: `pytest tests/test_double_start_2484.py` → 14 passed
- O3: `pytest tests/test_double_start_2484.py` → 14 passed

## Review triage

- Cleanup could block without limit and miss a child that ignores SIGTERM
  (design and proof reviews): fixed, step 1. Confirmed by the `child`,
  `quiet-child` and `escaped` cases failing on the first trial patch.
- No test failed without the SIGKILL step, the `BaseException` clause or the
  credential release: cases added.
- A second Start that lost to a running build got 500: now 409, step 2.

- agy-plan r1: 4 findings
- agy-plan r1 F1 a second cancel skips the kill and the clean-up => fixed (62c355c1)
- agy-plan r1 F2 the 409 could be read as valid for every error => fixed (62c355c1)
- agy-plan r1 F3 the group kill does not guard the process id => fixed (62c355c1)
- agy-plan r1 F4 a cancelled Start can leave the planning phase active => fixed (62c355c1)
- agy-diff r1: 1 finding
- agy-diff r1 F1 the Tests section says 12 cases, the file has 14 => fixed (plan/2026-12-23-2484-one-start-per-task.md)
