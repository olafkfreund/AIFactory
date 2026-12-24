---
status: approved
issue: 2408
spec: spec/2026-12-23-2408-planning-job-not-completed.md
tiers:
  1: "heavy - concurrency: the record must exist before the Job can end, also across a restart"
  2: "heavy - concurrency and deployment: decides whether a build is announced as complete"
  3: "standard - one condition in the task list overlay, with a test"
  4: "light - documentation"
reviewers:
  - agy (plan)   # an independent check of the other places a done Job counts as completed
  - agy (diff)   # the implementer's blind spots
files:
  - apps/web-server/server/services/task_control.py
  - apps/web-server/server/services/agent_kubejob.py
  - apps/web-server/server/routes/task_service.py
  - tests/test_kubejob_planning_only.py                # new
  - docs/docs/concepts/delegation.md
  - CHANGELOG.md
  - intent/2026-12-23-2408-planning-job-not-completed.md
  - spec/2026-12-23-2408-planning-job-not-completed.md
  - plan/2026-12-23-2408-planning-job-not-completed.md
dependencies: []
---

# Plan: a planning-only Job is not a completed build

With the `kubejob` backend a planner-only Job that exits 0 is recorded and
announced as a completed build. The in-pod path was fixed in #2399
(`process_monitor.py`, `planned_only`): neither completed nor failed, usage
reported as `backlog`. Jobs get the same outcome.

Decided by the manager on the owner's pre-approval of 2026-12-23:

1. The record is `planningOnly` in `task_control.json`, written at launch.
2. `process_monitor.py` is not changed. The shared parts are
   `park_and_announce` and `emit_usage_snapshot` with status `backlog`.
3. The rate-limit retry claim does not hold after #2399. No change.
4. Delegation not waiting for a Job is a stated limit: AIFactory #2422.
5. A Job start writes no status, and a queued task keeps `queued`. The shared
   `_park` takes only `in_progress`. So the Job's own end writes `backlog` for
   "no status" and `queued`. The shared park is not widened: delegation calls it
   while a Job is still queued or running. `delegation_runner.py` is not changed.
6. A pause, a review reason, a task someone moved on and a job id that is
   running or queued again are never overwritten.
7. Parking, phase status and memory fetch are separate best-effort steps.

Traps: never contact a cluster. `tests/test_failed_build_reaches_the_task.py`
and `tests/test_needs_input_confirm.py` call `_on_kubejob_build_done` on a stub,
so the planning check must be a module function, not a mixin method. A build
with `run_terminal_completion` faked awaits it twice (completion, then the
status record).

## Steps

1. Record at launch.
   - `task_control.py`, before `strip_control_fields` (about line 254): add
     `record_planning_only(spec_dir, planning_only)`. It reads the control,
     returns if `bool(current.get("planningOnly")) == planning_only`, else drops
     `_migratedFromPlan`, sets `planningOnly` and calls `_atomic_write_json`.
   - `agent_kubejob.py`, `_start_build_unit` (about line 601): first thing in the
     `_kubejob_backend_enabled()` branch, so that a refused in-pod start changes
     nothing, call
     `task_control.record_planning_only(spec_dir_for(project_path, spec_id), stop_after_planning)`.
   - Check: `test_a_build_after_the_planning_run_completes` and
     `test_a_full_build_writes_no_planning_record`.
   - red: `python -m pytest --asyncio-mode=auto tests/test_kubejob_planning_only.py -k a_new_start`
2. End of a planning Job, in `agent_kubejob.py`.
   - Module function `_planning_only_spec_dir(job_id) -> Path | None`, before
     `class KubejobMixin`: split `project_id:spec_id`, resolve the spec dir,
     return it when `read_control(spec_dir).get("planningOnly")`. Any error is
     logged at warning and gives None. That fails open, a written limit: a planning Job is then completed.
   - `_on_kubejob_build_done` (line 332): read
     `planned = _planning_only_spec_dir(job_id)` before the first await,
     because a `done` row admits a new start that rewrites the record. After
     the review-pause block, `if planned is not None:` await
     `_finish_planning_only_job(job_id, planned)` and return.
   - Module function `_park_planning_only(spec_dir)`: read the control. When
     there is a `reviewReason`, return False. When `status` is None, `queued` or
     `planning` (a status taken over from an old plan file), call
     `task_control.write_control(spec_dir, status="backlog")`. Return True.
   - Context manager `_best_effort(step, job_id)`: run the block, log any
     `Exception` with the step name. Add `Iterator` to the `TYPE_CHECKING` import.
   - New method `_finish_planning_only_job`, three `_best_effort` blocks:
     - First `active = await self._active_job_ids()`; a newer run of the task is
       `job_id in (active or ())`. With a newer run, neither of the next two runs.
     - "parking": when `_park_planning_only(spec_dir)` is True,
       `await park_and_announce(job_id, spec_dir)` (import from
       `.delegation_runner` inside the method). Nothing is announced for a task
       with a review reason.
     - "phase status":
       `TaskLogWriter(spec_dir, project_id).set_phase_status(spec_id, TaskPhase.PLANNING, "completed")`.
     - "memory fetch":
       `await asyncio.to_thread(workspace_fetch.maybe_fetch_memory, spec_dir, spec_id)`.
       Only a completion fetches the planner's memory, and none runs.
   - Then, as the pause path does: `_report_orphaned_worktrees`, `_drain_queue`,
     `_report_kubejob_usage(job_id, "backlog", always=True)`.
   - `_report_kubejob_usage` (line 297): add `always: bool = False`; emit when
     `fetched or always`; say in the docstring that it is for a run with no
     terminal event.
   - Check: `test_a_planning_job_is_not_completed`,
     `test_the_job_plan_does_not_set_the_status`,
     `test_a_task_that_moved_on_is_not_parked`,
     `test_a_newer_run_is_not_parked`,
     `test_one_failed_step_does_not_stop_the_others` and
     `test_a_new_start_does_not_change_how_the_ended_job_is_read`.
   - red: `python -m pytest --asyncio-mode=auto tests/test_kubejob_planning_only.py -k "planning_job or job_plan or moved_on or newer_run or failed_step"`
3. Task list, `routes/task_service.py`.
   - Add `spec_dir_for` to the `server.specpath` import.
   - Add `_only_planned(task) -> bool` before `overlay_durable_status`: the
     control file's `planningOnly` for
     `spec_dir_for(resolve_project_path(task.project_id), task.spec_id)`;
     False on any error.
   - In the overlay loop:
     `if mapped is None or (lifecycle == "done" and _only_planned(task)): continue`.
   - Check: `test_the_done_row_does_not_show_a_planning_run_as_completed`.
4. Documentation.
   - `docs/docs/concepts/delegation.md`, after the paragraph starting "A
     delegated task that requires plan review": with `kubejob`, a successful
     planning-only Job does not complete the task or start a hand-over, the task
     goes to `backlog` and usage is reported; a failed one marks it failed;
     known limit: delegation does not wait for the Job, so the comment is
     posted and the agent assigned without the plan (#2422).
   - `CHANGELOG.md`, Unreleased, Fixed: one bullet with the same facts, `(#2408)`.

## Tests

New `tests/test_kubejob_planning_only.py`, using `_kj`, `_rtc` and `_statuses`
from `tests/test_agent_service_kubejob_backend.py`. It starts the Job through
`_start_build_unit` with `_dispatch_build_job` faked.

- `test_a_planning_job_is_not_completed[packed, co-mount]`: ends through
  `KubeJobBuildBackend(store, on_done=...)._done`; no completion, no
  `.terminal_completion_emitted`, status `backlog`, one `backlog` event, queue
  drained, planning phase `completed` in the task log, memory fetched.
- `test_a_new_start_does_not_change_how_the_ended_job_is_read`.
- `test_a_build_after_the_planning_run_completes`.
- `test_a_full_build_writes_no_planning_record`.
- `test_the_job_plan_does_not_set_the_status[queued, written]`, 8 cases: a
  fresh task (only `planningOnly` in the control file) and a queued one; the
  fetched plan says `in_progress`, `planning`, `completed` or `done`. A new
  `AgentService` ends the Job. `spec_to_task` plus `overlay_durable_status`
  gives `backlog`, `reap_abandoned_tasks(deadline_seconds=-1)` returns nothing,
  and one `backlog` status is announced.
- `test_a_task_that_moved_on_is_not_parked`, 4 cases: `human_review`, `done`,
  `in_progress` with `needs_input`, and a review reason with no status.
- `test_a_newer_run_is_not_parked`: the job id is running again.
- `test_one_failed_step_does_not_stop_the_others`, 3 cases.
- `test_the_done_row_does_not_show_a_planning_run_as_completed`: a planning
  and a full `done` row, and a `failed` row with `planningOnly`.

24 tests in all. Run with `--asyncio-mode=auto`, a temporary HOME, together with the kubejob,
delegation, pause and task-control tests. Ruff with the default config and with
`standards/ruff.toml`; no new finding.

## Rollback

Revert the commit. Old code ignores a `planningOnly` key left in a control
file and never clears it. Before the change is applied again, or in a mixed
rollout, a full Job started by old code on such a task and ended by new code
takes the planning-only end. Starting that task once more with new code clears
the key.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A planning Job neither completes nor fails the task, also after a restart or a new start | `test_a_planning_job_is_not_completed`, `test_a_new_start_does_not_change_how_the_ended_job_is_read` | pre-merge |
| O2 Its usage is reported | the same test, both cases | pre-merge |
| O3 The task list does not show it as completed | `test_the_done_row_does_not_show_a_planning_run_as_completed` | pre-merge |
| O4 A later full build completes | `test_a_build_after_the_planning_run_completes` | pre-merge |
| O5 The task ends as `backlog`; a later move stays | `test_the_job_plan_does_not_set_the_status`, `test_a_task_that_moved_on_is_not_parked`, `test_a_newer_run_is_not_parked` | pre-merge |

## Deviations

- Step 1: the record is also written on the in-pod branch, after the refusal check.
  With a database, a planning-only run in the pod leaves a `done` row too, and the
  task list showed it as completed; a full build in the pod did not clear the
  record of an earlier planning Job. Found by the code review. One test, two cases.

## Evidence

- 1 red: `pytest tests/test_kubejob_planning_only.py` on dev without this change → 21 failed, 5 passed
- 1: `pytest tests/test_kubejob_planning_only.py` → 28 passed
- 2 red: the same file on the trial before the second plan review → 4 failed, 22 passed
- 2: `pytest tests/` files that name the kubejob, delegation, task control or overlay code → 1291 passed, 1 skipped
- 2: the same selection in `apps/web-server/tests` → 836 passed
- 3: apps/web-server/server/routes/task_service.py
- 4: docs/docs/concepts/delegation.md
- O1: `pytest tests/test_kubejob_planning_only.py` → 28 passed
- O2: `pytest tests/test_kubejob_planning_only.py -k test_a_planning_job_is_not_completed` → 2 passed
- O3: `pytest tests/test_kubejob_planning_only.py -k test_the_done_row` → passed
- O4: `pytest tests/test_kubejob_planning_only.py -k test_a_build_after` → passed
- O5: `pytest tests/test_kubejob_planning_only.py -k "job_plan or moved_on"` → passed

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 [blocker] A fresh or a queued task is not parked, so the Job's own plan file decides what is shown => fixed (32c269b1cf)
- agy-plan r1 F2 A failing task log write skips the parking => fixed (32c269b1cf)
- agy-plan r1 F3 No test builds a new service between start and end => fixed (32c269b1cf)
- agy-plan r2: 4 findings
- agy-plan r2 F1 A review reason without a status is still announced as backlog => fixed (30c24ba48d)
- agy-plan r2 F2 An ended planning Job marks the planning phase of a newer run completed => fixed (30c24ba48d)
- agy-plan r2 F3 A refused in-pod start already changes the control file => fixed (30c24ba48d)
- agy-plan r2 F4 A planning status taken over from an old plan file is not parked or announced => fixed (30c24ba48d)
- agy-diff r1: 2 findings
- agy-diff r1 F1 A planning-only run in the pod is not recorded, and a full build in the pod does not clear the record => fixed (94251c152c)
- agy-diff r1 F2 The Tests section names 24 tests => rejected: approved text; Evidence names the present number
