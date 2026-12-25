---
status: approved
issue: 2435
author: olafkfreund
---

# Intent: a task held by the content scan is not delegated

## Problem

The content scan holds a task when the spec or the repository looks like it
carries a prompt injection. A person has to look before anything goes on.
Delegation does not respect that hold. The plan comment can be posted to the
issue and Copilot can be assigned before anyone looked.

This happens with both build backends, for two reasons:

- `question_guards.paused_reason` does not list `injection_scan`. With the
  `kubejob` backend the control state holds that reason, and it is let through.
- In subprocess mode the control state never holds it. The coder writes the
  reason into `implementation_plan.json`, and the worktree sync removes it from
  the source copy. The list alone does not fix this.

The same gap lets merge, pull request and manual Copilot dispatch requests
through for a held task.

## Proposed outcome

- **O1.** A planning run that ends in a scan pause posts no comment and assigns no agent, in subprocess mode, also after the worktree sync.
- **O2.** A held task is not delegated, and merge, pull request and dispatch requests answer 409, in both modes.
- **O3.** After a person approves, the delegation runs and posts the plan. A board move or Recover alone does not release the hold. An approval does not cover a warning that appeared after it.
- **O4.** With `kubejob`, a flagged task stays held until a person approves it (Recover, then approve-plan). Removing the flagged content does not release it. In subprocess mode a cleaned task is released by its own next scan.

## Affected users and systems

People who delegate issues or approve held tasks. The AIFactory web server and
the verdict file of the content scan.

## Constraints

- No new setting or service. New stored values: the hash of the spec and of the
  scan verdict a person approved, and a hash of the matched files in the verdict.
- Recover must keep working on a held task.
- The scan's patterns and the coder's gate do not change.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- `approve-plan` keeps refusing a control state of `injection_scan`. An existing
  test pins that (#2262). The path there is Recover, then approve-plan.
- The board is not changed. It has no approve button for a scan pause today.
- The web server does not scan again to release a `kubejob` task. Its tree can
  differ from the Job's tree, so a rescan could clear a real warning.
- A missing `spec.md` can be approved. An unreadable one matches no approval.
- A task flagged and built before this change needs Recover, then approve-plan.
