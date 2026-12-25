---
status: approved
issue: 2476
intent: intent/2026-12-23-2476-queued-start-status.md
---

# Spec: a queued build says on its card whether it started (#2476)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

Store `queued` before any drain can see the parked build. Then nothing has to
be checked or repaired afterwards.

- Memory queue: `start_task_execution` writes `queued` under the admission
  lock, before it appends the entry. Unreadable control parks nothing.
- Durable queue: `JobStateStore.admit` takes `on_park`. It runs for a queued
  row inside the admission transaction, before the commit. No drain or stop on
  any replica can see an uncommitted row. If `on_park` raises, the admission
  rolls back. It runs in a thread, so slow storage does not stop the server.
- A card that cannot be written parks nothing, on both queues: Start fails
  instead of leaving a parked build that reads In Progress.
- After the commit, `_mark_task_queued` announces what the card reads now,
  with its `reviewReason`. A drain may already have changed it. It writes
  nothing.

`apps/web-server/server/services/agent_queue.py`, the drains:

- After a successful start: replace a stored `queued` with `in_progress` and
  announce `in_progress`.
- After a failed start: replace `queued` or `in_progress` with
  `human_review`, review reason `errors` and a fixed sentence, and announce it
  with the existing `task:status` event. No exception text. A task in
  `running_tasks` is left alone.
- A delegated planner, or a spec that `coder_allowed` refuses (#2474), goes to
  `backlog` instead. Its durable row is marked `stuck`, not `failed`. `stuck`
  is already a terminal state, and the board overlay does not map it, so a
  reload keeps Backlog. `continue_delegation` then runs as before.

`apps/web-server/server/routes/execution.py`, Recover with auto-restart: when
the restart is parked, the answer and the event carry the stored status and its
`reviewReason`.

`apps/frontend-web/src/stores/task-store.ts`: one helper, `watchStatus`, used
by `startTask` and `recoverStuckTask`. It listens to `task:status` while the
request is in flight. The answer `queued` is not applied if a different status
for this task arrived meanwhile. Other answers are applied as before.

No lock change, no new start path, no new event type, no API shape change.

## Alternatives rejected

Decided by the manager on the owner's pre-approval of 2026-12-23.

- Mark after admission and look again (the first draft). A stop, pause or
  finish between admission and the mark is overwritten with `queued`.
- Check the row's identity before writing `queued`. The check and the write are
  not atomic against a drain on another replica, so it still needs a look-again.
- Write `queued` before `admit` and undo it when a slot is granted or the call
  is refused. A refused duplicate start would overwrite a running build.
- A special case in the board overlay for Backlog cards. The row state says it
  with less code.
- A new `task:start_failed` event, or `task:error` (the page only logs it).
- A sequence number on status events. Much larger for the same result.

## Risks

Each of these heals on the next status event or reload, or is unchanged.

- `_mark_task_queued` reads the card and then publishes. A drain on another
  replica can write and publish in between, and the page may get `queued`
  last. It shows Queued until then.
- Between `mark_terminal` and the failure write, another replica could admit a
  new Start of the same task, and the failure could be written over its
  `queued`. The write follows the commit directly. The gap is not closed.
- If the admission commit fails after `on_park`, the card keeps a stored
  `queued` with no queue row. The board takes the Queued badge from the queue
  (#2448), so it shows Backlog; a stored detail of an earlier failure is gone.
- Two ways to start one task twice exist on dev and are not changed here:
  AIFactory#2484.
- `on_park` writes a small file while the admission lock of the database is
  held.
- A planner or TFactory row that failed to start now reads `stuck`, so a count
  of `failed` rows does not include it.
- The control file is read and then written without a lock across replicas, as
  other writers of this file do.
- A failed card may be started again with Start. That is wanted.
- The sentence under the header appears once the task list is read again.
- With the Kubernetes backend, Recover still answers `queued` for a Job it
  dispatched: it takes the stored status only when that changed since Recover
  wrote it, and a dispatched Job changes nothing. The from-issue routes still announce `in_progress` for a parked
  build. Both unchanged.
- The page guard covers the tab that sent the request.

## Verification

Server tests are in `apps/web-server/tests/test_queue_start_status.py`
(21 tests), page tests in
`apps/frontend-web/src/stores/task-store.queued.test.ts` (7 tests). The plan
names them per outcome.

`tests/test_status_edit_queued.py`: two tests of a refused Recover now expect
the drain's own `in_progress`. `test_unreadable_control.py`: the durable mock
runs `on_park` instead of expecting `remove_queued`.
