---
status: draft
issue: 2419
tiers:
  1: "standard - local change in one function and one helper, with a real submodule and rollback tests"
  2: "light - two documentation entries"
reviewers:
  - agy  # plan review, before approval
  - agy  # diff review; Claude implements
files:
  - plan/2026-12-23-2419-merge-replaced-paths.md
  - apps/backend/core/workspace/merge.py
  - tests/test_cli_merge_replaced_paths.py
  - tests/test_cli_merge_not_a_file.py
  - apps/backend/README.md
  - CHANGELOG.md
dependencies: []
---

# Plan: take over a submodule only the task moved, and a file it made a folder (#2419)

## Why

Both cases need a conflict in another file, so that the merge goes through
`_resolve_git_conflicts_with_ai` (`apps/backend/core/workspace/merge.py`).
Reproduced on dev (6a431611) with temporary repositories.

1. A submodule only the task moved reaches `_checkout_from_ref`, which refuses
   any folder: "a folder is in the way". The other files are staged and the old
   commit stays. A person who then commits loses the task's submodule change.
2. A task that replaces file `f` with folder `f/`: `_local_changes` sees a file
   where a folder is needed and refuses the whole merge.

Also found while testing: when every new name under `f/` is one git quotes
(non-ASCII), the merge deletes `f` and then does not write the new file. `f` is
still in git, but the rule "delete only if the new files can be written" is
broken.

## Proposed outcome

- **O1.** A submodule only the task moved is staged at the new commit. Its
  folder is not touched, nothing is fetched, and the user is told to run
  `git submodule update`. If that command could not get the commit, the merge
  is not a success and says how to fetch it from the task worktree.
- **O2.** A submodule with local changes is left alone and named.
- **O3.** A file the task made a folder is merged when the base did not change
  the file.
- **O4.** If the new files cannot be written, or the file is not the task's to
  delete, the user's file stays.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23:

- Submodule: in the copy loop, when the base's and the task's entry are both
  gitlinks and the base's is the merge base's, run
  `git update-index --cacheinfo`. No checkout, no fetch, no command inside the
  submodule. The message gives `git submodule update --init -- <path>` and says
  to run it before committing (`git commit -a` would take the old commit back).
  The gitlink check against the merge base is defensive: a path both sides
  changed is listed by git as conflicting and does not get here, so no test
  reaches it.
- A commit the task made and never pushed exists only in the worktree's copy of
  the submodule. `git submodule update` then fails, and removing the worktree
  loses it. So after staging, check read-only that a ref in the user's submodule
  holds the commit (`git -C <path> for-each-ref --contains <sha>`; having the
  object without a ref is not enough, update still goes to the remote). If not,
  the path is also listed as unresolved: keep the worktree, fetch from
  `<worktree>/<path>` into `refs/aifactory/<sha>`, then update. It is still
  staged (the manager's decision), unlike other unresolved paths.
- A dirty submodule, or one checked out at another commit, needs no code:
  `_local_changes` already refuses the whole merge and names it.
- File to folder: a path is "replaced" when the task deleted it, added names
  under it, and the base's entry is a regular file equal to the merge base's.
  `_local_changes` does not count such a file as blocking the paths under it.
  The file itself is still checked (local edits, mode, flags, links, hard
  links).
- `_replace_file_with_folder` keeps the file's bytes and mode, deletes it and
  writes the new files with `_checkout_from_ref`. On any failure it removes the
  new folder, restores the file and resets its index entries to `HEAD`. All
  paths are then listed as unresolved.
- If any new name under the file is one the merge already refuses (quoted by
  git), the file is not deleted. The rollback would also restore it; the check
  avoids deleting at all.
- The "changed locally while merging" check is a race guard with no test.
- When the base changed the file, nothing changes: the whole merge is refused
  and names the paths under it, so it stays with the user.
- The ref readers need no change. `get_file_from_branch` and
  `get_file_content_at_commit` do raise `GitReadError` on a submodule path
  (run: `fatal: bad object main:sub`), but all their callers catch it, so it
  cannot stop a merge. Returning "absent" instead would be wrong.

Rejected: `git checkout` of the gitlink (does nothing more for the index);
updating the submodule for the user (may fetch and can lose work); writing the
new files elsewhere first and moving them (bypasses git's filters and modes).

Known limits:

- A submodule the base already has at the task's commit is listed by git as
  conflicting and stays "not merged", as before.
- A submodule both sides moved to different commits, which git did not report
  as a conflict, is still refused with "a folder is in the way".
- A submodule the task removed, and a folder the task made a file, are not
  changed here.
- A process killed between the delete and the writes leaves the file missing.
  It was clean, so `git checkout HEAD -- <file>` brings it back.

Sister change #2414 is a hard requirement: do not merge this before it. Without
it a rename arrives as one `R` entry, so a move into the new folder fails, and a
move from elsewhere plus an add deletes `f` without writing every file under it.
#2414 makes renames arrive as `D` old plus `A` new (`--no-renames`). After
rebasing, check:

- `added` and `new_files` still hold the new names under a replaced file, and
  the `D` of the file is still in `changed_files`;
- the replaced block still runs before the new-files loop, and `skipped` still
  keeps the later delete loop away from the file and the files under it;
- `test_a_move_into_the_new_folder_is_merged` passes (both cases fail without
  #2414 and pass with its trial patch applied).

Documentation: `apps/backend/README.md` (the `--merge` paragraph) and
`CHANGELOG.md`, Unreleased, Fixed.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 submodule taken over | `pytest tests/test_cli_merge_replaced_paths.py -k taken_over` | pre-merge |
| O2 dirty submodule left alone | `pytest tests/test_cli_merge_replaced_paths.py -k local_changes` | pre-merge |
| O3 file made a folder is merged | `pytest tests/test_cli_merge_replaced_paths.py -k is_merged` | pre-merge |
| O4 the file stays | `pytest tests/test_cli_merge_replaced_paths.py -k stays` | pre-merge |

## Steps

1. In `apps/backend/core/workspace/merge.py`:
   - import `shlex` and `shutil`;
   - give `_local_changes` a `replaced: frozenset[str] = frozenset()` argument,
     used only by the "file where a folder is needed" test;
   - add `_replace_file_with_folder` after `_checkout_from_ref`;
   - in `_resolve_git_conflicts_with_ai`, move `listed()` above the
     local-changes check, compute `replaced` there (compare names under the
     file after `lstrip('"')`), replace each such file before the new-files
     loop, and add it and its names to `skipped`;
   - in the copy loop, stage a moved gitlink with `update-index` and print the
     instruction.
   Add `tests/test_cli_merge_replaced_paths.py`. In
   `tests/test_cli_merge_not_a_file.py`, the diverged case of
   `test_directory_in_place_of_a_file_reaches_the_smart_merge` now merges:
   drop its refusal assertions.
   -> verify: after the rebase on #2414, `pytest tests/test_cli_merge*.py
   tests/test_worktree_merge_dirty.py --asyncio-mode=auto` passes. In the trial,
   on the old code the two files give 7 failed, 28 passed.
   Deps: #2414 merged; rebase first
   Traps: writing `.git/info/attributes` after the task worktree exists makes
   the merge refuse ("git metadata changed"), so the rollback test patches
   `_checkout_from_ref`. Run tests with a temporary `HOME`.
   Skills: none

2. Add the `apps/backend/README.md` paragraph and the `CHANGELOG.md` entry.
   -> verify: `git diff --stat` shows both.
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

None.

## Tests

With `--asyncio-mode=auto`: `tests/test_cli_merge*.py`, `tests/test_merge*.py`,
`tests/test_worktree_merge_dirty.py`. Ruff check and format.

## Rollback

Revert the one commit. No data or setting changes.

## Deviations

## Evidence

## Review triage
