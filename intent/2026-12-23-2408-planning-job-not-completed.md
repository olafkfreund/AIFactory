---
status: approved
issue: 2408
author: olafkfreund
---

# Intent: a planning-only Job is not a completed build

## Problem

With the `kubejob` build backend, a delegation that needs a plan starts a
planner-only Job. When that Job exits 0, `_on_kubejob_build_done`
(`agent_kubejob.py`) treats it as a finished build. It runs the terminal
completion, which emits `completed` and can start the pull request and TFactory
hand-over, and it records `completed` on the task. Only planning was done.
`stop_after_planning` is read when the Job starts and is not kept anywhere the
watcher can read. The same function handles a Job that ended while the portal
was down.

The task list has the same fault: `overlay_durable_status` shows a `backlog`
task with a `done` job row as `human_review` / `completed`.

A new test reproduces both on the current code.

The issue also says a planner run retried after a rate limit is recorded as
completed. That no longer holds. #2399 passes `cmd` to the retried monitor, and
`test_a_retried_run_keeps_its_command` passes.

## Proposed outcome

- **O1.** A planning-only Job that succeeds neither completes nor fails the task, and starts no hand-over, also when the portal restarted in between.
- **O2.** Its usage is still reported.
- **O3.** The task list does not show it as completed.
- **O4.** A full build of the same task afterwards completes as before.
- **O5.** The task ends as `backlog`, also when it was fresh or queued at the start. A status the Job's plan claims does not show and does not get the task reaped. A pause, a review reason and a later move stay.

## Affected

Deployments with the `kubejob` backend that use delegation.

## Constraints

- The rule is the one #2399 gave the in-pod planner run.
- No new table, setting or dependency.
- A build agent in a Job must not be able to set or clear the record.

## Open questions

All settled. Decided by the manager on the owner's pre-approval of 2026-12-23.

1. Delegation does not wait for a planning Job: `start_task_execution` returns
   no process for a Job, so the comment is posted and the agent assigned at once.
   This is a limit here. It is AIFactory #2422.
2. The retry claim needs no change.
