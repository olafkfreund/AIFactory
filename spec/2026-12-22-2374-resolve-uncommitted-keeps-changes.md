---
status: draft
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
   `success: false`. A task path overlaps when it is in the change list (a
   renamed entry counts under both names), or when something on disk at that
   path, or in the way of it, is not tracked in `HEAD` (status does not list
   ignored files).
3. Refuse, per file and without writing: unmerged or renamed/copied entries;
   missing locally; ignored or obstructing; not a regular file, or a parent
   directory that is a symlink; on the task side anything but a `100644` or
   `100755` blob in `ls-tree` (absent, symlink, directory, submodule); the same
   on the base side, except absent; a failed git read; local, task or base not
   UTF-8.
4. `require_unpaused`, then save the exact bytes of every mergeable file in one
   tree under `refs/aifactory/backup/<task_id>/<uuid>` (`hash-object -w
   --no-filters`, a temporary `GIT_INDEX_FILE`, `write-tree`, `update-ref`).
   No commit, so no git identity is needed. No ref, no write. Log the ref.
5. For each file: AI merge with the saved bytes as the local side;
   `require_unpaused` (also when the call raised); reject a failed or empty
   result (empty while local and task are not). Publish without ever writing
   over the live file: write the result to a temporary file beside it;
   `os.rename` the live file to a second name beside it; if that file is not a
   regular file with the saved bytes and mode, someone changed it, so put it
   back; otherwise `os.link` the temporary file to the path, which fails if
   anything has appeared there, and then remove the second name. Putting back
   uses `os.link` too, so it never overwrites; if it cannot, the second name is
   kept and reported.
6. No stash, no drop, no index write. Staged content stays staged.
7. Keep #2375's last `require_unpaused` after the loop.

### What the user sees and how to recover

| Case | Response | Checkout | Recovery |
| --- | --- | --- | --- |
| all merged | 200; `resolved`, `backupRef` | merged files changed | restore from the ref |
| a file refused, failed or changed meanwhile | 409; `error` names each file, reason, merged files, ref | that file untouched | merge it by hand |
| task paused before the first write | 409 `task is paused: ...; your uncommitted changes are untouched` | untouched | answer the question, retry |
| paused after a write | 409 with merged files and ref | only those changed | restore from the ref if wanted |
| status or diff fails, or no ref | 409 | untouched | fix the repository |
| publish fails, or the file changed | 409 naming the file (and the kept second name) | theirs is kept | retry |
| exception, cancel, server death | 500 or no answer | each file old or merged; a death between the two publish calls leaves one path empty with the file beside it | rename it back, or use the ref (in the log and `git for-each-ref refs/aifactory/backup`) |

Restore one file, byte for byte: `git cat-file blob <ref>:<path> > <path>`
(`git restore` would run checkout conversions and smudge filters).
Delete a copy: `git update-ref -d <ref>`.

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
- **No backup ref.** A bad or truncated AI answer would replace the only copy.

## Choices for the open questions

1. Never stash: nothing is taken out, so nothing has to be put back.
2. One ref per request: about 20 lines, survives death, independent of the
   stash list. Not deleted automatically.
3. Partial is `success: false`: the caller must not merge on.
4. Refuse the single file: the others are independent.
5. Follow-up issues (below): different code paths, each needs its own design.
6. No hotfix branch.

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
- A program that already holds the file open can still write into the old
  inode between the comparison and its removal (no AI call or `await` there).
  A hostile local process swapping parent directories is out of scope.
- Publishing gives a new inode (hard links break, extended attributes are
  lost). A file system without hard links refuses the merge for that file.
- Backup refs keep file content (untracked too) in the object database until
  deleted. A plain push does not send them; `git push --mirror` would.

## Verification

- O1: whole-checkout comparison (every file, mode, link, index file bytes,
  stash commit ids) across success, AI failure, refusal, exception, cancel and
  a killed child process.
- O2: one test per refusal case.
- O3: partial, total failure and failing `git diff` answer 409.
- O4: the documented `cat-file` command gives back the previous bytes, and the
  logged ref equals the response's.
- O5: the rewritten and unchanged tests in `test_merge_paused_guard.py`.
