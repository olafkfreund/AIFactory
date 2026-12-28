---
status: approved
issue: 2523
spec: spec/2026-12-25-2523-stop-between-processes.md
tiers:
  1: "heavy — process stop concurrency"
  2: "heavy — process stop concurrency"
  3: "standard — descriptor lifetime around two spawns, with a regression check"
  4: "light — changelog"
reviewers:
  - agy   # plan review: heavy concurrency change
  - agy   # diff review: a provider other than the implementer
files:
  - intent/2026-12-25-2523-stop-between-processes.md
  - spec/2026-12-25-2523-stop-between-processes.md
  - plan/2026-12-25-2523-stop-between-processes.md
  - apps/web-server/server/background.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/services/agent_emit.py
  - apps/web-server/server/services/agent_kubejob.py
  - apps/web-server/server/services/agent_service.py
  - apps/web-server/server/services/agent_spec_creation.py
  - apps/web-server/server/services/delegation_runner.py
  - apps/web-server/server/services/process_monitor.py
  - apps/web-server/tests/test_approve_delegated.py
  - apps/web-server/tests/test_project_env_call_sites.py
  - apps/web-server/tests/test_queue_start_status.py
  - apps/web-server/tests/test_scan_hold_board.py
  - apps/web-server/tests/test_unreadable_control.py
  - tests/rmux/test_remote_control.py
  - tests/rmux/test_test_mode.py
  - tests/test_agent_service_kubejob_backend.py
  - tests/test_recover_refuses_live_build.py
  - tests/test_stop_between_processes.py
  - tests/test_stop_detached_process.py
  - tests/test_stop_during_retry.py
  - CHANGELOG.md
dependencies: []
---

# Plan: Stop also works between two processes of a task (#2523)

Decided by the manager on the owner's pre-approval of 2026-12-23.

**Order:** #2494, then #2514, #2535, #2545, #2547 and #2555, then this.
Line numbers below are from the base with all of them applied, before this
change.

What the base already does, and this change keeps:

- `stop_task` drops a pending delegation and sets a stopped planner's partial
  plan aside, for a local run and for a Job (#2555).
- A spec creation takes the task's claim before it spawns (#2495). The
  `between_runs` refusal comes after it; a claim that cannot be had answers
  "is busy" instead of "already running".

The manager implements all steps in one session.

Root causes: `_task_stopped` is keyed by task id although each process already
carries `stopped_by_user`. The monitor drops `running_tasks[task_id]` before
`start_task_execution`, so the Stop route answers 404. Two spawns close only
the slave end of their terminal.

## Done when

| Outcome | Proven by | When |
| ------- | --------- | ---- |
| O1 a Stop never changes a later run | `test_a_stopped_runs_late_monitor_leaves_the_next_run_alone`, `test_stop_during_a_delegation_assigns_nothing`, `test_a_monitor_does_not_inherit_a_hand_off`, `test_a_stop_while_the_end_is_written_keeps_the_next_run`, `test_a_stop_while_the_end_is_announced_keeps_the_terminal`, `test_a_stop_between_two_events_drops_the_later_ones`, `test_no_task_update_from_a_stopped_runs_monitor`, `test_a_failed_continuation_keeps_the_next_run`, `test_a_stopped_planner_leaves_the_next_runs_plan`, `test_a_stop_while_the_claim_ends_writes_no_log`, `test_a_stop_while_a_question_is_announced_opens_none`, `test_a_stop_at_the_review_checkpoint_marks_no_phase` | pre-merge |
| O2 nothing left running or starting | `test_stop_between_two_processes_leaves_none` (8 cases), `test_stop_waits_for_a_start_without_a_process` (kubejob, queued), `test_nothing_starts_after_a_stop`, `test_only_the_hand_off_starts_during_a_hand_off`, `test_forced_recover_during_a_hand_off_stops_it`, the delegation test | pre-merge |
| O3 no terminal descriptor left open | `test_a_first_start_keeps_no_terminal_open` (build, spec), `test_a_failed_spawn_keeps_no_terminal_open` | pre-merge |

All in `tests/test_stop_between_processes.py`. Trial run: 28 pass. With the
server code as the plan review saw it, 11 fail: the ones added or extended
after that review.

## Steps

1. One mark per run.
   - `agent_service.py`: remove `_task_stopped` (287, and the `add` at 1675).
   - `process_monitor.py`: 256, 287 and 693 drop the `discard`; 525 and 753
     read `getattr(proc, "stopped_by_user", False)`.
   - Tests: drop the `_task_stopped` asserts in `test_stop_detached_process.py`
     and `test_stop_during_retry.py`; in `test_scan_hold_board.py` set
     `process.stopped_by_user = True` instead of adding to the set.
   → verify by `pytest tests/test_stop_detached_process.py tests/test_stop_during_retry.py`
   and, from `apps/web-server`, `tests/test_scan_hold_board.py`.
   Deps: none
   Traps: keep the `is True` comparison, test doubles are `MagicMock`s.
   Skills: none
2. A visible hand-off. Write `tests/test_stop_between_processes.py` first.
   - `agent_service.py`: add the module `ContextVar` `HANDOFF_RUN`,
     `run_stopped()` and `self._handoffs`. Add `_handoff_run(task_id)`: the
     entry unless marked. `_monitor_process` sets `HANDOFF_RUN` to `None`
     first and removes its own `_handoffs` entry in a `finally`.
   - Add the decorator `_tracked_start` on `start_task_execution`: raise for a
     stopped run or when `between_runs(task_id)`; keep an event in
     `_starting[task_id]` while the start runs. Type it with `ParamSpec`.
   - Add `between_runs(task_id)`: in `_stopping`, or `HANDOFF_RUN` is `None`
     and `_handoff_run` is set. `agent_spec_creation.py`: `start_spec_creation`
     refuses on it too.
   - `stop_task` becomes a wrapper around `_stop_task`. `_stopping` maps the id
     to an event. A Stop that finds one waits on it and returns True; else the
     wrapper removes and sets it when `_stop_task` returns. `_stop_task` carries
     `noqa: PLR0912`. In `_stop_task`: take
     `handoff = self._handoff_run(task_id)` after `drop_delegation`, mark it,
     add to `_stopping` and await the `_starting` events, all before
     `remove_queued`. Try the
     Kubernetes Job whenever the task has no process; return False only when
     `handoff` is None too. `proc` is
     `self.running_tasks.get(task_id) or handoff`.
   - `is_running` is also true for a hand-off and for `_stopping`.
   - `_spawn_task_execution`: just before `pty.openpty()`, when
     `run_stopped()`, release the task credential and raise `RuntimeError`.
     The durable path frees its row on any exception.
   - `process_monitor.py`: add `_start_next(service, task_id, run, start, /,
     **kwargs)`; it returns False when the run was stopped. Set
     `service._handoffs[task_id] = proc` before the `del` after spec creation
     and between sessions. Call `run_delegation` and both
     `start_task_execution` calls through `_start_next`, log "started" only
     when True, and skip `park_and_announce` for a marked run. `_start_next`
     drops the `_handoffs` entry after a start that was not stopped. The four
     end-of-run clean-ups that follow an await (human review after spec
     creation, human review or pause, normal end, the error path) return
     first if the run is marked.
   - `routes/execution.py`: Recover calls `stop_task` also when
     `between_runs`. Give the two agent doubles in
     `test_recover_refuses_live_build.py` and `test_queue_start_status.py`
     that method, and the ones in `test_approve_delegated.py` and
     `test_unreadable_control.py`.
   - `delegation_runner.py`: `_require_not_paused` raises 409 and `_park`
     returns for `run_stopped()`.
   → verify by `pytest tests/test_stop_between_processes.py`
   Deps: 1
   Traps: the Stop in the test must be a separate task, as a request is: a
   start holds `_admission_lock` and `stop_task` waits for it. Do not set
   `HANDOFF_RUN` to None inside the spawn: a delegation reads it after its
   planner has started.
   Skills: none
3. Terminal descriptor.
   - `background.py`: add `close_when_ended(proc, fd)` (`await proc.wait()`,
     then `os.close(fd)`, run with `spawn`), and `import os`. No `finally`:
     a cancelled wait means the portal is going away.
   - `agent_service.py` (1413) and `agent_spec_creation.py` (410): spawn in a
     `try`; close the master on failure and the slave in `finally`; then call
     `close_when_ended`.
   - `tests/rmux/test_remote_control.py` and `test_test_mode.py`: their
     `agent_service` fixtures stub `close_when_ended`, because `pty.openpty`
     is faked with invented numbers. Without this the whole suite breaks.
   - `apps/web-server/tests/test_project_env_call_sites.py`: the fake spawn
     no longer closes the slave end itself.
   → verify by the full `tests/` and `apps/web-server/tests` runs.
   Deps: 2
   Traps: do not close the master right after the spawn (spec, alternatives).
   Skills: none
After the plan review, part of steps 1 and 2:

- `process_monitor.py`: a local `overtaken()` (stopped, or another run holds
  the id) after each await of the end paths, including right after the
  normal end's status write and before the rmux reap (spec, point 7).
- `agent_emit.py`: `MONITORED_RUN`, checked in both event funnels and before
  the progress callbacks; `agent_service.py` `_monitor_process` sets it, and
  `_tracked_start` pops an empty `_starting` entry (points 8 and 9).
- `agent_kubejob.py` `_stop_kubejob_build`: discard the id from the live set
  and from this tick's dispatches (point 9).
- Tests: `test_unreadable_control.py` gives the monitor the registered run;
  `test_agent_service_kubejob_backend.py`'s bare service gets the two sets.
  → verify by the new tests and the files that name the changed modules.

4. `CHANGELOG.md`: one entry at the top of `[Unreleased]` / `### Fixed`.
   No guide or API description states the old behaviour.
   → verify by reading the line.
   Deps: 1, 2, 3
   Traps: none
   Skills: none

## Post-merge

1. File the follow-up: a Stop during the first start of a task still answers
   "Task is not running".

## Tests

- `pytest tests/test_stop_between_processes.py` → 29 passed.
- The `tests/` files that name a changed module (104), without `-n` (workers
  collect different tests) → 1601 passed, 56 skipped, 4 failed in
  `test_agent_service_kubejob_backend.py` for the bare service; that file then
  passes with the two sets added.
- From `apps/web-server`, the files that name a changed module (46), with
  `--asyncio-mode=auto` → 1027 passed, 1 failed:
  `test_a_failed_planners_plan_is_not_reused[failed]`, which also fails on the
  base.
- `ruff format`, `ruff check`, F821; no new strict `ruff` findings in changed
  files and no new `mypy --strict` errors against the base.

Not run after the review fixes: the full suites. Not tested: a real cluster, a
real database, a real rmux session with the durable store, several replicas.

## Rollback

Revert the commit. No data or schema changes.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_stop_between_processes.py` with the new tests on dev's code, the one missing name added as None → 28 failed
- 1: `pytest tests/test_stop_between_processes.py` → 29 passed
- 1: `pytest` on the tests/ files that name the agent service, the monitor, Jobs, execution or background tasks → 1481 passed, 16 skipped
- 2 red: `pytest tests/test_stop_between_processes.py` with the new tests on dev's code, the one missing name added as None → 28 failed
- 2: `pytest tests/test_stop_between_processes.py` → 29 passed
- 2: `pytest` on apps/web-server/tests → 3025 passed, 1 skipped
- 3: `pytest tests/test_stop_between_processes.py` → 29 passed
- 4: CHANGELOG.md
- O1: `pytest tests/test_stop_between_processes.py` → 29 passed
- O2: `pytest tests/test_stop_between_processes.py` → 29 passed
- O3: `pytest tests/test_stop_between_processes.py` → 29 passed

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 [blocker] Normal-end stop check came after user id, events, notify and reap => fixed (apps/web-server/server/services/process_monitor.py)
- agy-plan r1 F2 _starting kept an empty set for every task ever started => fixed (apps/web-server/server/services/agent_service.py)
- agy-plan r1 F3 Stopped Kubernetes build stayed "running" until the next reconcile tick => fixed (apps/web-server/server/services/agent_kubejob.py)
- agy-diff r1: 2 findings
- agy-diff r1 F1 A stop during the last progress event still sent a notification => fixed (apps/web-server/server/services/process_monitor.py)
- agy-diff r1 F2 Child tasks keep a reference to the ended process until they exit => rejected: harmless, the process is only held in memory a little longer
