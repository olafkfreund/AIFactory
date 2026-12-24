---
status: approved
issue: 2419
tiers:
  1: "standard - local change in merge.py with a real submodule, rollback tests and one mutation per guard"
  2: "light - two documentation entries"
reviewers:
  - agy  # plan review, before approval
  - agy  # diff review; Claude implements
files:
  - plan/2026-12-23-2419-merge-replaced-paths.md
  - apps/backend/core/workspace/merge.py
  - tests/test_cli_merge_replaced_paths.py
  - tests/test_cli_merge_not_a_file.py
  - tests/test_cli_merge_task_rename.py
  - apps/backend/README.md
  - CHANGELOG.md
dependencies: []
---

# Plan: take over a submodule only the task moved, and a file it made a folder (#2419)

## Why

Both cases need a conflict in another file. Then the merge goes through
`_resolve_git_conflicts_with_ai` (`apps/backend/core/workspace/merge.py`).

1. A submodule only the task moved reaches `_checkout_from_ref`. That refuses
   any folder: "a folder is in the way". The other files are staged and the old
   commit stays. A person who then commits loses the task's submodule change.
2. A task replaces file `f` with folder `f/`. `_local_changes` sees a file where
   a folder is needed and refuses the whole merge.

Also: when every new name under `f/` is one git quotes (non-ASCII), the merge
deletes `f` and then does not write the new file.

## Base

Decided by the manager on the owner's pre-approval of 2026-12-23: #2414 goes in
first. The base of this plan is dev with #2414. Line numbers, tests and counts
below are against that base. #2414 makes a rename arrive as `D` old plus `A`
new, and brings `renames()`, `both`, `same_rename`, `unwritten` and
`_case_clash`.

`dependencies:` in the header means package dependencies, so it stays `[]`.
The order after #2414 is stated here and in step 1.

## Proposed outcome

- **O1.** A submodule only the task moved is staged at the new commit. Its
  folder is not touched and nothing is fetched. The user is told to run
  `git submodule update`. If the user's submodule does not have the commit, or
  is not set up, the merge is not a success and prints the commands.
- **O2.** A submodule with local changes is left alone and named.
- **O3.** A file the task made a folder is merged when the base neither changed
  nor renamed the file.
- **O4.** If `f` stays for any reason, no new name under `f/` is written, and
  the user's file is untouched.

## Design

All points here are decided by the manager on the owner's pre-approval of
2026-12-23. New logic goes into module helpers, so
`_resolve_git_conflicts_with_ai` only calls them.

**Helpers** (all new, in `merge.py`):

- `_listed(project_dir, ref, path)`: the old nested `listed()`, moved to module
  level, now with `env=child_env()`. The function keeps the name with
  `listed = partial(_listed, project_dir)`.
- `_replaced_files(project_dir, base_branch, merge_base, changed, mapped)`.
  `merge_base` is passed in, so its `None` check stays visible to mypy.
- `_replace_file_with_folder(project_dir, ref, top, files, pins)`.
- `_apply_replaced(replaced, new, skipped, replace, remaining) -> written`.
- `_moved_gitlink(project_dir, merge_base, base_branch, spec_branch, path)`.
- `_take_submodule(project_dir, worktree_path, path, sha, pins) -> reason`.

**File to folder.** A file `f` is "replaced" when all of these hold:

- the task deleted it and added names under `f/` (compare after `lstrip('"')`);
- `mapped(f) == f`, so the base did not rename it;
- the base's entry is a regular file, equal to the merge base's.

The second point matters. The base may rename `f` to `f2` and make a new `f`
with the same content. That new `f` is not the task's to delete. It is then not
"replaced", so the paths under it block the whole merge.

`_local_changes` takes `replaced` and does not count such a file as blocking the
paths under it. It still checks the file itself.

`_replace_file_with_folder` first asks `_local_changes` about `f` again. Then it
keeps the bytes and mode, deletes `f` and writes the new files with
`_checkout_from_ref`. On any failure it removes the new folder, if one was made,
restores the file and resets its index entries to `HEAD`.

A file is not replaced when a path under the new folder is in the list of
conflicting files, because that path may stay unmerged. The merge is then
refused as before this change.

`_apply_replaced` runs before the new-files loop. If any new name under `f/` is
quoted by git, it does not delete `f`. Written or not, `f` and every new name
under `f/` go into `skipped`, so neither the copy loop nor the delete loop
touches them. When `f` stays, each of those paths is listed once as unresolved.
That also fills `unwritten`, so a file renamed into `f/` keeps its old name.

A case-blind disk needs no new code. `_case_clash` runs first and refuses a
task that deletes `f` and adds `F/x`.

**Submodule.** In the copy loop: the base's and the task's entry are both
gitlinks, and the base's equals the merge base's. Then `git update-index
--cacheinfo` stages the new commit. No checkout and no fetch. Nothing is changed
inside the submodule.

A commit the task made and never pushed is only in the task worktree's copy of
the submodule. So the user's submodule is asked whether a ref holds the commit
(`git for-each-ref --contains <sha>`, run with `cwd` set to the submodule, with
`GIT_NO_LAZY_FETCH=1`). Having the object without a ref is not enough, because
update then goes to the remote. This one read-only command runs only when the
submodule folder has its own `.git`. Without it git would answer for the
superproject, so the commit counts as not present.

- Present: print `git submodule update --init -- <path>`, to run before the
  commit (`git commit -a` would take the old commit back).
- Not present: the path is also listed as unresolved. It stays staged, unlike
  other unresolved paths. Keep the task worktree. The printed commands are
  `git -C <path> fetch <worktree>/<path> <sha>:refs/aifactory/<sha12> &&
  git submodule update --init -- <path>`.
- Not set up (no `.git`): the printed command is
  `git submodule update --init -- <path> || (test -e <path>/.git && <the two
  commands above>)`. The
  first part sets the folder up. Only when origin lacks the commit does it fail,
  and only then is the task worktree needed.
- `<worktree>/<path>` is printed as a full path, since `-C` changes the folder.

`update-index`, `for-each-ref` and the rollback `reset` use `child_env()`, the
merge-driver `pins` and `--literal-pathspecs`. Paths and the commit id in
printed commands are shell-quoted.

A dirty submodule, or one checked out at another commit, needs no code:
`_local_changes` already refuses the whole merge and names it.

The ref readers need no change. `get_file_content_at_commit` raises
`GitReadError` on a submodule path, but its callers catch it.

Rejected: `git checkout` of the gitlink (does nothing more for the index);
updating the submodule for the user (may fetch and can lose work); writing the
new files elsewhere first and moving them (bypasses git's filters and modes).

Known limits:

- A submodule the base already has at the task's commit is listed by git as
  conflicting and stays "not merged", as before.
- A submodule both sides moved to different commits, which git did not report
  as a conflict, is still refused with "a folder is in the way".
- A submodule the task removed or made a folder, and a folder the task made a
  file, are not changed here.
- A process killed between the delete and the writes leaves the file missing.
  It was clean, so `git checkout HEAD -- <file>` brings it back.

Documentation: `apps/backend/README.md` (the `--merge` paragraph) and
`CHANGELOG.md`, Unreleased, Fixed.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 submodule taken over | `pytest tests/test_cli_merge_replaced_paths.py -k "taken_over or worktree_has or uninitialised or kind"` | pre-merge |
| O2 dirty submodule left alone | `pytest tests/test_cli_merge_replaced_paths.py -k local_changes` | pre-merge |
| O3 file made a folder is merged | `pytest tests/test_cli_merge_replaced_paths.py -k is_merged` | pre-merge |
| O4 the file stays | `pytest tests/test_cli_merge_replaced_paths.py -k "stays or restored or case or not_swapped or plainly"` | pre-merge |

## Steps

1. In `apps/backend/core/workspace/merge.py`:
   - import `shlex`, `shutil`, `Callable` and `partial`;
   - add the helpers listed in Design before
     `_resolve_git_conflicts_with_ai`;
   - give `_local_changes` the argument `replaced: frozenset[str] =
     frozenset()`, used only by the "file where a folder is needed" test;
   - in `_resolve_git_conflicts_with_ai`: compute `replaced` before the
     local-changes check; call `_apply_replaced` before the new-files loop;
     in the simple-copy branch call `_moved_gitlink`, then `_take_submodule` or
     `_checkout_from_ref`; annotate `resolved_files: list[str]`.

   Tests:
   - add `tests/test_cli_merge_replaced_paths.py` (24 cases);
   - in `tests/test_cli_merge_not_a_file.py`, `_submodule` takes a `name`, and
     the diverged case of
     `test_directory_in_place_of_a_file_reaches_the_smart_merge` now merges;
   - in `tests/test_cli_merge_task_rename.py`, the fake `_local_changes` of
     `test_the_old_file_stays_when_writing_the_new_one_fails` passes `*replaced`
     on.

   -> red: with the tests in place and `merge.py` unchanged, `pytest
   tests/test_cli_merge_replaced_paths.py tests/test_cli_merge_not_a_file.py
   --asyncio-mode=auto` gives 11 failed, 37 passed.
   -> verify: `pytest tests/test_cli_merge*.py tests/test_merge*.py
   tests/test_worktree_merge_dirty.py --asyncio-mode=auto` gives 486 passed.
   `mypy --config-file standards/mypy.ini` on `merge.py` adds no finding.
   `ruff check --config standards/ruff.toml` on it adds no new kind.
   Deps: #2414 merged; rebase first
   Traps: writing `.git/info/attributes` after the task worktree exists makes
   the merge refuse ("git metadata changed"), so the rollback tests patch
   `_checkout_from_ref`. `protocol.file.allow` is set only in the environment of
   the test that runs the printed commands. Run tests with a temporary `HOME`.
   Skills: none

2. Add the `apps/backend/README.md` paragraph and the `CHANGELOG.md` entry.
   -> verify: `git diff --stat` shows both.
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

None.

## Tests

Commands are in step 1. Also `ruff check` and `ruff format --check`.

**Fail on the old code** (11):

- the taken-over submodule;
- the commit only the worktree has (2 cases, one with spaces in the names);
- the uninitialised submodule (deinit and never cloned);
- the file made a folder is merged;
- a move into the new folder (2 cases);
- a quoted name under `f/` (all quoted, and mixed);
- the diverged case in `test_cli_merge_not_a_file.py`.

**Guard existing behaviour** (the other 14 new cases; they pass on the old code
and protect the new code): the dirty submodule; rollback when a later write or
the first write fails; `f` changed while merging; base changed, edited or
mode-changed `f`; base renamed `f` and made it again (clean and edited); the
case-blind disk; a plain delete stays staged; a submodule made a folder is not
swapped; a path that changes between file and submodule (2 cases).

**Guards without a test of their own:** the `merge_base is None` returns, and
"the base's gitlink equals the merge base's" (git lists a path both sides
changed as conflicting, so it does not get here). The quoting of the commit id
has no visible effect, as it is hex.

## Rollback

Revert the one commit. No data or setting changes.

## Deviations

- Step 1: the tests run the printed command part by part as argument lists. The
  security-sink check in CI refuses `shell=True`, in tests too.

## Evidence

- 1 red: `pytest tests/test_cli_merge_replaced_paths.py tests/test_cli_merge_not_a_file.py` on origin/dev → 12 failed, 38 passed
- 1: `pytest tests/test_cli_merge*.py tests/test_merge*.py tests/test_parallel_merge*.py tests/test_worktree_merge_dirty.py` → 492 passed
- 1: `ruff check; ruff format --check; scripts/cq_ratchet.py (ruff and mypy)` → clean, no regression
- 1: `each guard removed alone on a copy` → at least one test fails for each
- 2: apps/backend/README.md
- 2: CHANGELOG.md
- O1: `pytest tests/test_cli_merge_replaced_paths.py -k "taken_over or worktree_has or uninitialised or kind"` → passed within the 492
- O2: `pytest tests/test_cli_merge_replaced_paths.py -k local_changes` → passed within the 492
- O3: `pytest tests/test_cli_merge_replaced_paths.py -k is_merged` → passed within the 492
- O4: `pytest tests/test_cli_merge_replaced_paths.py -k "stays or restored or case or not_swapped or plainly"` → passed within the 492

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] A file the base renamed and made again counted as replaced => fixed (8bc622640a)
- agy-plan r1 F2 Uninitialised submodules, git pins and a contradiction in the plan => fixed (8bc622640a)
- agy-plan r1 F3 The skip and rollback paths of the replacement are not explicit => fixed (8bc622640a)
- agy-plan r1 F4 dependencies is empty although #2414 goes first => rejected: the field names package dependencies; the order is in the text
- agy-plan r1 F5 Not every outcome's test fails without the change => fixed (8bc622640a)
- agy-plan r2: 3 findings
- agy-plan r2 F1 The printed worktree path can be relative and then fails after -C => fixed (8bc62264)
- agy-plan r2 F2 The chained fetch runs although the first update succeeded => fixed (8bc62264)
- agy-plan r2 F3 --cacheinfo with commas splits a path that holds a comma => rejected: git splits at the first two commas only and takes the rest as the path
- agy-diff r1: 2 findings
- agy-diff r1 F1 The file is removed when only conflicting paths lie under the new folder => fixed (ab8822c5)
- agy-diff r1 F2 The printed fetch can go into the superproject when nothing was cloned => fixed (ab8822c5)
