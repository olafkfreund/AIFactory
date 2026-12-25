---
status: approved
issue: 2408
intent: intent/2026-12-23-2408-planning-job-not-completed.md
---

# Spec: a planning-only Job is not a completed build

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

1. **Record.** `_start_build_unit`, the one launch point, notes
   `planningOnly` in the task's `task_control.json` before the backend is
   chosen. It writes only when the value changes, so a task that never had a
   planning run gets no write, and the next full build clears it. The write is
   before the Job exists, so no crash leaves a Job without it. The end reads it
   before its first await: a `done` row admits a new start, which rewrites it.
2. **Watcher and reconcile.** Both reach `_on_kubejob_build_done`. After the
   review-pause check, a `planningOnly` Job takes its own end: the task is
   parked (point 5), the planning phase in the task log is marked completed,
   orphan worktrees are reported, the queue is drained, and
   one usage snapshot is sent with status `backlog`. The planner's memory is
   fetched too, because only a completion did that and a later build's push
   replaces it. The plan is already fetched by the review-pause check. No
   completion event, no
   terminal status, no hand-over.
3. **Usage.** The snapshot is sent even when nothing new was fetched, because no
   terminal event follows. This is what `process_monitor` does for the in-pod
   planner run.
4. **Task list.** `overlay_durable_status` does not turn a `done` row into
   `completed` when the task's control file says `planningOnly`.

5. **Parking.** A Job start writes no status, so the control file of a fresh
   task holds only `planningOnly`, and a queued task keeps `queued`. The shared
   park takes only `in_progress`, so the Job's own end writes `backlog` for
   "no status" and `queued`, then calls `park_and_announce`, which covers
   `in_progress` and tells the live page. Without this the fetched plan of the
   Job sets the status: the task shows completed, or `in_progress` and is
   reaped as failed. Nothing is written over another status or a review reason.
   A job id that is running or queued again is not parked.
6. **Best effort.** Parking, phase status and memory fetch each have their own
   error handling. One failing does not skip the others.

## Alternatives rejected

- **A wider shared park.** Delegation calls `_park` right after it starts the
  planner. With `kubejob` the Job is then still queued or running, so taking
  `queued` or "no status" there would show a working task as `backlog`.
- **Job label or annotation.** The watcher gets only the job id, and a Job can be
  gone after a restart. It would need a Kubernetes read.
- **`worker_ref` in the job row.** The #1606 repair rebuilds the ref without
  extra keys, and the flag would be written after the Job exists.
- **A marker file in the spec directory.** The control file already is the
  web-server-only record, out of reach of Job agents.
- **A new terminal job state.** Changes the store's states for one reader.

## Risks

- A planning Job already running when this is deployed has no record and ends as
  before.
- Old code never clears `planningOnly`. In a mixed rollout, or after a rollback
  and a second deploy, a full Job started by old code on a task with
  `planningOnly: true` and ended by new code takes the planning-only end: no
  completion and no TFactory hand-over. It is narrow and needs no code.
- If the control file cannot be read at the end, the Job takes the old path, so a
  planning Job is then announced as completed (a warning is logged). At
  the start, an unreadable control file refuses the launch.
- Creating the control file for a task that had none copies the legacy plan
  status into it, as every `write_control` does.

## Limits

- Delegation does not wait for a planning Job, on success or failure
  (AIFactory #2422). It posts
  the enrichment comment and assigns the agent without the plan. A failed Job
  still marks the task failed.
- A `failed` or `human_review` status left by an earlier run, that the new
  start did not clear, stays after the planning Job. The in-pod path does the
  same.
- When the job-state store cannot list running and queued jobs, the task is
  parked anyway. Another portal replica can admit a start between that read and
  the write.

## Verification

- O1: the Job ends through the real `_done` hook with only the disk and the row
  left; no completion, no marker file, status `backlog`.
- O2: one `backlog` usage event, with the usage file fetched and in place.
- O3: the overlay keeps `backlog`; a full build's `done` row still shows
  `human_review`.
- O4: a full launch after a planning launch runs the completion.
- O5: a new `AgentService` ends the Job of a fresh and of a queued task whose
  fetched plan says `in_progress`, `planning`, `completed` or `done`. The list
  and detail read (`spec_to_task` and `overlay_durable_status`) gives
  `backlog`, and the abandoned-task reaper takes nothing.
