---
status: approved
issue: 2484
author: olafkfreund
---

# Intent: one task must not be able to start twice

Decided by the manager on the owner's pre-approval of 2026-12-23. This covers
every decision below.

## Problem

Two gaps let one task start twice. Both are reproduced by a failing test.

1. A build start registers the process first and attaches the exit monitor
   last. A step in between (log folder, task log, phase status) can fail. The
   process then runs with no monitor. With the durable queue the row is marked
   failed, so the slot is free and another replica can admit the same task.
   With the memory queue the slot stays taken for ever.
2. The memory queue checks for a queued entry before it takes the admission
   lock. Two Starts that wait for the lock can both park the task. It then runs
   again after the first run ends.

## Proposed outcome

- **O1.** A build whose start fails after its process was launched leaves no
  process, and then frees its slot.
- **O2.** Two Starts at the same moment give the task one place only: it is
  queued once or running once.
- **O3.** The second Start request gets the answer a queued task gets today.

## Affected users and systems

AIFactory web server, in-pod subprocess builds. Kubernetes dispatch is not
affected: it already deletes the Job when `dispatch` cannot record it (#1677),
and no step after a successful dispatch raises.

## Constraints

- Keep the rules of #2448, #2474 and #2476.
- Do not change the durable admit logic.
- No new dependency, setting, table or service.

## Open questions

None. Settled: the failed start stops the process (see the spec).
