---
status: approved
issue: 2399
author: olafkfreund
---

# Intent: an approved delegated task is delegated, not built here

## Problem

A task can ask for both plan review and delegation to the provider's coding
agent. When a person presses **Approve**, the web app sends
`auto_restart: true` and `approve-plan` starts a local build. It never looks at
`enableDelegation`. The issue was found by reading; a test now reproduces it.

The same test work found that "delegation" can still build locally by three
other routes, so fixing the Approve route alone would not be enough:

- `run.py --stop-after-planning` runs the coder when the plan already exists,
  which is the usual case after a review.
- A solo-mode task plans and builds in one session, before the stop.
- When the planner-only process exits 0, the process monitor sees pending
  subtasks and restarts it without the flag: a full local build. With no
  pending subtasks it records the task as `completed`, which starts the pull
  request and TFactory handover for a task with no code.

Two more routes build a delegated task locally: **Recover** with auto-restart,
and the start that follows spec creation when no review is asked for.

## Proposed outcome

- **O1.** Approving a delegated task with a restart hands it to the provider's
  agent, the same way Start does, and starts no local build.
- **O2.** A delegation planning run writes no code, with or without an existing
  plan, also in solo mode.
- **O3.** A planner-only run that exits cleanly is not restarted as a build and
  is not recorded or announced as completed.
- **O6.** A delegation that was declined or is finished is built locally, by
  Approve, Start and Recover, as #2400 does for Start.
- **O5.** After a delegation, or a failed one, the task does not show as a stuck
  local run, and neither Recover nor spec creation builds it.
- **O4.** The Approve button says what happened: delegated, or coding starts,
  or the delegation error.

## Affected users and systems

Projects on GitHub or GitLab with delegation on. The web portal, the
approve-plan API and MCP tools, Start and Auto-Fix (both use the runner).

## Constraints

- `dev` already holds #2394, #2373, #2397 and #2400. This change builds on them.
- Planning-only jobs in kubejob mode are left to #2408.
- No new setting, status, dependency or endpoint.
- Tasks without delegation behave as before.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

1. After approval a delegated task is delegated and goes to `backlog`. It is not
   built locally.
2. Recover ignores `autoRestart` for a delegated task.
3. A declined or finished delegation is built locally, by the rule #2400 merged.
4. Planning-only jobs in kubejob mode are left to #2408.
5. A delegated task is never both built and delegated, also when the flags
   change while spec creation runs. The task log says which happened.
6. Approve checks what can fail before it writes `in_progress`. No path leaves
   `in_progress` without a process.
