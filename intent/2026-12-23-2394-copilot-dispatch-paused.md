---
status: approved
issue: 2394
author: olafkfreund
---

# Intent: a paused task is not handed to GitHub Copilot

## Problem

A task paused for a person can still be given to GitHub Copilot. Copilot then
works on it and opens its own pull request. Two paths do this. Each was run in
a test with a fake GitHub, not against a live service.

- `POST /{task_id}/dispatch-to-copilot` assigns Copilot to a task paused for
  `needs_input` or `plan_review`. It answers 200.
  (`approval_rejected` and an unreadable state already answer 409.)
- The delegation runner (Start and Auto-Fix with delegation on) has no pause
  check. It starts a planner for a task that is already paused, and assigns
  Copilot when the planner stopped to ask a person.

A related fault shows up once the check exists. Approving a plan clears the
`plan_review` pause only when the task has a plan file. Without one the task
keeps the pause after it was approved.

## Proposed outcome

- **O1.** Dispatching a paused task answers 409. Nothing is sent to GitHub and
  the task's state does not change.
- **O2.** Delegation starts no planner for a task that is already paused. Auto-Fix
  records no queue entry for it.
- **O3.** When the planner that delegation waited for has stopped to ask a
  person, delegation posts no plan comment and assigns no Copilot. The same
  holds for a pause written while the comment is posted.
- **O4.** An approved plan leaves no `plan_review` pause, with or without a plan
  file. A later Start (without auto-restart) delegates the task. The portal's
  Approve button asks for auto-restart, which builds locally; that is older
  behaviour and is not changed here.
- **O5.** Unpaused tasks are dispatched and delegated as today.
- **O6.** Answering the planner's question resumes a delegated task: Copilot is
  assigned and the pause is cleared. A new question in that run stops it again.

## Affected users and systems

People who use Copilot dispatch, delegation, plan approval or task questions. The AIFactory web
server.

## Constraints

- Use the existing guard, `question_guards.require_unpaused`. No new state or
  setting. An unreadable state counts as paused.
- A pause written after GitHub has the request is not stopped.

## Open questions

None. Settled while writing the spec:

- Delegation and review-before-coding. Decided by the manager under the owner's
  delegation of 2026-12-23: traced in the code, and the fix must not strand a
  delegated task whose plan was approved. O4 is the result.
- When the delegation run does not wait for its planner (kubejob backend, or a
  queued build), a later question cannot be seen. O3 covers only a planner the
  request waits for. The rest is a separate fault (see the spec, Known faults).
