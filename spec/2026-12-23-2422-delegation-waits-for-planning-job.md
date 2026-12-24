---
status: draft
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
- It is called from every place a planning Job can end: `_on_kubejob_build_done`
  (planning, review pause, full build), `_on_kubejob_build_failed`, and a
  failed dispatch from the durable queue.
- The time limit runs in the existing reconcile loop. `record_planning_only`
  stamps `startedAt` at dispatch, so a queued planner has none. An overdue Job
  is deleted, its row marked failed, and the failed-Job path runs.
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

- 300 s from dispatch includes pod scheduling and environment start, which a
  local planner does not have. A slow cluster gives a comment without a plan.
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
- O2: the failed callback and the expiry each post once.
- O3: a second end posts nothing; a running or queued job id keeps the mark.
- O4: paused, stopped, moved, built, disabled, rejected, archived and
  dispatched cases post nothing.
