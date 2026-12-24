---
status: approved
issue: 2380
author: olafkfreund
---

# Intent: a command-line merge keeps uncommitted work

## Problem

`--merge` sets the checkout's uncommitted changes aside before merging and
discards them when the merge succeeds, so work the merge never used is lost
while success is reported. A failed or interrupted run can leave it only in the
saved-changes list, lose what was staged, discard an entry that was not its own,
or undo a merge the user had in progress. The AI conflict resolution that
`--merge` uses on diverged branches writes files without looking for local
changes.

## Proposed outcome

- **O1.** After a command-line merge, successful or not, every uncommitted
  change it did not have to touch is as before: files, modes, staged content,
  saved changes, and a merge already in progress.
- **O2.** When the merge would replace or undo local work present when it
  starts, it changes no file, names the files, says what to do and reports
  failure. A file edited while the merge runs is left as edited and reported.
- **O3.** A run stopped with Ctrl-C or killed leaves the uncommitted work where
  the user left it.
- **O4.** The task branch and worktree are not deleted when the merge did not
  happen.
- **O5.** Merges that git can do beside unrelated uncommitted changes still
  succeed, and parallel build waves still merge.

## Affected users and systems

Users of `--merge` and of the merge choice after a build; parallel wave builds,
which share the same merge function.

## Constraints

- No new dependency. No change to the web merge routes.
- A refusal is better than a guess about which version the user wants.
- Ignored files that a plain `git merge` overwrites are #2381.

## Open questions

The decisions for the approver are listed in the spec under "Open decisions".
