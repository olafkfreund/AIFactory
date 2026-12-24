---
status: approved
issue: 2474
author: olafkfreund
---

# Intent: no path starts the coder on a TFactory spec (#2474)

## Problem

Since #2470 only `start_task` asks where a spec belongs. Both points of the
issue were reproduced on origin/dev with tests:

- `AgentService.start_task_execution` starts the coder on a spec labelled
  `handoff:tfactory` or `type:testing`, or whose `requirements.json` cannot be
  read. Recover with auto-restart does this through it.
- An answered question on such a spec is handed to TFactory by `start_task`,
  but the delivery never counts as done, so each retry sends the spec again.

The root cause of the first is that the check sits in one route, not where all
coder starts pass. The second is that `_admit_delivery` does not know the
`routed_to: tfactory` response.

Also reproduced: an Auto-Fix import of a TFactory issue is not recognised,
because Auto-Fix records the labels under `issue.labels`, which nothing reads.

## Proposed outcome

- O1 No web-server path starts the coder on a spec that belongs to TFactory.
- O2 One answer leads to at most one hand-over that worked.

## Affected users and systems

AIFactory web server: Start, Recover, plan approval, from-issue, Auto-Fix,
delegation planning, the build queue, answered questions. TFactory receives
fewer duplicate specs.

## Constraints

One reader of the labels. A missing `requirements.json` behaves as today; an
unreadable one refuses. No new setting, table or service.

## Open questions

None. Settled below, decided by the manager on the owner's pre-approval of
2026-12-23:

- Only Start (and so the answered question) hands a spec over. Other paths
  refuse; they do not send by themselves.
- A failed send does not deliver the answer. It is retried as today.
- A sent hand-over is recognised by an id in the record, not by file time.
