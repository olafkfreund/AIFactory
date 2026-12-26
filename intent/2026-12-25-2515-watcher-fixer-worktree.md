---
status: approved
issue: 2515
author: olafkfreund
---

# Intent: The pull request watcher's fixers run in the task's worktree (#2515)

## Problem

The claim of #2515 holds on `origin/dev` (e94ed5de). Both fixers of the watcher
(review findings and merge conflicts) call `_run_fixer_limited(spec_dir)`, which
calls `_run_fixer_bg(spec_dir)`. The spec folder is in the main checkout and the
watcher's correction is not a hand-back, so the fixer's folder is
`spec_dir.parent.parent.parent`: the project itself. The push then runs in the
task's worktree. The fix lands in the main checkout and the pushed branch does
not get it. A conflict fixer runs away from the conflicted files. A test with a
fake fixer and local repositories reproduces this on `dev` with the #2503 and
#2502 branches applied.

## Proposed outcome

- **O1.** Both watcher fixers run in the task's worktree. A review fix is
  committed there and reaches the pushed branch.
- **O2.** The main checkout is not edited and gets no commit.
- **O3.** Without a worktree no fixer starts, nothing is rebased, and the log says
  why.
- **O4.** A fixer that does not report a fix, or leaves the branch, gets nothing
  pushed, then or later.
- **O5.** A replayed commit keeps its message and author, and the server adds no
  env file.

## Affected users and systems

Projects whose pull requests the built-in reviewer watches. The web server, the
QA fixer, the task's worktree and its branch on `origin`.

## Constraints

- A fixer never runs in or commits to the main checkout.
- No commit of the task is lost, and a failed fix is never pushed.
- A paused task publishes nothing.
- #2503 and #2502 merge first; reuse the worktree helpers of #2503.
- No new route, setting, table or dependency.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23: a task
without its own worktree (built as a Kubernetes Job) gets no automatic fix: the
watch ends and a person has to fix the pull request. Building a worktree for it
is a separate piece of work.
