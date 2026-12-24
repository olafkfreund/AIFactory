---
status: approved
issue: 2448
tiers:
  1: "standard — a read-only queue flag on the task payload, with regression tests"
  2: "standard — card, dialog and store, with regression tests"
  3: "light — changelog and lifecycle guide"
reviewers:
  - agy   # plan review
  - agy   # diff review
files:
  - plan/2026-12-24-2448-queued-task-stop.md
  - apps/web-server/server/routes/task_models.py
  - apps/web-server/server/routes/task_service.py
  - apps/web-server/server/services/agent_queue.py
  - apps/web-server/openapi.yaml
  - apps/web-server/openapi-optin.yaml
  - tests/test_task_queued_flag.py
  - apps/web-server/tests/test_overlay_durable_status.py
  - apps/frontend-web/src/shared/types/task.ts
  - apps/frontend-web/src/stores/task-store.ts
  - apps/frontend-web/src/components/TaskCard.tsx
  - apps/frontend-web/src/components/task-detail/TaskDetailModal.tsx
  - apps/frontend-web/src/components/MissionControl.tsx
  - apps/frontend-web/src/components/TaskCard.queued.test.tsx
  - docs/docs/task-lifecycle.md
  - CHANGELOG.md
dependencies: []
---

# Plan: the web UI shows a queued task and can stop it (#2448)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

The browser cannot tell that a task waits in the build queue.

- Task reads map `queued` to `backlog` (`map_backend_status_to_frontend`). The
  payload has no other queue field. The card offers Start, not Stop.
- The live event `task:status` sends the raw `queued`. No column has that name,
  so the card leaves the board until a reload.

`POST /api/tasks/{id}/stop` already works on a queued task (#2434).

## Proposed outcome

- **O1.** Task reads carry `queued: true` while the build waits in the queue,
  from the queue itself, on both queue stores.
- **O2.** The card, the detail dialog and Mission Control show "Queued" and offer Stop, not
  Start. No new column.
- **O3.** After Stop the card stays in Backlog, loses "Queued" and offers Start.
- **O4.** A task queued while the page is open, or parked by Start, stays in
  Backlog with "Queued", without a reload.
- **O5.** A queued retry shows nothing of the last run. It is not in the Failed
  list, Code or QA.
- **O6.** A task that is not in Backlog is never `queued`.

## Design

- New field `queued` (boolean, default false) on the task payload. It is read
  from the queue: the in-memory deque, plus the queued store rows when the
  durable store is on. One store query for a whole list. A failed read logs a
  warning and leaves `false`; the list still loads.
- The control status `queued` was rejected as the signal: a queue drain can
  start a build and leave that status in place.
Decided by the manager on the owner's pre-approval of 2026-12-23:

- The flag is set inside `overlay_durable_status`, which all three task reads
  already call (`/api/tasks`, `/api/tasks/{id}`, `/api/projects/{id}/tasks`).
  Other responses keep the default `false`.
- The queue is read after the durable status. Only a task still in `backlog`
  can be `queued`. A list with no Backlog task reads no queue.
- One queue read for a whole list. A failed read logs one warning.
- A queued task carries no `executionProgress` (`task_to_dict`). This is the
  rule `GET /{task_id}/status` already has. No view gets its own guard.
- The durable status loop is not skipped when the queue read fails. It was
  there before this change.
- The store turns a `queued` status event into `backlog` plus `queued: true`.
  Any other status event clears the flag. Progress events on a queued card are
  ignored: a queued task runs nothing, so they are late events of its last run,
  and they carry nothing that tells the two runs apart.
- So both queue drains now send `task:status in_progress` when they have started
  a build. The Kubernetes path already did; a second event changes nothing.
- A `queued` status event also drops the old `reviewReason`. Without this, a
  retry after `errors` stays in the Failed list until a reload.
- Plan subtasks from the last run do not move a queued card.
- `startTask` reads the answer `status: "queued"` and marks the card queued. It
  does not depend on the live event.
- Existing labels only: `tasks:agentInbox.queued` (en, fr, pt-BR),
  `actions.stop` on the card, "Stop Task" in the dialog. The visible button
  text is its accessible name.
- Mission Control, opened from the dialog, has its own Start/Stop. It gets the
  same queued branch and badge, with its "Stop" label.
- A refused or failed move, Stop or Start puts the flag back. A failed Start of
  a queued task does not write `backlog`, which would take it out of the queue.
- A move of a queued card to In Progress is accepted by the server, which keeps
  the task queued. The card stays in Backlog with "Queued". If the server
  answers `in_progress`, the flag was stale and the card moves.
- Known limit: a queued build that fails to start is dropped with a log line
  only, as before (#2476).
- Known limit: if the server cannot write the `queued` control status when it
  parks a task, a reload shows the old column and no "Queued".
- `TaskActions.tsx`, named in the issue, is exported but not rendered anywhere.
  It is not changed.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 payload flag, model and dict | `test_queued_task_says_so_until_stopped` (memory and durable) | pre-merge |
| O1 one read, never breaks the list | `test_unreadable_queue_does_not_fail_the_read`, `test_one_queue_read_and_one_warning_for_a_list` | pre-merge |
| O2 the three views | "card shows Queued and Stop", "dialog shows Queued and Stop Task", "Mission Control shows Queued and Stop, not Start" | pre-merge |
| O3 after Stop | "card shows Queued and Stop", "card follows the queued flag: Stop while queued, Start after" | pre-merge |
| O4 live event and parked Start | "the queued status event keeps the card in Backlog", "a parked Start shows the card as queued in Backlog, off the Failed list" | pre-merge |
| O5 queued retry | `test_queued_retry_carries_no_old_progress`, the parked Start test, "old plan subtasks do not move a queued card" | pre-merge |
| O6 Backlog only | `test_a_task_the_drain_started_is_not_queued` | pre-merge |
| The flag survives a failure or a kept-place move | "a failed Stop leaves the task queued", "a refused or kept-place move does not lose the flag", "a failed Start leaves the task queued and writes no backlog", "a move the server did not keep in place clears the flag" | pre-merge |

## Steps

1. Payload flag, with `tests/test_task_queued_flag.py`.
   - `task_models.py`, `Task`: `queued: bool = Field(False, ...)`.
   - `agent_queue.py`: `queued_task_ids()` beside `admitted_task_ids()`; both
     drains announce `in_progress` after a start, through `_announce`.
   - `task_service.py`: the old body of `overlay_durable_status` becomes
     `_overlay_lifecycle`. `overlay_durable_status` calls it, then
     `_overlay_queued(tasks)`, which looks only at `backlog` tasks and returns
     early when there are none.
   - `task_service.py`, `task_to_dict`: add `"queued": task.queued`; send no
     `executionProgress` for a queued task.
   - `test_overlay_durable_status.py`: the fake service gets an async
     `queued_task_ids`.
   - Regenerate both OpenAPI files:
     `APP_DISABLE_AUTH=true python scripts/generate-openapi-spec.py`, then the
     same with `--opt-in`.
   → verify by `pytest tests/test_task_queued_flag.py`
   Deps: none
   Traps: tests must use a temporary HOME and their own queue store; CI also
   sets `DATABASE_URL`.
   Skills: none
2. Web UI, with `components/TaskCard.queued.test.tsx`.
   - `shared/types/task.ts`: `queued?: boolean`.
   - `stores/task-store.ts`: `updateTaskStatus` handles `queued` and drops the
     old `reviewReason`; `updateExecutionProgress` skips a queued
     card; `updateTaskFromPlan` keeps the status of a queued card; `stopTask`,
     `startTask` and `persistTaskStatus` restore the flag on failure; a queued
     card does not move to In Progress; `startTask` handles the answer
     `queued`; `persistTaskStatus` handles the answer `in_progress`.
   - `TaskCard.tsx`: add `queued` to `taskCardPropsAreEqual`; "Queued" as the
     status text; a Stop action before the stuck, incomplete and failed
     branches; `handleStartStop` stops a queued task.
   - `TaskDetailModal.tsx`: a "Queued" badge; a Stop Task button before the
     stuck branch; `handleStartStop` stops a queued task.
   - `MissionControl.tsx`: the same button and `handleStartStop` branch; the
     status badge says "Queued".
   → verify by `npx vitest run`, `npx tsc --noEmit -p .`, `npm run lint` in
     `apps/frontend-web` with `NODE_ENV=test`
   Deps: step 1
   Traps: the card is memoised, so a missing comparator field hides the change.
   Skills: none
3. `CHANGELOG.md` under Fixed; `docs/docs/task-lifecycle.md`, the queued bullet.
   → verify by reading the diff
   Deps: steps 1 and 2
   Traps: none
   Skills: none

## Post-merge

1. None.

## Tests

Python, 6 tests in the new file, 107 passed with the related files, also with
`DATABASE_URL=postgresql+asyncpg://nobody@127.0.0.1:1/none`:

`pytest tests/test_task_queued_flag.py tests/test_stop_queued_task.py
tests/test_status_edit_queued.py
apps/web-server/tests/test_overlay_durable_status.py`

Web, in `apps/frontend-web` with `NODE_ENV=test`: `npx vitest run` (511 passed,
6 skipped; 11 in the new file), `npx tsc --noEmit -p .`, `npm run lint` (no
errors).

red: `pytest tests/test_task_queued_flag.py` on the old code: 6 failed.

red: `npx vitest run src/components/TaskCard.queued.test.tsx` on the old code:
10 failed, 1 passed.

## Rollback

Revert the commit. The field is additive and nothing is stored.

## Deviations

## Evidence

- 1 red: `pytest tests/test_task_queued_flag.py` with the code of dev → 8 failed
- 1: e306f54e
- 1: 77388240
- 1: `pytest` over the files in tests/ that use the queue or the task payload, without and with an unreachable DATABASE_URL → 337 passed both times
- 1: `pytest --asyncio-mode=auto` over the matching files in apps/web-server/tests → 813 passed
- 2 red: `npx vitest run src/components/TaskCard.queued.test.tsx` with the code of dev → 10 failed, 1 passed
- 2: e306f54e
- 2: 77388240
- 2: `npx vitest run` → 511 passed, 6 skipped
- 2: `npx tsc --noEmit -p .` → no errors
- 2: `npm run lint` → 0 errors
- 3: CHANGELOG.md
- 3: docs/docs/task-lifecycle.md
- O1: `pytest tests/test_task_queued_flag.py` → 8 passed
- O2: `npx vitest run src/components/TaskCard.queued.test.tsx` → 11 passed
- O3: `npx vitest run src/components/TaskCard.queued.test.tsx` → 11 passed
- O4: `npx vitest run src/components/TaskCard.queued.test.tsx` → 11 passed
- O5: `pytest tests/test_task_queued_flag.py` → 8 passed
- O6: `pytest tests/test_task_queued_flag.py` → 8 passed

## Review triage

- agy-plan r1: 7 findings
- agy-plan r1 F1 [blocker] high apps/web-server/server/routes/task_service.py:1244-1269, apps/frontend-web/src/components/TaskCard.tsx:53-62, apps/frontend-web/src/components/pipeline/PipelineBoard => fixed (4fab41d9)
- agy-plan r1 F2 [blocker] high apps/web-server/server/routes/task_service.py:1091-1122: => fixed (4fab41d9)
- agy-plan r1 F3 medium apps/frontend-web/src/stores/task-store.ts:655-680: => fixed (4fab41d9)
- agy-plan r1 F4 medium apps/web-server/server/routes/task_service.py:1091-1122, apps/web-server/tests/test_overlay_durable_status.py:30-45: (the durable loop after a failed queue read predates this and is unchanged) => fixed (4fab41d9)
- agy-plan r1 F5 medium apps/frontend-web/src/stores/task-store.ts:718-739: => fixed (4fab41d9)
- agy-plan r1 F6 low plan/2026-12-24-2448-queued-task-stop.md:72-85: (the tsc claim was refuted by running tsc) => fixed (4fab41d9)
- agy-plan r1 F7 low apps/frontend-web/src/components/KanbanBoard.tsx:55-71, apps/frontend-web/src/stores/task-store.ts:242-292: (only the store part held; KanbanBoard is not imported anywhere) => fixed (4fab41d9)
- agy-plan r2: 0 findings
- agy-diff r1: 2 findings
- agy-diff r1 F1 a started build flips the card to Start, because the first phase clears the flag but not the status => fixed (apps/web-server/server/services/agent_queue.py)
- agy-diff r1 F2 the failed Stop test passes on the old code => rejected: it guards the rollback in the new code, and removing that rollback fails it
- agy-diff r2: 3 findings
- agy-diff r2 F1 [blocker] late events of an earlier run clear the flag or move the card => fixed (apps/frontend-web/src/stores/task-store.ts)
- agy-diff r2 F2 phases that are not work, such as completed and plan_review, move the card => fixed (apps/frontend-web/src/stores/task-store.ts)
- agy-diff r2 F3 only idle and planning were tested on a queued card => fixed (apps/frontend-web/src/components/TaskCard.queued.test.tsx)
- agy-diff r3: 2 findings
- agy-diff r3 F1 a slot that frees before the page handles the Start answer can leave a running build shown as Queued => deferred: #2476
- agy-diff r3 F2 the first phase of a drained build shows one tick late => rejected: the card already says In Progress, and the next event sets the phase
