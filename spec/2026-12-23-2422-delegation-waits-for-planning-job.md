---
status: approved
issue: 2422
intent: intent/2026-12-23-2422-delegation-waits-for-planning-job.md
---

# Spec: delegation waits for the planning Job

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- A pending delegation is one key in the task's `task_control.json`:
  `delegation: {issue, startedAt}`. That file is agent-immutable and on disk.
- `_delegate` writes it before it starts the planner, on the kubejob backend
  only, and returns `status: planning`. Nothing is posted or held.
- `continue_delegation(job_id, active)` takes the key (read and remove, no
  await in between), checks that the task is still delegated to that issue, and
  runs `run_delegation(planned=True)`: the same pause check, duplicate check,
  comment, assign and events as before, with no planner start.
- A second start keeps the key: always while the task is queued (a build that
  launches from the queue drops it), and while it runs only if a planner is
  running. A start that meets a running full build drops it and answers
  `started`. A refused start drops only a key that it created.
- It is called where a planning Job ends: `_on_kubejob_build_done` (planning,
  full build), `_on_kubejob_build_failed`, and a failed dispatch from the
  durable queue.
- A Job that ends in any review pause (`plan_review`, `injection_scan`,
  `needs_input`) drops the key instead. Nothing is posted and no retry line is
  written. The drop comes before the pause is recorded, so it cannot take the
  key of a later answer.
- An answer to `needs_input` starts the task through `/start`. That answers
  `planning` (or `started`), and both count as delivered. The reason is
  cleared, a new key waits, and delegation goes on after the planning Job.
- `approve_plan` says `delegated: true` only when the task was delegated. While
  it plans, `autoRestarted` is true and the message says that planning runs
  first. The fields stay the same.
- One lock per task covers the duplicate check and the post, so a **Start**
  during the post of a Job's end does not post a second comment.
- The time limit runs in the existing reconcile loop. `startedAt` is stamped
  after the Job was dispatched, so packing, creation and the queue do not
  count. The limit is 900 s: `_SWEEP_GRACE_SECONDS` (600 s, the repository's
  longest grace for a new Job) for scheduling, image pull and unpack, plus
  `PLANNER_TIMEOUT_SECONDS` (300 s).
- A Job is ended only when all of this holds: the reaper's pass in this tick
  did not fail, the row has a Job name (it is not pending), the limit has
  passed, and a fresh read shows this task's Job still running. Then it is
  deleted, its row marked failed, and the failed-Job path runs. A pending row
  is never expired, so a later worker reference cannot set an expired row back
  to running.
- The key is dropped by: a Stop, any `web_user` control write, a plan reject, an
  archive, a manual Copilot dispatch (before the call, so a failed dispatch
  needs **Start** again), a build launch, and any delegation run that reaches
  its posting step. A pause, a review reason
  or a disabled delegation makes the continuation post nothing.

## Alternatives rejected

- Wait in the background task on the job record: smaller, but keeps **Start**
  and **Approve** open for minutes and loses the delegation on a restart.
- The same wait plus a startup sweep: a marker and a second path, more code.
- A new table or a column on the job row: the control file already holds
  `planningOnly`.

## Risks

- A Job that needs more than 600 s to start loses planning time. The comment
  then lacks the plan.
- A hung planning Job holds its slot for up to 900 s.
- The callback runs inside the reconcile loop, so GitHub calls delay that tick.

## Limits

- If the portal dies after the Job's row is terminal and before the comment is
  posted, nothing is posted and nothing says so. That window covers parking,
  the queue drain, the plan fetch and the GitHub calls; the usage report now
  comes after. **Start** retries.
- A failed post or assign writes "Press Start to retry" to the task log.
- Taking the key is atomic within one portal process, not across replicas. The
  existing duplicate-comment check is the only guard there.
- The task shows `backlog` (or `queued`) on disk while the Job plans, as today.

## Verification

- O1, O5: the Job's end, with only the disk mark left, posts once; a queued start posts after its later dispatch.
- O2: the failed callback and the expiry each post once. A finished,
  unreadable, foreign or pending Job is not ended.
- O3: a second end posts nothing; a running or queued job id keeps the mark.
- O4: paused, stopped, moved, built, disabled, rejected, archived and
  dispatched cases post nothing. So do the three review pauses.
- An answer is delivered once and delegation goes on. Approve does not say
  delegated while it plans.

## Follow-ups, not part of this change

Each needs its own issue. None was filed.

- Subprocess backend: a planner stopped by the injection scan still gets its
  comment posted and the agent assigned. `paused_reason` does not list
  `injection_scan`, and the reason may not be in the control file yet when the
  process exits. The comment can carry the flagged `spec.md` text. One line in
  the shared check is not enough, and it would also change merge and start
  refusals. Found by reading the code, not run.
- `POST /api/tasks/{id}/stop` answers 404 for a queued task, because
  `is_running_anywhere` reads only running rows. This holds for every queued
  build. Found by reading the code, not run.
