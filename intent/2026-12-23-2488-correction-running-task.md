---
status: approved
issue: 2488
author: olafkfreund
---

# Intent: no correction next to a running build (#2488)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Problem

A confirmed `apply-correction` (the TFactory hand-back) starts the QA fixer in
the task's worktree. #2472 refuses it when the task waits in the build queue,
not when the task is running. Both agents then change and commit the same files.
Confirmed on `dev` by a route test: in memory, with the durable store, and with
a build owned by another replica.

## Proposed outcome

- **O1.** A confirmed correction for a running task is answered 409 and changes
  nothing, and TFactory sends it again later.
- **O2.** A preview, and a correction on an idle task, work as before.
- **O3.** The PR verdict watcher starts no fixer, rebase, push or merge while a
  build of its task runs. On an idle task it works as before.

## Affected users and systems

The `apply-correction` route, its MCP proxy, TFactory hand-backs, and the PR
endgame (its fixer and conflict fixer call `apply_correction` directly).

## Constraints

Keep the rules of #2095, #2178, #2472, #2476 and #2484. No new setting, table
or service. No change in TFactory.

## Open questions

None. Settled by the manager:

- TFactory retries a 409 only when its text holds "waits in the build queue".
  So one message says "running or waits in the build queue" for both cases.
- Two corrections at once, and a Start after a fixer began (route or endgame
  fixer), are not part of this task. They need a per-task fixer claim. File a follow-up.
