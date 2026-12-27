---
status: approved
issue: 2545
author: olafkfreund
---

# Intent: a delegated task gets no local build beside the agent (#2545)

## Problem

The delegation setting assigns the issue to Copilot (GitLab: Duo) and records
no hand-over time that the start paths read. #2533 refuses a build only after
the "send to Copilot" action.

Checked on the #2533 branch: the issue is true in two cases, not in all. While
delegation is on and open, Start delegates again and builds nothing. A local
build does start, beside the agent, when

- the tracker has marked the queue item `in_review`, which it does as soon as a
  pull request exists, or `declined`; Copilot opens its pull request early and
  keeps pushing; or
- delegation is turned off on the task after the hand-over.

Both then work on it and both cost money.

## Proposed outcome

- **O1.** After a delegation assigns the issue, no local build of the task
  starts while the agent may still be working, and the refusal says why. Nor is
  a second agent assigned in that time.
- **O2.** The block ends by itself, so a task never stays unstartable.
- **O3.** An assignment the provider reports as failed (raises) blocks nothing.
  One it ignores silently looks like a success and blocks for the same hour.

## Affected users and systems

AIFactory users of the delegation setting, on GitHub and GitLab.

## Constraints

- Builds on #2533, which merges first. Reuse `copilot_refusal` and its record.
- No new setting, table, service or dependency.
- Border: detecting an assignment the provider ignored is #2557.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- The hand-over counts for 59 minutes, GitHub's session limit, as in #2533. Not
  the tracker's 24 hours: that is the wait for a pull request to appear.
- No "take back" control. The block ends by itself within the hour.
