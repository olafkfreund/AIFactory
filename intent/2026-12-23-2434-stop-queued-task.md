---
status: approved
issue: 2434
author: olafkfreund
---

# Intent: Stop works on a task that waits in the queue

## Problem

A task parked in the build queue cannot be stopped. `POST /api/tasks/{id}/stop`
asks `is_running_anywhere`, which is true only for a build in this process or a
job-state row in `running`. A queued task is neither, so the route answers 404
"Task is not running" and the task starts later. `AgentService.stop_task` can
already dequeue, but the route never reaches it. The MCP stop tools and CFactory's
stage stop use the same route. Delete and archive do not dequeue either, and
removing (archiving) a project refuses running tasks only.

## Proposed outcome

- **O1.** Stop on a queued task answers success, removes it from the queue (in
  memory or in the durable store, from any replica), shows it in `backlog`, and
  it never starts by itself.
- **O2.** Stop never claims a stop that did not happen, also when the queue
  starts the task at the same moment or the store cannot be read.
- **O3.** A task that is neither queued nor running still answers 404.
- **O4.** Deleting or archiving a queued task also takes it out of the queue. A
  task that is running by then is refused, and nothing is deleted or archived.
- **O5.** A project with a queued task cannot be removed, as with a running one.

## Affected users and systems

People and agents who stop tasks (web UI, REST, MCP, CFactory). AIFactory
web-server only.

## Constraints

- The meaning of `is_running_anywhere` does not change: recover and plan
  approval use it.
- No new dependency, setting, table or service.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- A stopped queued task goes to `backlog`, not to "failed": nothing ran.
- Delete and archive are part of this change.
- Project removal answers 409 for a queued task; it does not dequeue by itself.
- Moving a queued card to another column is not: it is a status edit, not a stop.
  The card still starts later. That is follow-up issue #2442.
- The web UI gets no new button for queued tasks in this change.
