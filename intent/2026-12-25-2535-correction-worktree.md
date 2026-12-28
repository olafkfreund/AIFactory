---
status: approved
issue: 2535
author: olafkfreund
---

# Intent: a correction never runs its fixer in the main checkout

## Problem

Checked on `origin/dev` with #2515 applied, with tests (fake agent, real git).

1. `apply-correction` with a source other than `human_review` and no
   `tfactory_task_id` runs the QA fixer in the project's main checkout, in-pod
   and as a Job. The MCP tool `task_apply_correction` sends exactly this shape.
2. A TFactory hand-back in-pod does the same when the task has no worktree (or
   only a plain folder), and can check the task branch out in the main checkout.
3. The second claim of the issue is only partly true. The server itself commits
   a hand-back fix after the assertion guard, not before. But the fixer commits
   on its own, and those commits stay on the task branch when the fixer fails or
   the guard refuses, so a later merge or push carries them. The server also
   publishes when the guard could not run (`skipped`).
4. A hand-back also publishes what earlier work left uncommitted in the
   worktree, such as a test weakening that a Request Changes guard had refused:
   it takes its baseline from that tree and then stages everything.

## Proposed outcome

- **O1.** A confirmed correction from any source runs its fixer in the task's
  worktree, or in a Job's own clone for a hand-back, or is refused with a reason
  before anything is written.
- **O2.** A hand-back that fails, or whose guard refuses or cannot run, leaves no
  commit and no file of the fix on the task branch, and the work is not lost. An
  in-pod hand-back never publishes work that was in the worktree before it.
- **O3.** A correction from another source is committed and pushed by the server
  only after the guard passed, like Request Changes.

## Affected users and systems

TFactory hand-backs, MCP and API callers of `apply-correction`. Tasks without a
local worktree (removed, or never created) with an in-pod fixer now get a 409.
In the production manifests read on 2026-12-27 (local `factory-gitops` checkout:
`AIFACTORY_FORBID_INPOD_AGENTS=true`, no `AIFACTORY_CORRECTION_BACKEND`) every
confirmed in-pod correction is already refused, so this 409 changes nothing
there.

## Constraints

No new setting or dependency. #2515 merges first; its helpers are reused.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- A TFactory hand-back without a worktree is refused too when the fixer is
  in-pod. Creating a worktree for it is not part of this change.
- Uncommitted work in the worktree is set aside with #2515's `_set_aside`
  before an in-pod hand-back fixer starts, also when that fixer then changes
  nothing. A refused fix is set aside the same way. Nothing is deleted.
