---
status: draft
issue: 2476
intent: intent/2026-12-23-2476-queued-start-status.md
---

# Spec: a queued build says on its card whether it started (#2476)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

`apps/web-server/server/services/agent_queue.py`:

- `_settle_queued` replaces a stored control status only while it reads
  `queued`. Anything written later (the build, a user, the #2474 refusal) wins.
  One exception: a drain whose spawn failed also replaces `in_progress`,
  because the durable row reads `running` before the spawn and the admitting
  side may have stored `in_progress` from it. A task in `running_tasks` is left
  alone.
- A spec that `coder_allowed` refuses goes to `backlog`, whichever side shows
  the failure (#2474).
- After a successful start, both drains store `in_progress` and announce it.
- After a failed start, both drains store `human_review` with review reason
  `errors` and a fixed sentence, and announce it with the existing
  `task:status` event. The exception text is not shown.
- Durable queue, delegated planner (`stop_after_planning`): store `backlog`,
  also from the admitting side. `continue_delegation` then runs as before.
- `_mark_task_queued` looks again after marking. If the task runs here, or its
  store row is `running`, it stores `in_progress` and announces it unless a
  failure is already shown. If the row is `failed`, it shows the failure.

`apps/web-server/server/routes/execution.py`, Recover with auto-restart: when
the restart is parked and a drain has already stored `in_progress` or
`human_review`, the answer and the event carry that instead of `queued`.

`apps/frontend-web/src/stores/task-store.ts`, `startTask`: it listens to
`task:status` while Start is in flight. The answer `queued` is applied only if
no other status for this task arrived meanwhile.

No lock changes, no new start path, no new event type, no API shape change.

## Alternatives rejected

- Hold the admission lock while marking. It does not stop another replica's
  drain, and the durable drain does not take that lock.
- A new `task:start_failed` event. `task:status` with `errors` already files
  the card as failed.
- `task:error`. The page only logs it; no card shows it.
- Drop the page's own `queued` handling. The status event may not arrive.
- A sequence number on status events. Much larger for the same result.

## Risks

- A failed card may be started again with Start. That is wanted: the durable
  row is marked `failed` first, so admission accepts exactly one new start. If
  a Kubernetes dispatch raised after creating its Job, the existing Job guards
  apply; the row was already marked `failed` before this change.
- The sentence under the header appears once the task list is read again; the
  event carries only the reason.
- The control file is read and then written without a lock across replicas,
  as other writers of this file do.
- Between `mark_terminal` and the failure write, another replica could in
  theory admit a new Start and have its `in_progress` overwritten. The write
  follows the commit directly, so the gap is not closed.
- With the Kubernetes backend, Recover still answers `queued` for a Job it
  dispatched, as before this change.
- The from-issue routes announce `in_progress` even for a parked build, as
  before this change.
- The page guard covers the tab that pressed Start. Other tabs follow the
  server events, which now end with the true status.

## Verification

- O1: `test_failed_start_shows_on_the_card` (memory and durable),
  `test_failed_planner_goes_to_backlog`,
  `test_failure_keeps_a_status_the_start_already_set`,
  `test_spawn_fails_after_the_recheck`,
  `test_planner_that_failed_before_the_mark`,
  `test_refused_tfactory_spec_goes_to_backlog`.
- O2: `test_drain_that_beats_the_queued_mark`,
  `test_memory_drain_during_the_queued_event`,
  `test_a_stale_running_row_does_not_undo_a_shown_failure`,
  `test_recover_does_not_say_queued_for_a_drained_build`,
  `task-store.queued.test.ts`.
- O3: `test_start_is_stored` and the stored-status assertions above.
