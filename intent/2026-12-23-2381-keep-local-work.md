---
status: approved
issue: 2381
author: olafkfreund
---

# Intent: no other path discards local work in a project checkout

## Problem

#2374 and #2380 stopped two actions from dropping uncommitted work. Issue #2381
lists six more places. After tracing them:

1. **Merges overwrite ignored files.** When the task branch adds a file that
   exists locally and is ignored (a `.env`, a local config), git replaces it
   without a word. Reproduced for the two web merge routes' command and for the
   command-line merge.
2. **After "resolve uncommitted changes" the merge still refuses**, because the
   merged files are not committed. Nothing is lost, but the user sees only
   "Merge failed" with a reference number.
3. **A failed pull wipes a project cloned from a URL.** Any failure, a network
   error included, runs `reset --hard` and `clean -fd`. This runs from the
   5-minute issue poll. It also drops local commits, and a local task merge is
   exactly that: a commit that is never pushed.
4. **The self-heal rollback wipes the user's checkout** in a `--direct` build
   when `AIFACTORY_SELF_HEAL` is on (off by default) and a subtask fails.
5. **A failed squash loses the staged/unstaged split.** Ruled out: the route
   refuses to start unless the checkout is clean.
6. **`resolve-git-merge` writes without checking the file again.** The same gap
   is in the reachable resolve-conflicts route: an edit saved while the AI
   works is overwritten.

## Proposed outcome

- **O1.** A local merge that would replace an ignored or untracked local file is refused, names the file, and changes nothing.
- **O2.** After uncommitted changes are merged with the task's, the user is told which files to commit before merging again.
- **O3.** Updating a project cloned from a URL never removes local commits, uncommitted changes, untracked files or ignored files.
- **O4.** A self-heal rollback never touches a checkout that is not the build's own worktree.
- **O5.** A failed squash leaves commits, index and files as they were.
- **O6.** A conflicted file edited while the AI resolves it keeps that edit, and is reported as not resolved.

## Affected users and systems

AIFactory web-server and command line; anyone who works in a project checkout
that AIFactory also merges into, polls or builds in.

## Constraints

- Registering a project whose clone already exists and is dirty must still
  succeed (#738).
- Refuse rather than move or back up a user's file.
- No stash. No new dependency, no migration, no new setting.
- The pause checks of #2363 stay at the same points.

## Open questions

None.
