---
status: approved
issue: 2472
intent: intent/2026-12-24-2472-queued-second-worker.md
---

# Spec: no second worker on a queued task (#2472)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

Two calls to `keeps_queued_place(task_id, "in_progress", service)` (#2442). It
only reads the queue for this status, and raises 503 if it cannot.

- `start_auto_fix`: for a reused spec only, before the queue item and both
  branches. True: return `{"specId", "taskId", "status": "queued"}`. No
  Auto-Fix queue write, no event. A new spec cannot be queued.
- `apply_task_correction`: when `confirm` is true, before any write. True: 409
  "The task waits in the build queue; nothing was changed. ...". The MCP tool
  calls this route.

## Every path that hands a task to an outside agent or starts it again

| Path | On a queued task |
|---|---|
| Auto-Fix, delegation on | Before: hands to Copilot and stays queued. **Now keeps its place.** |
| Auto-Fix, delegation off | Before: 404 error, stays queued. **Now keeps its place.** |
| Apply-correction, route and MCP (the TFactory hand-back) | Before: fixer starts, stays queued. **Now refuses (409).** |
| From-issue | Cannot meet one: an existing spec is returned, nothing starts. |
| From-plan, create, create-and-run | Cannot meet one: always a new spec. |
| Handoff to TFactory | Verification only. Does not read or change the queue. A hand-back from it is refused (409) while the task is queued. |
| Dispatch to Copilot | Leaves the queue (#2442). |
| Start, also with delegation | Keeps its place (#2442). |
| Recover | Leaves the queue, or keeps its place for a restart (#2442). |
| Approve plan | Keeps its place (#2442). |
| Reject, merge, status edits | Leaves the queue (#2442). |
| Stop, delete, archive | Leaves the queue (#2434). |
| Monitor restarts, delegation continuation | Follow the unit that just ran. A second entry is refused; a delegation whose task was started as a build posts nothing. |

## Alternatives rejected

- Auto-Fix dequeues and delegates: a re-run would silently drop a build.
- Apply-correction dequeues and runs the fixer: the queued build is lost, also
  when the hand-back is then rejected as stale.
- Let apply-correction wait for the build: needs a new queue kind.
- Write the fix request without starting the fixer, for the queued build's QA
  loop to read: not verified that a queued build reaches that loop or keeps
  the file. The owner may ask for it.

## Risks

- A refused TFactory hand-back is lost until a person sends it again.
  TFactory (`agents/handback/send.py`, read at 28186903) sends once, records
  the error and does not retry. By hand:
  `python -m agents.handback <spec> --send`. Follow-up to file in TFactory:
  retry a hand-back that got 409.
- A restart queued between the check and the fixer start is not caught. Same
  window as in #2442.
- With the job store down, both paths answer 503 for an existing task.
- Not in scope, read from the code: apply-correction has no running check, so
  the fixer can run next to a running build. The automatic pre-merge fixer in
  `completion_orchestration` calls `apply_correction` directly, not the route.
  Auto-Fix with delegation has no running check either.
- Not in scope (named in #2442): from-issue and from-plan send an `in_progress`
  live event when their start parks at the cap. Disk says `queued`. It does not
  create a second worker.

## Verification

`tests/test_queued_second_worker.py`, in memory and with a SQLite job store:

- O1: `test_auto_fix_on_a_queued_task_keeps_its_place`, delegation on and off.
- O2: `test_apply_correction_on_a_queued_task_is_refused`, preview included.

Both end by freeing the slot: the task starts exactly once.

`test_unreadable_queue_blocks_only_an_existing_task`: an existing spec answers
503; a new spec does not read the queue first.

Three web-server test files call the apply-correction route with the real
agent service. They now stub the queue check, so they read no queue store.
