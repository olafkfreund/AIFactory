---
status: approved
issue: 2374
intent: intent/2026-12-22-2374-resolve-uncommitted-keeps-changes.md
---

# Spec: resolve-uncommitted never stashes

## Design

All in `resolve_uncommitted_conflicts`
(`apps/web-server/server/routes/worktree_merge.py`). The stash exists only to
hand the local content to the AI; the working file already holds it. So:

1. Entry checks and branch lookup stay.
2. Resolve `HEAD` and the task ref to commit ids once; every later read uses
   them. List changes with `git --no-optional-locks status --porcelain=v1 -z
   --untracked-files=all --find-renames` and task files with `git diff
   --name-only -z --no-renames base...task`, both `check=True`. A failure is
   `success: false`. A task path overlaps when any of these holds:
   it is in the change list (a renamed entry counts under both names);
   something is on disk there that `HEAD` does not track (status does not list
   ignored files); a directory is there holding anything untracked, ignored
   files included (`git ls-files --others`); or a parent on disk is not a
   directory and is changed or untracked.
3. Refuse, per file and without writing: unmerged or renamed/copied entries;
   missing locally; ignored or obstructing; not a regular file, or a parent
   directory that is a symlink; on the task side anything but a `100644` or
   `100755` blob in `ls-tree` (absent, symlink, directory, submodule); the same
   on the base side, except absent; a failed git read; local, task or base not
   UTF-8.
4. For each file: read its bytes and mode; AI merge with them as the local
   side; `require_unpaused` (also when the call raised); reject a failed or
   empty result (empty while local and task are not).
5. Publish by moving, never by writing over or deleting the user's file. The
   kept place is `.aifactory/replaced/<task_id>/<uuid>/<path>` (project level,
   so deleting the task does not delete it). Write the result to a temporary
   file beside the target; log the two paths; `os.rename` the live file to the
   kept place; if what was moved is not a regular file with the bytes and mode
   read in 4, someone changed it, so put it back; otherwise `os.link` the
   temporary file to the path, which fails if anything has appeared there.
   Putting back links the kept file to the path (renames it where links are not
   supported), and only when the path is empty; otherwise it stays in the kept
   place and is named. The kept file is never deleted. A writer that still holds
   it open writes into the kept file.
6. No stash, no drop, no index write. Staged content stays staged.
7. Keep #2375's last `require_unpaused` after the loop.

### What the user sees and how to recover

| Case | Response | Checkout | Recovery |
| --- | --- | --- | --- |
| all merged | 200; `resolved`, `keptIn` | merged files changed | copy from the kept place |
| a file refused, failed or changed meanwhile | 409; `error` names each file, reason, merged files, kept place | that file as its owner left it | merge it by hand |
| task paused before any file was moved | 409; bare `task is paused: ...` on entry, after the AI step `...; your uncommitted changes are untouched` | untouched | answer the question, retry |
| paused after a file was published | 409 with merged files and kept place | only those changed | copy from the kept place if wanted |
| status, diff or the kept directory fails | 409 | untouched | fix the repository |
| publish fails | 409 naming the file | original put back, or kept and named | retry |
| exception, cancel | 500 or no answer | each file old or merged | kept place is in the log |
| server death | no answer | as above; a death between the move and the link leaves one path empty; maybe one temporary file | move the file back from the kept place (logged before the move) |

Recover without overwriting: `cp -p <kept>/<path> <path>.recovered`, compare,
then replace the file yourself.

### Callers

- Frontend (`useTaskDetail.ts` `unifiedMerge`): a 409 shows `error` and stops;
  `apiRequest` drops `data`, so the file names must be in `error`. A success
  reloads the preview and continues. No change needed. Today a partial failure
  returns 200 and the flow continues; with `success: false` it stops.
- No MCP or CLI caller. `openapi.yaml` carries the docstring: regenerate it.

Existing limit, not changed: the merged files stay uncommitted, so the merge
step that follows still refuses them ("would be overwritten by merge",
reproduced on the unfixed code). The user commits, then merges. Follow-up.

### PR #2375 guards

Same calls at the same points (entry, after the branch lookup, after each AI
call, after the loop). The second stash push and its guard disappear with the
stash. Some tests in `test_merge_paused_guard.py` assert stash contents or
trigger on the stash command, so they cannot pass unchanged: the three stash
tests become "the checkout is untouched" tests, and
`..._does_not_retry_the_stash...` is removed with the code it covers.

## Alternatives rejected

- **Stash only the overlapping paths.** Still removes work from the checkout
  first: a death leaves it at `HEAD`, untracked and staged state need
  `-u`/`--index` handling, and `stash@{0}` still shifts when anyone else
  stashes.
- **Restore the rest before dropping.** `stash pop` or per-path checkout must
  rebuild index, renames, deletions, modes and untracked files (third parent),
  conflicts with the files just written, and does nothing about a death.
- **Keep the stash instead of dropping.** Nothing is lost for good, but the
  checkout is still emptied and success is still claimed.
- **Refuse when anything else is uncommitted.** Safe, but makes the route
  useless in the normal case.
- **No kept copy.** A bad or truncated AI answer would replace the only copy.
- **A git ref holding the originals.** More plumbing, cannot hold a write made
  through an open handle, and `git restore` runs smudge filters.
- **Copy, then `os.replace`.** See choice 7.
- **Atomic exchange (`renameat2`).** Keeps the path and the displaced file, but
  is Linux-only and needs `ctypes`; use it if choice 7 is refused.
- **Publish the proposal beside the file and let the user apply it.** No race at
  all, but the route would no longer resolve anything.

## Choices for the open questions

1. Never stash: nothing is taken out, so nothing has to be put back.
2. Move the replaced file under `.aifactory/replaced/`: it is the file itself,
   so bytes, mode and late writes survive; no git plumbing; recovery is `cp`.
   Never deleted automatically.
3. Partial is `success: false`: the caller must not merge on.
4. Refuse the single file: the others are independent.
5. Follow-up issues (below): different code paths, each needs its own design.
6. No hotfix branch.
7. Accept the empty path after a death between move and link. The other order
   (copy, then `os.replace`) keeps the path but destroys a save that lands just
   before the replace; a misplaced file is recoverable, that save is not.

## Other places with the same loss

| Place | What is lost | Evidence | Where |
| --- | --- | --- | --- |
| `core/worktree.py` `merge_worktree` (CLI `--merge`, interactive finalise; no web caller found) | same: `stash -u`, merge, drop; all uncommitted work | reproduced | follow-up, high priority |
| `project_workspace_service.py`: after a failed `pull --ff-only`, `reset --hard` + `clean -fd` | uncommitted work in a git-URL project's checkout | read | follow-up |
| `agents/checkpoint.py` rollback (`AIFACTORY_SELF_HEAL`, off by default) in `--direct` builds | same commands on the user's checkout | read; reachability not traced | follow-up |
| merge and resolve-conflicts routes: `git merge` | ignored files the branch adds are overwritten | reproduced with `git merge` | follow-up (`--no-overwrite-ignore`) |
| `routes/git.py` squash failure: `reset ORIG_HEAD` | staged versus unstaged state | read | minor, same follow-up |
| `resolve-git-merge` | writes without rechecking the file | read; unreachable over HTTP (#2373) | with #2373 |
| task-worktree discard/remove, merge-blocker unlink | intended deletions, or generated files | read | none |

`mutation_ledger.rollback_to` and `recovery.rollback_to_commit`: no caller
found by grep.

## Related issues

- #2372: not touched; this design reads no `MERGE_HEAD`.
- #2373: not touched; `resolve-git-merge` is unchanged.

## Risks

- Unrelated changes now stay, so a later `git merge` may refuse where it used
  to run over a wiped checkout (staged changes block a merge commit). That is
  an honest refusal.
- Running the route again before committing merges the merged text again (a
  new ref keeps the previous one).
- Between the move and the link the path does not exist; a program reading it
  then sees no file. A hostile local process swapping parent directories is out
  of scope.
- A published file is a new inode (hard links break, extended attributes stay
  with the kept one). Where hard links are not supported the file is put back
  and reported.
- Kept files accumulate, and hold file content (untracked too), until deleted.
  `.aifactory/` must stay out of git; `git clean -x` would remove it.

## Verification

- O1: whole-checkout comparison (every file, mode, link, index file bytes,
  stash commit ids) across success, AI failure, refusal, exception, cancel and
  a killed child process.
- O2: one test per refusal case.
- O3: partial, total failure and failing `git diff` answer 409.
- O4: the kept file has the previous bytes and mode; a write through a handle
  opened before the move lands in it; the logged place equals the response's.
- O5: the rewritten and unchanged tests in `test_merge_paused_guard.py`.
