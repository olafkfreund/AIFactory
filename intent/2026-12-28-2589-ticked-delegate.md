---
status: approved
issue: 2589
author: olafkfreund
---

# Intent: a ticked delegate box does not start a paid local run (#2589)

## Problem

The claim is true, confirmed in the code.

- The task wizard saves `enableDelegation` but never links an issue.
- `delegation_issue()` then logs "building locally" and answers `None`; so does
  a project whose git provider has no coding agent.
- **Start**, **Approve** and **Recover** read `None` as "build it here" and
  start a paid local run. The person who ticked the box is not told.

## Proposed outcome

- **O1.** Start, Approve and Recover (with restart) of a ticked task with no
  linked issue answer 409 with the reason and how to go on. Nothing is written
  and nothing starts.
- **O2.** The same for a provider without a coding agent.
- **O3.** An automatic path (end of spec creation, end of a planning Job, the
  resume after an answer) starts no local run in its place: it writes the text
  to the task log and parks the task, once. When spec creation has built the
  task already, nothing is parked. `from-issue` and Auto-Fix start none either:
  they answer the text, and Auto-Fix records it on its queue item.
- **O4.** An unticked task, a ticked task with a linked issue and a declined or
  closed delegation behave as today. After
  `PUT /api/tasks/{task_id}` with `metadata.enableDelegation` false, Start
  builds locally.

## Affected users and systems

People who start tasks from the portal or the API; the web server.

## Constraints

- No new setting. No change to `delegation_tracker.py` (#2585 is in review).
- Fixed texts only.

## Open questions

None. Linking or creating an issue from the wizard is not part of this.
