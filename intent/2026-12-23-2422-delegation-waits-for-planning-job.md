---
status: approved
issue: 2422
author: olafkfreund
---

# Intent: delegation waits for the planning Job

## Problem

With the `kubejob` build backend a delegation that needs a plan starts a
planner-only Job. The start returns no process, so
`delegation_runner._delegate` skips its wait. The plan comment is posted and
the agent assigned as soon as the Job has started (or has only been queued),
before there is a plan. Reproduced with a fake dispatch and a fake provider.

## Proposed outcome

- **O1.** The comment is posted and the agent assigned only after the planning Job has ended, also when it was queued first.
- **O2.** A Job that fails, cannot be started from the queue, or passes its time limit is handled as a failed local planner: the comment is posted with what was written.
- **O3.** The comment is posted at most once and the agent assigned at most once.
- **O4.** Nothing is posted when the task was stopped, paused, moved by hand, rejected, archived, sent to Copilot by hand, started as a build, or had delegation turned off in between.
  A planning Job that stops for any review pause posts nothing.
- **O5.** A portal restart while the Job is queued or running does not lose the delegation. A restart between the Job's recorded end and the post does (see the spec's limits).

## Affected

Users of issue delegation on the Kubernetes backend. Subprocess users see no change.

## Constraints

No new dependency, setting, table or service. No held request while a Job runs.
Tests make no GitHub or cluster call.

## Open questions

None. Settled by the manager on the owner's pre-approval of 2026-12-23:

1. Go on from the Job's end, not from a waiting coroutine. A waiter is smaller but dies with a restart.
2. The limit of a Job is 900 s from its dispatch: 600 s to start it
   (`_SWEEP_GRACE_SECONDS`) and the local planner's 300 s
   (`PLANNER_TIMEOUT_SECONDS`). A Job also has to be scheduled, pull its image
   and unpack. Only a Job that is read and still running is ended.
3. A queued planner that cannot be dispatched counts as a failed planner.
4. The queued start of the subprocess backend also posts early today. It is not changed.
