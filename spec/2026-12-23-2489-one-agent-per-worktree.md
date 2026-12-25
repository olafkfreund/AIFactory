---
status: approved
issue: 2489
intent: intent/2026-12-23-2489-one-agent-per-worktree.md
---

# Spec: one agent per task worktree (#2489)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

One fixer claim per task.

- Durable store on: a row in the existing `job_states` table, `job_id`
  `fixer:<task_id>`, `service` `aifactory-fixer`, `kind` `fixer`. The other
  `service` keeps it out of the cap, the queue, the reapers and the restart
  rebuild. `admission` holds `token` and `expires_at`.
- `claim_fixer` and `admit` take the same Postgres advisory lock. A claim is
  refused while the task's build row is queued or running, or another claim is
  live. `admit` raises `ValueError` while a claim is live. So there is never
  both, across replicas.
- The holder renews every 30 s; the claim lives 120 s. A dead replica blocks a
  task for at most 120 s. Release deletes the row, only with its own token.
- Store off (one process): a set in `AgentService`, checked under
  `_admission_lock`. It ends with the process.
- Drains need no change: a claim is never granted while a build is queued.
- Correction route: claim after the #2488 check. A refusal is the same 409 text
  (TFactory retries "waits in the build queue"). The claim follows the fixer's
  asyncio task through a context variable, `qa.correction.on_fixer_task`, set
  by the route and read by `_default_fixer` and `dispatch_correction_fixer`.
  No fixer task (refused, duplicate, error): released before the answer.
- Kubernetes Job: the claim lasts as long as the waiter task that applies the
  Job's result. Only that waiter writes the worktree; if the pod dies, the
  Job's result is never applied, so expiry is safe.
- Start, Recover (also with `force`) and plan approval with `auto_restart` ask
  `refuse_while_fixing` (in `task_service`) before any write and answer 409. A
  failed store read reads as "a fixer works".
- A claim that arrives after Start's check is stopped at admission. Start has
  written its files by then, so that 409 does not say "nothing was changed".
  The spec-creation branch relies on the check at the top only.
- The other callers of `start_task_execution` get the `ValueError` from
  admission: auto-fix re-raises it, from-issue answers 500, the process monitor
  logs it, delegation planning fails.
- A fixer task still running after `MAX_FIXER_SECONDS` (two hours) is
  cancelled, with the store on or off. The claim then ends, and no second agent
  runs beside it. A Job has its own shorter deadline.
- Watcher: `_task_has_build` also asks `fixer_works`. `watch_and_finish` gets a
  `claim` hook and holds the claim around `fix_fn`, and around rebase, conflict
  fixer and push. A refused claim waits like a pause and uses no cycle. Its own
  `apply_correction` calls are direct, so they take no second claim.

## Alternatives rejected

- A lock file (`flock`) in the spec folder: released on a crash for free, but
  its cross-replica meaning depends on the workspace filesystem, and agents
  write in that folder.
- A Postgres session advisory lock: holds a pooled connection for the whole fix.
- Reusing the task's build row: it would count against the cap, and the reapers
  and drains would treat the fixer as a build.
- The correction receipt: it exists per hand-back, only with a TFactory task id,
  and is not seen by admission.
- `is_running_anywhere` also reading the claim: less code and fewer test stubs,
  but Stop, the card badge and delete would treat a fixer as a build.

## Risks

- A store outage or a blocked event loop longer than 120 s lets the claim
  lapse.
- The watcher's fixer runs in a worker thread and cannot be cancelled. If it
  hangs, it holds the claim until the control plane restarts. Before, it did
  not block; it kept writing next to the next build.
- An in-pod fixer that needs more than two hours is cut off.
- Renewal brings back a lapsed claim if the token is still ours. A build
  admitted during the lapse then runs beside the fixer. Refusing the renewal
  would not stop either one, and would let a further agent in later.
- During a rolling update an old replica ignores the claim.
- A redelivered hand-back during its own fix is now 409, then `duplicate` after.

## Verification

`tests/test_one_fixer_per_task.py` with fake fixers, in memory and with the
durable store on SQLite. The advisory lock itself is Postgres only and is not
covered by a test; it is the one `admit` already uses. That cancelling the
fixer also ends the agent's subprocess is not tested (fake fixers only).
