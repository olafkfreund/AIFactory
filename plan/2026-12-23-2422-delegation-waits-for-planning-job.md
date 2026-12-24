---
status: approved
issue: 2422
spec: spec/2026-12-23-2422-delegation-waits-for-planning-job.md
tiers:
  1: "heavy - concurrency: one caller must win the pending delegation"
  2: "heavy - concurrency: posting moves from the request to the Job's end"
  3: "heavy - concurrency and deployment: every way a Job ends or is stopped"
  4: "heavy - deployment: deletes a running Kubernetes Job"
  5: "heavy - concurrency: a human's answer and approval resume through the new status"
  6: "light - documentation"
reviewers:
  - agy (plan)   # a second look for Job endings and human actions that are missed
  - agy (diff)   # the implementer's blind spots
files:
  - apps/web-server/server/services/task_control.py
  - apps/web-server/server/services/delegation_runner.py
  - apps/web-server/server/services/agent_kubejob.py
  - apps/web-server/server/services/agent_queue.py
  - apps/web-server/server/services/agent_service.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/routes/plan_approval.py
  - apps/web-server/server/routes/projects.py
  - apps/web-server/server/services/auto_fix_service.py
  - apps/web-server/server/services/question_answers.py
  - apps/web-server/server/services/build_backend.py
  - tests/test_kubejob_delegation.py                  # new
  - apps/web-server/tests/test_approve_delegated.py
  - tests/test_build_backend_503.py
  - tests/test_backlog_ingestion_e2e.py
  - docs/docs/concepts/delegation.md
  - CHANGELOG.md
  - intent/2026-12-23-2422-delegation-waits-for-planning-job.md
  - spec/2026-12-23-2422-delegation-waits-for-planning-job.md
  - plan/2026-12-23-2422-delegation-waits-for-planning-job.md
dependencies: []
---

# Plan: delegation waits for the planning Job

With the `kubejob` backend the planner start returns no process, so the plan
comment is posted and the agent assigned before there is a plan.

Decided by the manager on the owner's pre-approval of 2026-12-23:

1. Go on from the Job's end. A pending delegation is
   `delegation: {issue, startedAt}` in `task_control.json`, so it survives a
   restart. No request or coroutine waits.
2. A failed, undispatchable or overdue planning Job posts what was written and
   assigns, as a failed local planner does.
3. The limit of a Job is 900 s from its dispatch: `_SWEEP_GRACE_SECONDS`
   (600 s, the longest grace the repository gives a new Job) to schedule, pull
   and unpack, plus `PLANNER_TIMEOUT_SECONDS` (300 s) to plan. 300 s alone
   would end healthy Jobs. A Job that has ended, or cannot be read, is not
   deleted.
4. Nothing is posted after a Stop, a pause, a manual move, a plan reject, an
   archive, a manual Copilot dispatch, a build start or a disabled delegation.
5. A Job that ends in any review pause, `injection_scan` included, drops the
   mark. No post, no assign, no "Press Start to retry" line.
6. `planning` and `started` from `/start` count as a delivered answer. An
   answer to `needs_input` is delivered once, the reason is cleared, and
   delegation goes on after the planning Job.
7. `approve_plan` says `delegated` only when the task was delegated. While it
   plans, `autoRestarted` is true (the portal would otherwise say the task did
   not start) and the message says that planning runs first. The response
   fields and `openapi.yaml` do not change.
8. Subprocess behaviour is unchanged, including its queued start. One
   addition applies to both backends: one poster per task at a time. The
   injection-scan gap of that backend is a follow-up (see the spec).

Limits, to keep in the docs: a portal death between the Job's terminal row and
the comment loses the post (**Start** retries); the claim and the post lock work
in one process only. A portal death between dispatch and the `startedAt` stamp
leaves no time limit; the Job's own deadline and the reaper still end it.

## Callers of the changed answers

Searched: web server, portal, both MCP servers, agent tools, CLI and scripts.
Other repositories were not searched.

| Answer | Caller | Reads | Change |
| --- | --- | --- | --- |
| `start_task` | `question_answers._start` / `_admit_delivery` | `status` | accepts `planning`, `started` |
| `start_task` | portal `startTask` (`api-adapter.ts`, `task-store.ts`) | success only | none |
| `start_task` | `mcp_stdio/router.py`, used by `mcp_remote/tools.py` | passes it on | none |
| `start_task` | agent tool `task_start` (`tools_pkg/tools/task_control.py`) | passes it on | none |
| `start_task` | `scripts/benchmark-provider.mjs`, `demo-capture-full.mjs` | nothing | none |
| `run_delegation` | `execution.start_task` | `status` | passes it on |
| `run_delegation` | `plan_approval.approve_plan` | `status`, `copilotAssigned` | step 5 |
| `run_delegation` | `auto_fix_service.start_auto_fix` | `status` | passes it on |
| `run_delegation` | `process_monitor` after spec creation, `continue_delegation` | nothing | none |
| `start_auto_fix` | `routes/auto_fix.py`; portal `startAutoFix` | passes on; ignored | none |
| `start_auto_fix` | `check_new_and_start_all` | copies it | none |
| `approve_plan` | `PlanReviewSection.tsx` | `delegated`, `copilotAssigned`, `autoRestarted` | none |
| `approve_plan` | `mcp_stdio/router.py`, used by `mcp_remote/tools.py` | passes it on | none |

Traps: never call a cluster or GitHub. `_on_kubejob_build_done` is called on
stubs in older tests, so `continue_delegation` is a module function that never
raises. `get_agent_service` is mocked in older tests, so defer only when
`_kubejob_backend_enabled() is True`. Do not touch `tests/helm`.

## Steps

1. `task_control.py`.
   - `write_control`: before `updatedAt`, when `updated_by == "web_user"`, pop
     `delegation`.
   - `record_planning_only`: return early only when the value is unchanged and
     there is no `delegation`. With one: a planning launch removes its
     `startedAt`, any other launch deletes it.
   - Add `start_planner_clock(spec_dir)`: stamp `startedAt` if there is a mark.
   - Add `record_delegation(spec_dir, issue_number)` (merge over an existing
     mark, so `startedAt` stays) and `claim_delegation(spec_dir)` (pop, write,
     return the dict or None; no write when there is none).
   - Check: `python -m pytest --asyncio-mode=auto tests/test_kubejob_delegation.py -k stepped_in`
   - red: `python -m pytest --asyncio-mode=auto tests/test_kubejob_delegation.py -k stepped_in`
2. `delegation_runner.py`.
   - `run_delegation(..., planned: bool = False)`, passed to `_delegate`. With
     `planned`, send no `planning` status and start no planner.
   - Move the planner start into
     `_plan_first(task_id, project_path, spec_id, issue_number) -> str | None`
     (None: post now; else the status to answer). On the kubejob backend it
     reads any pending mark, then `record_delegation`, then starts:
     - "already queued": keep the mark, answer `planning`. The Approve route
       has just popped the mark, so it must not depend on an earlier one; a
       queued full build drops it at launch.
     - "already running": keep and answer `planning` if there was a mark or
       `planningOnly` is set; else a full build runs: drop it, answer `started`.
     - any other error: drop the mark only if there was none before; re-raise.
     - success: answer `planning`, with `delegatedAt: None`, `commentPosted`,
       `commentSkippedAsDuplicate` and `copilotAssigned` False.
     The subprocess path is unchanged.
   - Before the duplicate check, `claim_delegation`, so a late Job end cannot
     post or assign again.
   - The duplicate check and the post run under one `asyncio.Lock` per task
     (`_post_locks`, a `WeakValueDictionary`). Nothing else is inside it, so it
     cannot wait on itself.
   - Add `planner_overdue(job_id)`, `drop_delegation(task_id)` (never raises)
     and `continue_delegation(job_id, active=None)`: return if
     `active` is given and holds `job_id` (`None` means unknown); claim; return if no mark or
     `delegation_issue(...) != mark["issue"]`;
     `workspace_fetch.maybe_fetch_plan`; `run_delegation(planned=True,
     provider=_provider_for(project_id))`. On any exception, log it and add
     "Delegation did not finish. Press Start to retry." to the task log.
   - Check: `python -m pytest --asyncio-mode=auto tests/test_kubejob_delegation.py -k "only_once or queued or newer_run or second_start or running_full_build or refused_start or already_there or failed_post or during_the_post"`
   - red: `python -m pytest --asyncio-mode=auto tests/test_kubejob_delegation.py -k only_once`
3. The ends of a Job.
   - `agent_kubejob.py`, review-pause branch of `_on_kubejob_build_done`:
     `drop_delegation(job_id)` as its first line, before any await. Any pause
     reason. No `continue_delegation` there.
   - `agent_kubejob.py`: `await continue_delegation(job_id, await
     self._active_job_ids())` at the full-build end of
     `_on_kubejob_build_done` (reached by a planner only
     when `planningOnly` is unreadable), in `_finish_planning_only_job` and in
     `_on_kubejob_build_failed`. After the queue drain and before the usage
     report, which can stall for minutes (#1633).
   - `agent_queue.py`, `_drain_queue_durable`: after a failed dispatch marks the
     row failed, `await continue_delegation(task_id)`.
   - `agent_service.py`, top of `stop_task`: `drop_delegation(task_id)`.
   - `routes/plan_approval.py`, `reject_plan`: `task_control.claim_delegation`.
   - `routes/projects.py`, `archive_tasks`: `drop_delegation(f"{project_id}:{spec_id}")` per task.
   - `routes/execution.py`, `dispatch_task_to_copilot`: `drop_delegation`
     after the checks, before the dispatch call.
   - Check: `python -m pytest --asyncio-mode=auto tests/test_kubejob_delegation.py -k "failed_job or stepped_in or reject_archive or unreadable_planning or cannot_start or planner_paused"`
   - red: `python -m pytest --asyncio-mode=auto tests/test_kubejob_delegation.py -k planner_paused`
4. Time limit.
   - `agent_kubejob.py`, `_start_build_unit`: after `_dispatch_build_job`
     returns, for `stop_after_planning`, call `start_planner_clock` inside
     `_best_effort`.
   - `delegation_runner.planner_overdue`: the limit is
     `_SWEEP_GRACE_SECONDS + PLANNER_TIMEOUT_SECONDS`.
   - `build_backend.py`: add `job_still_running(job_id, job_name, namespace)`.
     It reads the Job and is true only for `running` with this task as
     `job_owner`. An unreadable Job has no owner.
   - `reap_kubejob_builds`: call `_expire_delegated_planners` only when
     `reap_vanished_jobs` did not raise, after the reaped jobs are handled.
   - `_expire_delegated_planners`: for each active kubejob row, skip a row
     without `job_name` (pending), a row not `planner_overdue`, and a Job that
     is not `job_still_running`. Else cancel the log stream, reap the console,
     `delete_job`, `mark_terminal(job_id, "failed",
     error="planner timed out")`, `_on_kubejob_build_failed`. Errors are logged
     per row and retried on the next tick.
   - Check: `python -m pytest --asyncio-mode=auto tests/test_kubejob_delegation.py -k "time_limit or clock"`
   - red: `python -m pytest --asyncio-mode=auto tests/test_kubejob_delegation.py -k "time_limit or clock"`
5. Callers.
   - `routes/execution.py`: the delegation answer takes `result["status"]`.
   - `auto_fix_service.py`: `start_auto_fix` returns the outcome's status. The
     queue item stays `planning` until `mark_delegated`.
   - `question_answers.py`, `_admit_delivery`: `planning` and `started` finish
     the delivery, as `queued` and `delegated` do.
   - `routes/plan_approval.py`, `approve_plan`: `delegated` is
     `outcome["status"] == "delegated"`; else `auto_restarted` is true. Message:
     "Plan approved; planning runs first, then the task is delegated", or for
     `started` "Plan approved; a build is already running, not delegated yet".
   - `test_build_backend_503.py`: the stub service gets
     `_kubejob_backend_enabled` returning False.
     `test_backlog_ingestion_e2e.py`: the fake delegation returns `status`.
   - Check: `python -m pytest --asyncio-mode=auto tests/test_kubejob_delegation.py apps/web-server/tests/test_approve_delegated.py -k "answer_is_delivered or auto_fix or before_it_is"`
   - Check: `python -m pytest --asyncio-mode=auto tests/test_build_backend_503.py tests/test_backlog_ingestion_e2e.py`
   - red: `python -m pytest --asyncio-mode=auto tests/test_kubejob_delegation.py apps/web-server/tests/test_approve_delegated.py -k "answer_is_delivered or before_it_is"`
6. `docs/docs/concepts/delegation.md`: replace the "Known limit ... (#2422)"
   sentence with the new behaviour and its limit. `CHANGELOG.md`: one line under
   Unreleased, Fixed.
   - Check: `grep -c 2422 CHANGELOG.md`

## Tests

New `tests/test_kubejob_delegation.py` (37 cases), using `_kj` and `_rtc` from
`tests/test_agent_service_kubejob_backend.py`, the real launch point with a
faked dispatch, a fake provider and a fake Kubernetes client. Two new cases are
in `apps/web-server/tests/test_approve_delegated.py`. All 39 pass with the fix
and all 39 fail on the old code.

Each guard added by this revision was removed alone on a copy, and a test
failed every time: the pause drop, `planning`, `started`, the `delegated`
value, `auto_restarted`, both messages, the clock stamp, the clock reset, the
clean reaper pass, the pending-row skip, the fresh read, its `running` and
owner checks, the 600 s start grace and the post lock.

Also run the root and web-server tests that mention delegation, kubejob,
stop_task, task control, the queue, reject, archive or Copilot dispatch;
`ruff check` and `ruff format --check`; `ruff check --config standards/ruff.toml`
and `mypy --config-file standards/mypy.ini` on the changed files, old against
new, with no new finding per file (the `cq-ratchet` CI check);
`python scripts/gen_autonomy_matrix.py --check` (ok in the trial, no
regeneration).

## Rollback

Revert the commit. A leftover `delegation` key in a control file is ignored by
the old code; press **Start** on such a task.

## Done when

| Outcome | Proven by | When |
| --- | --- | --- |
| O1 posted only after the Job ends | `test_posts_only_when_the_job_ends_and_only_once`, `test_a_queued_start_waits_and_gets_no_time_limit`, `test_a_second_start_while_queued_keeps_the_delegation`, `test_an_answer_is_delivered_once_and_delegation_goes_on`, `test_approve_does_not_say_delegated_before_it_is` | pre-merge |
| O2 failed or overdue as a local planner | `test_a_failed_job_posts_like_a_failed_local_planner`, `test_a_queued_planner_that_cannot_start_still_posts`, `test_a_job_over_the_time_limit_is_ended_and_posted`, `test_the_time_limit_ends_only_a_job_seen_running`, `test_no_time_limit_after_a_failed_reaper_pass`, `test_the_clock_starts_when_the_job_is_dispatched` | pre-merge |
| O3 at most once | `test_posts_only_when_the_job_ends_and_only_once`, `test_a_newer_run_keeps_the_pending_delegation`, `test_a_plan_already_there_is_posted_once`, `test_a_start_during_the_post_does_not_post_twice` | pre-merge |
| O4 nothing after a person stepped in | `test_nothing_is_posted_after_a_person_stepped_in`, `test_reject_archive_and_manual_dispatch_drop_it`, `test_a_planner_paused_for_a_person_posts_nothing` | pre-merge |
| O5 survives a restart | `test_posts_only_when_the_job_ends_and_only_once` (only the disk mark is used) | pre-merge |

## Deviations

All from the two diff reviews:

- Step 4: `job_still_running` and `delete_job` are one call, `delete_running_job`. It deletes the Job
  with the uid it has just read, and the run is marked failed only when that delete worked. The log
  stream and the console are closed after it, so a newer run keeps its own.
- Step 2: instead of a lock around the duplicate check and the post, a second caller shares the
  running post (`_posting`), so the agent is not assigned twice either.
- Step 4: the time limit is asked again after the Job was read, so a run that started meanwhile
  is left alone.
- Step 2: a Start during a running post waits for it before it looks for a plan, so it starts no
  second planner.
- Step 2: when the task was paused meanwhile, the task log names the pause.

## Evidence

- 1 red: `python -m pytest --asyncio-mode=auto tests/test_kubejob_delegation.py` on dev → 37 failed
- 1: `python -m pytest --asyncio-mode=auto tests/test_kubejob_delegation.py tests/test_build_backend_503.py tests/test_backlog_ingestion_e2e.py` → 52 passed
- 2 red: `python -m pytest --asyncio-mode=auto tests/test_kubejob_delegation.py` on dev → 37 failed
- 2: tests/test_kubejob_delegation.py
- 3 red: `python -m pytest --asyncio-mode=auto tests/test_kubejob_delegation.py` on dev → 37 failed
- 3: tests/test_kubejob_delegation.py
- 4 red: `python -m pytest --asyncio-mode=auto tests/test_kubejob_delegation.py` on dev → 37 failed
- 4: tests/test_kubejob_delegation.py
- 5 red: `python -m pytest --asyncio-mode=auto tests/test_approve_delegated.py` in apps/web-server on dev → 2 failed, 47 passed
- 5: `python -m pytest --asyncio-mode=auto tests` in apps/web-server, in three parts → 2587 passed, 1 skipped; 7 failed and 2 errors, all timeouts on a loaded machine, and their files pass alone (111 passed)
- 6: docs/docs/concepts/delegation.md
- O1: tests/test_kubejob_delegation.py
- O2: tests/test_kubejob_delegation.py
- O3: tests/test_kubejob_delegation.py
- O4: tests/test_kubejob_delegation.py

## Review triage

- agy-plan r1: 8 findings
- agy-plan r1 F1 [blocker] high apps/web-server/server/services/agent_kubejob.py:77,473-501 & apps/web-server/server/services/question_guards.py:21-25: Calling `continue_delegation` in the review-p => fixed (2c9b915a8b)
- agy-plan r1 F2 [blocker] high apps/web-server/server/services/question_answers.py:552-563: Missing caller update and missing `files:` entry. When a human answers a `needs_input` question on a del => fixed (2c9b915a8b)
- agy-plan r1 F3 medium apps/web-server/server/routes/plan_approval.py:254-282: `approve_plan` calls `run_delegation(...)` and unconditionally sets `delegated = True` and returns `"messag => fixed (2c9b915a8b)
- agy-plan r1 F4 medium apps/web-server/server/services/agent_kubejob.py:732-735,1112-1120 & apps/web-server/server/services/job_state_store.py:428-430,478-485: `_expire_delegated_planner => fixed (2c9b915a8b)
- agy-plan r1 F5 medium apps/web-server/server/services/agent_kubejob.py:515-541 & apps/web-server/server/services/delegation_runner.py:183,248-286: Single-process double-post / double-as => fixed (2c9b915a8b)
- agy-plan r1 F6 low apps/web-server/server/routes/projects.py:1966-1977: `archive_tasks` accepts bare `spec_id` strings (without `project_id:`) in `request.taskIds`. Plan Step 3 says to  => fixed (2c9b915a8b)
- agy-plan r1 F7 low apps/web-server/server/routes/execution.py:1003-1007 & apps/web-server/server/services/agent_kubejob.py:1249-1267: `POST /api/tasks/{task_id}/stop` checks `is_running => fixed (2c9b915a8b)
- agy-plan r1 F8 low plan/2026-12-23-2422-delegation-waits-for-planning-job.md:88-97,120,162: Three small spec/plan details to tighten before implementation: (1) `Done when` for O2 omits  => fixed (2c9b915a8b)
- agy-plan r2: 2 findings
- agy-plan r2 F1 low plan/2026-12-23-2422-delegation-waits-for-planning-job.md:155 & apps/web-server/server/routes/projects.py:1954-1988: Step 3 still says "`routes/projects.py`, `archive => fixed (54b6d96f9e)
- agy-plan r2 F2 low plan/2026-12-23-2422-delegation-waits-for-planning-job.md:134-137 & apps/web-server/server/services/agent_kubejob.py:552-553: Step 2 still writes `continue_delegation => fixed (54b6d96f9e)
- agy-diff r1: 4 findings
- agy-diff r1 F1 medium [agent_kubejob.py:1158-1187] & [build_backend.py:1762-1818]: `_expire_delegated_planners` can delete a Job and fail a durable row owned by a newer run. `job_still_ => fixed (8b97219a0a)
- agy-diff r1 F2 medium [delegation_runner.py:371-416] & [test_kubejob_delegation.py:546-569]: A concurrent Start during a Job-end post assigns Copilot (and runs `mark_delegated` and even => fixed (8b97219a0a)
- agy-diff r1 F3 low [delegation_runner.py:258-286]: `_plan_first` writes `delegation: {issue}` to `task_control.json` before awaiting `start_task_execution`. If a full build (`planningOn => rejected: the window is one admission check, and the person has just asked to delegate this very task
- agy-diff r1 F4 low [delegation_runner.py:172-218]: When a task is paused in `task_control.json` by something other than `web_user` or `_kubejob_review_reason`, `continue_delegation` cal => fixed (8b97219a0a)
- agy-diff r2: 2 findings
- agy-diff r2 F1 medium apps/web-server/server/services/build_backend.py:1817-1829 & apps/web-server/server/services/agent_kubejob.py:1170-1181: `_expire_delegated_planners` can still end => fixed (f4fa206184)
- agy-diff r2 F2 low apps/web-server/server/services/delegation_runner.py:342-377 & apps/web-server/server/services/auto_fix_service.py:165-171: A concurrent Start during `_post_and_assig => fixed (f4fa206184)
