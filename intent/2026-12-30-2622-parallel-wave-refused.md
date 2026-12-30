---
status: approved
issue: 2622
author: olafkfreund
---

# Intent: a build with refused parallel workers finishes its work or fails

## Problem

In the fourth proof run a build ended after 2 of 9 steps, was reported as completed
and was handed over to TFactory. Parallel workers of a task with a signed contract are
always refused, the refused steps are never picked up again, and an unfinished build
exits as a success.

## Proposed outcome

- **O1.** Workers of a task whose contract the server verified get their own worktree and branch. A task whose contract is held is still refused.
- **O2.** Steps left unfinished by a failed wave, a crash or a restart are done by the serial loop.
- **O3.** A build that ends with unfinished steps fails, names them, and is not handed over.

## Affected users and systems

AIFactory builds, all providers. CFactory cards and TFactory handoffs that follow from them.

## Constraints

The contract check must not get weaker. A paused build (question, plan approval, PAUSE file) stays a pause.

## Open questions

None.
