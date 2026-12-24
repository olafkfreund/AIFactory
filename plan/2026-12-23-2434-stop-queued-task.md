---
status: approved
issue: 2434
spec: spec/2026-12-23-2434-stop-queued-task.md
tiers:
  1: "heavy — concurrency between Stop and the queue drain"
  2: "heavy — delete and archive race the queue drain"
  3: "light — changelog, guides and tool descriptions"
reviewers:
  - agy   # plan review
  - agy   # diff review
files:
  - intent/2026-12-23-2434-stop-queued-task.md
  - spec/2026-12-23-2434-stop-queued-task.md
  - plan/2026-12-23-2434-stop-queued-task.md
  - apps/web-server/server/services/agent_queue.py
  - apps/web-server/server/services/agent_service.py
  - apps/web-server/server/services/job_state_store.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/routes/tasks.py
  - apps/web-server/server/routes/projects.py
  - apps/web-server/server/mcp_remote/tools.py   # tool description
  - apps/backend/agents/tools_pkg/tools/task_control.py   # tool description
  - tests/test_stop_queued_task.py
  - tests/audit/test_task_action_audit.py   # fake service
  - tests/test_agent_service_kubejob_backend.py   # fake store and service
  - apps/web-server/tests/test_projects_registry_api.py   # fake service
  - apps/web-server/tests/test_project_repositories_api.py   # fake service
  - tests/test_intake_poller_service.py   # fake service
  - tests/test_kubejob_delegation.py   # archived build is over
  - guides/CLAUDE_CODE_MCP_TOOLS.md
  - guides/REMOTE_MCP_SERVER.md
  - CHANGELOG.md
dependencies: []
---

# Plan: Stop works on a task that waits in the queue (#2434)

`POST /api/tasks/{id}/stop` answers 404 for a queued task, because
`is_running_anywhere` is false for it, so `stop_task`'s dequeue code is never
reached. The fix asks "queued?" as well, makes the dequeue safe against the
drain, dequeues on delete and archive (and refuses them for a running task), and
refuses project removal while a task is queued. `is_running_anywhere` does not
change. No new dependency, setting or table. Decisions below were decided by the
manager on the owner's pre-approval of 2026-12-23. All paths under `server/` are
in `apps/web-server/`.

A status edit of a queued card does not dequeue it. That is not in this plan; it
is follow-up issue #2442.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Stop dequeues a queued task, it shows `backlog` and never starts | `test_stop_removes_a_queued_task` (memory and durable) | pre-merge |
| O2 No false success | drain race, both promoted row tests (`..._between_read_and_delete_is_kept` pins the one-statement delete), unreadable store test | pre-merge |
| O3 Unknown task still 404 | `tests/test_is_running_anywhere.py::test_route_stop_404_without_row` | pre-merge |
| O4 Delete and archive dequeue, and refuse a running task | delete, archive and label cleanup tests | pre-merge |
| O5 Project removal refused | `test_remove_project_*` | pre-merge |

## Steps

1. Queue service and store. First add `tests/test_stop_queued_task.py` and see
   it fail.
   - `server/services/agent_queue.py`: import `deque`,
     `asyncio` and
     `server.project_registry.load_projects`. Add to `QueueMixin`, before
     `_drain_queue` (line 68):
     `async is_queued_anywhere(task_id) -> bool`: under `self._admission_lock`
     return True if `_task_queue` holds it; then False without a store; else
     the store row's `lifecycle_state == "queued"`; on a read exception log a
     warning and return True.
     `async remove_queued(task_id) -> bool`: `removed` from
     `self._store().remove_queued` when the store is enabled (let it raise),
     then filter `_task_queue` under the lock. If removed, log it and call the
     new module function with
     `await asyncio.to_thread(_unmark_task_queued, task_id)`: it blocks on the
     registry and on fsync, so it must not run on the event loop.
     `async queued_task_ids() -> set[str]`: the memory queue (under the lock)
     plus `store.get_queued_job_ids()`; a store failure raises.
   - `_unmark_task_queued`: split `project:spec`, find the project in
     `load_projects()`, `spec_dir_for(path, spec)` (it applies the path barrier
     itself); only if the control status is `queued`, write `backlog`. Catch `Exception` around
     all of it, `load_projects()` included, and log: the task is already out of
     the queue.
   - `server/services/agent_service.py` `stop_task` (line 1501): replace the
     durable and in-memory dequeue blocks (lines 1508-1537) with one
     `if await self.remove_queued(task_id): return True` inside a try that logs
     a warning on failure. Then a second `if task_id not in self.running_tasks:`
     guards the kubejob branch and the `return False`, so a task the drain
     started while we waited on the lock falls through to the kill path. Keep
     `drop_delegation` first. Update the docstring.
   - `server/services/job_state_store.py` `remove_queued` (line 566): one
     `delete(JobState).where(job_id == ..., lifecycle_state == "queued")
     .returning(JobState.job_id)`; return `deleted.first() is not None`. Import
     `delete` from sqlalchemy.
   red: `python -m pytest tests/test_stop_queued_task.py` on the old code → 20 failed.
   → verify by `pytest tests/test_stop_queued_task.py tests/test_agent_queue_mixin.py tests/test_agent_service_durable_admission.py apps/web-server/tests/test_agent_service_admission.py`
   Deps: none
   Traps: take `_admission_lock` only around the memory queue; it is not reentrant.
   Skills: none
2. Callers.
   - `server/routes/execution.py` `stop_task` (line 1082): 404 only when
     `not (await is_queued_anywhere(id) or await is_running_anywhere(id))`, in
     that order. Update the docstring. The MCP proxy
     (`mcp_stdio/router.py`) and CFactory call this route and need no change.
   - `server/routes/tasks.py` `delete_task` (before the `rmtree`): local import
     of `get_agent_service`, `await service.remove_queued(id)`, where `id` is
     `f"{project_id}:{spec_id}"`; any exception becomes 503 "Could not check the
     build queue; the task was not deleted". Then
     `if await service.is_running_anywhere(id)`: 409 "Task is running; stop it
     first". Dequeue first, check second: the other order misses a drain that
     promotes the task in between.
   - `server/routes/projects.py` `archive_tasks`: local import beside
     `drop_delegation`; before the plan is read, call `remove_queued`; on an
     exception log with `logger.warning(exc_info=True)`, append
     `"Task <spec>: could not check the build queue"` to `errors`, set a flag
     `unreadable` and `continue`. Then `is_running_anywhere`: if true append
     `"Task <spec> is running; stop it first"` and `continue`. When nothing was
     archived and there are errors, answer 503 if `unreadable`, else 400 as
     today.
   - `server/routes/projects.py` `remove_project`: read `queued_task_ids()`
     first (503 "Could not check the build queue; the project was not removed"
     on an exception), union with `get_running_task_ids()` without mutating
     either, and answer 409 "... running or queued task(s); stop them first".
   - The fake services in `test_projects_registry_api.py`,
     `test_project_repositories_api.py` and `test_intake_poller_service.py` get
     `queued_task_ids` as an `AsyncMock` returning an empty set.
   - `tests/audit/test_task_action_audit.py`: the fake service gets
     `is_queued_anywhere` returning False.
   - `tests/test_agent_service_kubejob_backend.py`: `_KjStore` gets
     `remove_queued` returning False; `_kj` (built with `__new__`) sets
     `_admission_lock` and `_task_queue`; import `asyncio` and `deque`.
     `tests/test_kubejob_delegation.py` uses these and fails without this. Its
     archive case also sets `is_running_anywhere` to False: the build is over.
   red: `python -m pytest tests/test_stop_queued_task.py -k just_promoted` on the old code → 2 failed.
   → verify by the commands under Tests
   Deps: 1
   Traps: keep the `safe_spec_component` barrier before building the job id. A
   running task can no longer be deleted or archived; that is intended.
   Skills: none
3. Documentation.
   - `CHANGELOG.md`, `[Unreleased]` / `### Fixed`, first bullet: Stop works on a
     queued task (leaves the queue, `backlog`, never starts; REST and MCP
     answered 404 before); delete and archive dequeue too, are refused when
     the queue cannot be read (503) and are refused for a running task; a project with a queued task cannot be removed
     (#2434).
   - `guides/CLAUDE_CODE_MCP_TOOLS.md` line 132, `guides/REMOTE_MCP_SERVER.md`
     line 114, `server/mcp_remote/tools.py` line 253 and
     `apps/backend/agents/tools_pkg/tools/task_control.py` line 447: say "running
     or queued".
   → verify by `git diff --stat`
   Deps: 1, 2
   Traps: no committed OpenAPI file to update.
   Skills: none

## Post-merge

1. None beyond the next normal release.

## Tests

- `python -m pytest tests/test_stop_queued_task.py`: 18 pass; all 18 fail
  before the fix.
- `python -m pytest` on the related files, all pass: every test file under
  `tests/` and `apps/web-server/tests/` that names `stop_task`, `remove_queued`,
  `_task_queue`, `_drain_queue`, `QueueMixin`, `JobStateStore`,
  `job_state_store`, `delete_task`, `archive_tasks`, `remove_project`,
  `routes.projects`, `is_running_anywhere`, `tasks/archive` or a delete of
  `/api/tasks` (57 files: 1438 passed, 3 skipped on the trial copy).
- `ruff check apps` and `ruff format --check apps tests`.
- The CI gate `.github/workflows/cq-ratchet.yml`: ruff with
  `standards/ruff.toml` and mypy `--strict` with `standards/mypy.ini` on the
  changed Python files must add no finding over the base.

## Rollback

Revert the commit. No data or schema changes.

## Deviations

After the code review:

- `queued_task_ids` is named `admitted_task_ids` and also reads the running rows
  of the store. A task that another replica just started now blocks the removal
  of its project too.
- `apps/web-server/tests/test_project_tenant_check.py` gets a fake service: it
  deletes a project and has no build queue. `tests/audit/test_task_action_audit.py`
  gets one for its delete test. CI showed both.
- `apps/web-server/openapi.yaml` is regenerated: the stop route's text changed.
- Two tests more: that case, and a stop that waits for a drain in the middle of
  a start.

## Evidence

- 1 red: `pytest tests/test_stop_queued_task.py` with the code of dev → 20 failed
- 1: 9a4af327b6
- 1: `pytest tests/test_stop_queued_task.py` → 20 passed
- 2 red: `pytest tests/test_stop_queued_task.py` with the code of dev → 20 failed
- 2: 9a4af327b6
- 2: `pytest` on the 20 related files of apps/web-server → 708 passed
- 2: `pytest` on the 24 related root test files and test_is_running_anywhere.py → 608 passed
- 3: guides/REMOTE_MCP_SERVER.md
- 3: guides/CLAUDE_CODE_MCP_TOOLS.md
- O1: `pytest tests/test_stop_queued_task.py` → 20 passed
- O2: `pytest tests/test_stop_queued_task.py` → 20 passed
- O3: `pytest tests/test_is_running_anywhere.py` → passed, in the 608 above
- O4: `pytest tests/test_stop_queued_task.py tests/test_kubejob_delegation.py` → passed, in the runs above
- O5: `pytest tests/test_stop_queued_task.py` → 20 passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 medium plan/2026-12-23-2434-stop-queued-task.md:56-77: `_unmark_task_queued` is called synchronously from `async def remove_queued` and calls `server.project_registry.loa => fixed (20534396ea)
- agy-plan r1 F2 medium plan/2026-12-23-2434-stop-queued-task.md:94-103: A queued task can still start after `delete_task` (204) or `archive_tasks` (200) answers success. Both routes call => fixed (20534396ea)
- agy-plan r1 F3 low plan/2026-12-23-2434-stop-queued-task.md:98-103: When `remove_queued` raises on a store outage in `archive_tasks`, appending to `errors` and falling through to `apps/ => fixed (20534396ea)
- agy-plan r1 F4 low plan/2026-12-23-2434-stop-queued-task.md:56-75: Importing `safe_spec_component` in `agent_queue.py` to call `spec_dir_for(path, safe_spec_component(spec))` is redunda => fixed (20534396ea)
- agy-plan r2: 0 findings
- agy-diff r1: 2 findings
- agy-diff r1 F1 medium apps/web-server/server/routes/projects.py:1050-1065: In durable mode (`_store_enabled=True`), `remove_project` still races `_drain_queue_durable` and can archive a => fixed (121c00bfaa)
- agy-diff r1 F2 low tests/test_stop_queued_task.py:120-134: `test_stop_while_the_drain_is_starting_it_stops_the_build` does not exercise the second `if task_id not in self.running_tasks: => fixed (121c00bfaa)
