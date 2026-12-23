---
status: approved
issue: 2363
author: olafkfreund
---

# Intent: a paused task is not merged

## Problem

A task paused for a person (`needs_input`, `approval_rejected`,
`plan_review`) is refused by `POST .../worktree/create-pr`, but
`POST .../worktree/merge` has no such check. The same module also has three
`resolve-*` routes that write the task's work into the project checkout, and
two of them commit a merge there; they have no such check either. One of those
two, `resolve-git-merge`, currently refuses every HTTP request because it
cannot parse the task id; making it work is not part of this task. Found by
reading the code; not reproduced against a running service.

## Proposed outcome

- **O1.** For each pause reason, the worktree merge route answers 409 and
  nothing is merged, neither through the pull request nor locally.
- **O2.** A task that pauses after the request arrived, but before the merge
  write, is refused as well.
- **O3.** The three `resolve-*` routes refuse a paused task, and none of them
  commits the merge of a paused task, whether it paused during the request or
  another task's request finds its merge in progress.
- **O4.** An unpaused task still merges, and `apply-correction` behaves as
  before.

## Affected users and systems

AIFactory web server: the portal's Merge button, the MCP `task_merge_pr`
tool and the MCP stdio merge proxy, which all call the same handler.

## Constraints

- Use the existing `paused_reason` helper; keep its set of reasons.
- Same status and body as create-pr: 409, `task is paused: <reason>`.
- A refusal discards no work: the task branch and worktree stay.
- No change to roles or access rules, no migration, no new setting.

## Open questions

None.
