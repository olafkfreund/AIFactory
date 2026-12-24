---
status: approved
issue: 2472
author: olafkfreund
---

# Intent: no second worker on a task that waits in the build queue (#2472)

## Problem

A test on `dev` confirms the issue. A task waits in the local build queue.

- Auto-Fix for its issue, with delegation on, plans and assigns Copilot. The
  queue entry stays, so the local build starts too.
- Auto-Fix without delegation raises `already queued`. The route answers 404
  "Project not found".
- A confirmed apply-correction starts the QA fixer in the worktree. The queued
  build starts in the same worktree when a slot frees.

## Proposed outcome

- O1: Auto-Fix on a queued task hands nothing over and starts nothing. It
  answers `queued`. The build runs once.
- O2: A confirmed apply-correction on a queued task is refused with 409 and
  changes nothing. A preview still works.

## Affected users and systems

People who use Auto-Fix. TFactory hand-backs and the MCP
`task_apply_correction` tool.

Cost of O2: TFactory sends a hand-back once. A refused one is lost until a
person sends it by hand. Its files stay in the TFactory spec (`findings/`).

## Constraints

Use `keeps_queued_place` from #2442. No new mechanism, setting or table.

## Open questions

None open. Settled by the manager's recommendation on the owner's pre-approval
of 2026-12-23:

- Auto-Fix is a start, so it keeps the place, as Start does. Dispatch to Copilot
  stays the way to hand a queued task over.
- Apply-correction refuses. Dequeuing would drop a build nobody asked to drop.
  The owner can instead choose to store the correction for the queued build
  (see the spec, rejected for now).
- Out of scope, read from the code and not reproduced: apply-correction and
  Auto-Fix delegation on a task that is already running.
