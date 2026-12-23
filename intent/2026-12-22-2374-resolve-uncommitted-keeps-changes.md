---
status: approved
issue: 2374
author: olafkfreund
---

# Intent: resolve-uncommitted keeps the work it did not merge

## Problem

`POST /{task_id}/worktree/resolve-uncommitted` (the portal's Merge button runs
it when uncommitted files overlap the task branch) stashes every uncommitted
change in the project checkout, untracked files included, writes back only the
overlapping files, then drops the stash. Everything else is gone, and the
route answers success.

Reproduced on temporary repositories, with the route called in process and a
stub in place of the AI, on PR #2375's head and on released `main`:

- unrelated tracked edits, untracked files, staged additions, renames,
  deletions, mode changes and symlinks are gone or reverted;
- a file whose AI merge failed is reverted to `HEAD`, also with success false;
- staged content of an overlapping file is gone;
- an untracked overlapping file reaches the AI as empty, then is overwritten;
  so does a file that is not UTF-8;
- a file deleted locally, or deleted on the task branch, is written anyway;
- a symlink in the way of an overlapping file is replaced by a regular file;
- an edit made to an overlapping file during the AI call is overwritten;
- a stash pushed by someone else during the call is dropped instead of ours;
- a renamed overlapping file, or one with a space in its name, is not seen as
  overlapping, so it is discarded with the rest.

On released `main` the drop is in a `finally`, so a cancelled or failed
request drops the stash too. PR #2375 keeps the stash there, but the checkout
is still left at `HEAD` until someone finds the stash, and `git stash pop`
then fails if a merged file was already written.

## Proposed outcome

- **O1.** Every tracked, staged, untracked and ignored file the route did not
  merge is byte, mode and link identical before and after, and the index and
  stash list are unchanged, whether the request succeeds, refuses or fails. If
  the server dies while one merged file is being published, that file may be
  missing from its path, with the original kept at a logged place.
- **O2.** A file the route cannot merge safely is left as it was and named in
  the response with the reason.
- **O3.** The response says `success: false` whenever an overlapping file was
  not merged, and when the overlap could not be computed.
- **O4.** Each file the route replaced is kept, unmodified, at a place named in
  the response and the server log.
- **O5.** The pause guards of #2375 still refuse on entry, before the first
  write and before each later write.

## Affected users and systems

Portal users who click Merge with uncommitted changes in the project checkout;
`apps/web-server` only. The only caller found is the frontend; no CLI or MCP
tool calls the route.

## Constraints

- Builds on PR #2375 (same route). Its pause behaviour must keep working.
- No new dependency. No git hook, filter or merge driver may run that does not
  run today (#1761).

## Open questions

Each has a recommendation, detailed in the spec.

1. Stash less, or not at all? Recommended: not at all.
2. Keep the replaced files? Recommended: yes, moved under `.aifactory/`.
3. Is a partly merged request a success? Recommended: no.
4. One unmergeable file: refuse it, or the whole request? Recommended: it.
5. Other routes with the same loss: here or follow-up? Recommended: follow-up.
6. Hotfix for `main`? Recommended: no separate hotfix, release soon after merge.
7. May a server death during publishing leave that one path empty, so that no
   concurrent save is ever overwritten? Recommended: yes.
