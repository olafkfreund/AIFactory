---
status: approved
issue: 2373
author: olafkfreund
---

# Intent: resolve-git-merge works, and only on the task's own merge

## Problem

`POST /{task_id}/worktree/resolve-git-merge` answers `Invalid task ID format`
to every qualified id (`project_id:spec_id`), which is all the web app sends.
It checks the whole id as a spec id, and the colon fails that check. The web
app calls this route when a merge is already open in the project checkout, so
a conflicted merge cannot be resolved there. A bare spec id does pass the
check; an existing test drives the route that way.

The code behind that check is not safe to switch on as it is:

- It reads no pause.
- It does not check whose merge is open. It would resolve and commit a merge
  a person started by hand, or one of another task.
- With no merge open, it still resolves any conflicted files in the project
  checkout.
- It takes the first project that has the spec id, not the one in the task id.
- It reads `.git/MERGE_HEAD` as a literal path, so it misses merges in a
  linked worktree.

## Proposed outcome

- **O1.** A qualified task id is accepted, and the project named in it is used.
- **O2.** A conflicted merge of this task's branch is resolved and committed.
- **O3.** A paused task answers 409 and no file, index or commit is changed, also when the pause
  lands during the AI step.
- **O4.** A merge of anything else, or one with no unmerged files, answers 409
  and no file, index or commit is changed. A merge replaced during the request is not written to.
- **O5.** With no merge open, the route answers 409 and changes no file, index or commit.
- **O6.** A conflicted file with no markers is never committed with one side's
  change dropped, and a non-ASCII file name resolves.
- **O7.** The answer is a success only if the merge is committed.

## Affected users and systems

People who merge a task from the web app. The registered project checkout.

## Constraints

- Reuse the guards of `resolve-conflicts` (#2363). No new state or setting.
- Do not discard a person's edits or their merge.
- #2372 changes other lines of the same file (preview and abort-merge). This
  change leaves those lines alone.

## Open questions

None.

Settled. Decided by the manager under the owner's delegation of 2026-12-23:

1. The route finishes only a merge whose `MERGE_HEAD` is the current tip of
   this task's branch, in the project checkout, and that still has unmerged
   files. Anything else is refused with 409 and no file, index or commit is changed.
2. Bare ids are refused, as in `resolve-conflicts`.

So a merge inside the task worktree, and conflicted files with no merge open,
are no longer handled.
