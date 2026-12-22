---
status: approved
issue: 2380
intent: intent/2026-12-22-2380-cli-merge-keeps-changes.md
---

# Spec: a command-line merge keeps uncommitted work

## Evidence

Temporary repositories and HOME, git 2.56.1, at 0519c0db. "Lost" means gone from
the checkout and, unless noted, not recoverable from the saved changes.

| Case | Today | Plain `git checkout` + `merge --no-ff` |
|---|---|---|
| Unrelated unstaged edit, untracked file, deletion, mode change; success | lost, reported ok | kept |
| Unrelated staged change or rename; success | lost, reported ok | merge refused, kept |
| Overlapping unstaged, staged, untracked, mode, rename; success | lost, reported ok | refused, kept |
| Overlapping file deleted locally | file restored, deletion lost | same |
| Conflict, or failed checkout | files kept, staged content of a partly staged file lost | kept |
| Failed `stash pop` | left only in the saved changes | no stash |
| Ctrl-C or kill at checkout or merge | left only in the saved changes (after the merge too) | untouched |
| Somebody else's entry saved during the merge | discarded | no stash |
| User's merge in progress, resolved and staged | resolution and merge lost, reported ok | refused by git |
| Same, unresolved | kept | kept |
| `merge.autostash=true`, overlapping edit | stashed first | exit 0 with conflict markers unless `--no-autostash` |
| Ignored file the branch tracks | overwritten | overwritten, also with `--no-overwrite-ignore` (#2381) |
| Overlapping edit on an assume-unchanged file | lost | refusal printed, edit still lost (skip-worktree: kept) |
| Staged edit equal to the base branch's file, started from another branch | stashed and dropped | switch absorbs it, gone from the original branch |
| Untracked `.aifactory-security.json` | deleted before the merge | kept or refused |
| Staged `.aifactory/` file, `no_commit`, nothing to merge | unstaged | unstaging code runs anyway |
| `delete_after` with a failed merge | branch and worktree kept | same |

AI conflict resolution on diverged branches (`_resolve_git_conflicts_with_ai`,
AI stubbed): an uncommitted edit or untracked file at any path the task changes
is overwritten and success is reported. It does not use the stash.

Parallel waves: the task worktree has an uncommitted `.gitignore` block that
the factory added, and a child branch commits the same block. Today the merge
succeeds; plain git refuses it, even though the content is identical.

## Design

Plain refusal is enough for `merge_worktree` except for the items below.
Also before the checkout: refuse assume-unchanged or skip-worktree paths the
switch or task touches, and refuse any staged change when the base is not the
current branch.

1. `core/worktree.py`, `_do_merge_locked`: remove the stash, and remove the
   deletion of `.aifactory-security.json` and `.aifactory-status`.
2. Refuse before anything when `MERGE_HEAD` exists. After a failed merge run
   `git merge --abort` only if `MERGE_HEAD` now exists, so only our own merge
   is undone. Merge with `--no-autostash`.
3. Before the checkout, refuse when a locally deleted path is one the branch
   switch or the task changes: git restores it silently. Git handles every
   other overlap itself.
4. On failure print git's own message, which lists the files, plus "commit or
   move these files, then run the merge again".
5. Unstage ignored and `.aifactory` files only when a merge is pending
   (`MERGE_HEAD`). A `--no-ff` merge starts only with a clean index, so then
   every staged file came from the merge.
6. AI conflict resolution: a helper refuses when a merge is in progress or
   `git status --porcelain --untracked-files=all --ignored` reports any of the
   paths it may write, or a path is or lies under a symlink, is hard-linked, or
   is marked assume-unchanged or skip-worktree. It runs for all paths before anything is written (then
   `--merge` fails with no fallback) and again for each path just before its
   write (then that file is listed as unresolved). Staging uses literal
   pathspecs.
7. Parallel waves: before a wave, commit `.gitignore` in the build tree when
   its only difference from `HEAD` is the factory's own appended block.

What users will notice: a merge is refused, with file names, where it used to
succeed by throwing local changes away. That includes any staged change (git
requires a clean index for this merge) and an uncommitted `.gitignore` that the
task also changes, common right after project setup. Unrelated unstaged and
untracked work no longer blocks and is no longer lost. After a refused merge on
a different base branch, the checkout stays on that branch, as today.

## Alternatives rejected

- Keep the stash and pop with `--index`: pop conflicts, leaves work hidden on
  interruption, and addresses the entry by position.
- Reuse the publish code of #2374: it is inline in a web-server route, which
  the backend does not import; moving it is more than this needs.
- Refuse any dirty checkout: blocks merges git can do safely.
- `--no-overwrite-ignore`: had no effect with `--no-ff`.

## Risks

- #485 returns as a refusal: its test asserts that a dirty overlapping
  `.gitignore` is overwritten, and changes to assert the refusal.
- Parallel waves with other uncommitted overlap in the build tree now fail the
  child merge and redo the subtask serially: slower, nothing lost.
- An edit made between the last check and the write in the AI path is still
  overwritten (a very short window).
- `git merge --abort` can, in rare cases, fail to restore uncommitted changes
  made while the merge was conflicted.

## Open decisions

1. `.gitignore` in a user's checkout: refuse (recommended; it is their file) or
   merge the two versions automatically.
2. Parallel waves: commit the factory's block (recommended) or stop writing it
   into a tracked file (wider change).
3. AI path in scope here (recommended; same command, same loss) or a new issue.
4. The two generated files: stop deleting them (recommended) or delete only
   when untracked.

## Verification

Each test compares the whole checkout before and after: files, modes, index
entries, stash ids, branch, pending merge.

- O1: the matrix above through `merge_worktree` and `merge_existing_build`.
- O2: overlap, staged, deleted and merge-in-progress cases return failure and
  name the files.
- O3: interrupt at checkout and at merge.
- O4: `delete_after=True` with a refusal and with a conflict.
- O5: unrelated dirty success; nested build-tree and child merge.
