---
status: draft
issue: 2448
tiers:
  1: "standard — a read-only queue flag on the task payload, with a regression test"
  2: "standard — card, dialog and store, with a regression test"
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
- **O4.** A task queued while the page is open stays in Backlog.

## Design

- New field `queued` (boolean, default false) on the task payload. It is read
  from the queue: the in-memory deque, plus the queued store rows when the
  durable store is on. One store query for a whole list. A failed read logs a
  warning and leaves `false`; the list still loads.
- The control status `queued` was rejected as the signal: a queue drain can
  start a build and leave that status in place.
- The flag is set inside `overlay_durable_status`, which all three task reads
  already call (`/api/tasks`, `/api/tasks/{id}`, `/api/projects/{id}/tasks`).
  Other responses keep the default `false`.
- The store turns a `queued` status event into `backlog` plus `queued: true`.
  Any other status, or a progress event with a phase other than `idle`, clears
  the flag. The server event is unchanged.
- Existing labels only: `tasks:agentInbox.queued` (en, fr, pt-BR),
  `actions.stop` on the card, "Stop Task" in the dialog. The visible button
  text is its accessible name.
- Mission Control, opened from the dialog, has its own Start/Stop. It gets the
  same queued branch and badge, with its "Stop" label.
- A refused or failed move, Stop or Start puts the flag back. A failed Start of
  a queued task does not write `backlog`, which would take it out of the queue.
- A move of a queued card to In Progress is accepted by the server, which keeps
  the task queued. The card stays in Backlog with "Queued".
- Known limit: a queue drain sends no event of its own. Until the build reports
  a phase (or the page reloads), its card can still say "Queued" and offer Stop.
  Stop then stops the running build. A follow-up issue should make the drain
  announce the start; it is not part of this change.
- `TaskActions.tsx`, named in the issue, is exported but not rendered anywhere.
  It is not changed.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 payload flag | `test_queued_task_says_so_until_stopped` (memory and durable), `test_unreadable_queue_does_not_fail_the_read` | pre-merge |
| O2 the three views | "card shows Queued and Stop", "dialog shows Queued and Stop Task", "Mission Control shows Queued and Stop, not Start" | pre-merge |
| O3 after Stop | "card shows Queued and Stop", "card follows the queued flag: Stop while queued, Start after" | pre-merge |
| O4 live event | "the queued status event keeps the card in Backlog" |
| The flag survives a failure or a kept-place move | "a failed Stop leaves the task queued", "a refused or kept-place move does not lose the flag", "a failed Start leaves the task queued and writes no backlog" | pre-merge |

## Steps

1. Payload flag, with `tests/test_task_queued_flag.py`.
   - `task_models.py`, `Task`: `queued: bool = Field(False, ...)`.
   - `agent_queue.py`: `queued_task_ids()` beside `admitted_task_ids()`.
   - `task_service.py`: `_overlay_queued(tasks)`, called in
     `overlay_durable_status` before the `store_enabled()` return;
     `"queued": task.queued` in `task_to_dict`.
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
   - `stores/task-store.ts`: `updateTaskStatus` handles `queued`;
     `updateExecutionProgress` clears the flag; `stopTask`, `startTask` and
     `persistTaskStatus` restore it on failure; a queued card does not move to
     In Progress.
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

`pytest tests/test_task_queued_flag.py tests/test_stop_queued_task.py
tests/test_status_edit_queued.py
apps/web-server/tests/test_overlay_durable_status.py`, and the three frontend
commands in step 2.

## Rollback

Revert the commit. The field is additive and nothing is stored.

## Deviations

## Evidence

## Review triage
