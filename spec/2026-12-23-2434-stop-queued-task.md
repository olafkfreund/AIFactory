---
status: approved
issue: 2434
intent: intent/2026-12-23-2434-stop-queued-task.md
---

# Spec: Stop works on a task that waits in the queue

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- `QueueMixin` (`services/agent_queue.py`) gets two methods.
  `is_queued_anywhere` reads the in-memory queue under `_admission_lock`, so a
  drain that is mid-spawn finishes first, then the store row. A store read
  failure reads as queued, so the request fails in `stop_task` instead of
  answering 404.
  `remove_queued` removes the store row and the memory entry, and moves a
  `queued` control status back to `backlog`. A store failure raises. The label
  cleanup is best-effort: any error there is logged and the removal still
  counts. It does registry and disk I/O, so it runs in `asyncio.to_thread`, off
  the event loop.
- The stop route asks `is_queued_anywhere` first, then `is_running_anywhere`
  (a task only moves from queued to running), and keeps 404 when both are false.
- `stop_task` calls `remove_queued`, then checks `running_tasks` again. A task
  the drain started while we waited is stopped like any running one.
- `JobStateStore.remove_queued` becomes one `DELETE ... WHERE
  lifecycle_state = 'queued'`. Today it reads, then deletes by key: a drain that
  promotes the row in between gets its `running` row deleted and Stop reports
  success while the build starts.
- Delete and archive call `remove_queued` first, then `is_running_anywhere`. A
  drain may have promoted the task in between: the store row then reads
  `running` while its worker reference is still pending, so the check sees it.
  Delete answers 409 "Task is running; stop it first". Archive lists the task in
  `errors`. Nothing is deleted or archived. Today neither route checks for a
  running build, so this refuses every running task, not only a promoted one.
- If `remove_queued` raises, delete answers 503 and archive lists the task in
  `errors`. Archive answers 503 when nothing was archived and the queue could
  not be read for a task. A mixed result keeps its shape, with `errors`.
- Project removal (`DELETE /api/projects/{id}`) counts queued tasks (new
  `queued_task_ids`: memory and store) together with running ones and answers
  409. A store failure answers 503. Without this the queued task starts after
  the project is gone, and Stop answers 404 "Project not found".

A running build that stop cannot reach (another replica's subprocess, or a
dispatch in progress) keeps today's answer, 500 "Failed to stop task".

## Alternatives rejected

- Make `is_running_anywhere` true for queued tasks: recover and plan approval
  would refuse queued tasks.
- Call `stop_task` with no pre-check: the route could not tell 404 from a
  failed stop.
- Dequeue inside each caller of the route: the MCP proxy and CFactory already
  share the route, so one fix there covers them.

- Project removal dequeues by itself: it would change tasks on a request that
  may still be refused. 409 matches what running tasks get.

## Risks

- A status edit (`PATCH /api/tasks/{id}/status`) of a queued card does not
  dequeue it. Out of scope; follow-up issue #2442.
- A task queued between the project removal check and the archive is missed,
  as a task started in that gap already is.

- A task started after delete or archive made its running check is not caught,
  and such a start can also race the label cleanup.
- A stale `running` row now blocks delete and archive until the reaper closes it.
- Stop, delete and archive now wait for a drain that holds the admission lock
  (one spawn).
- A stop that lands between the in-memory enqueue and the `queued` status write
  can leave the label `queued` on a task that will not start. Not handled.
- The Postgres behaviour of the conditional delete against `drain` (a blocked
  delete rechecks its WHERE) is not covered by a test; tests use SQLite.

## Verification

- O1: `tests/test_stop_queued_task.py::test_stop_removes_a_queued_task`
- O2: the drain race, promoted row and unreadable store tests in the same file
- O3: `tests/test_is_running_anywhere.py::test_route_stop_404_without_row`
- O4: the delete, archive and label cleanup tests in
  `tests/test_stop_queued_task.py`
- O5: the `test_remove_project_*` tests in the same file
