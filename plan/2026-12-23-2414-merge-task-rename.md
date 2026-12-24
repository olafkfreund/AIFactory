---
status: approved
issue: 2414
tiers:
  1: "standard - local change to the changed-file list and one function, with regression tests for each rename case"
reviewers:
  - agy  # plan review, before approval: data loss is the risk here
  - agy  # diff review; Claude implements
files:
  - plan/2026-12-23-2414-merge-task-rename.md
  - apps/backend/core/workspace/git_utils.py
  - apps/backend/core/workspace/merge.py
  - apps/backend/README.md
  - tests/test_cli_merge_task_rename.py
  - tests/test_cli_merge_followups.py
  - CHANGELOG.md
dependencies: []
---

# Plan: the command-line merge applies a file the task renamed (#2414)

## Why

`get_changed_files_from_branch` (`core/workspace/git_utils.py`) runs
`git diff --name-status` and splits each line at the first tab. A rename line
has two paths, so it arrives as one name, `old<TAB>new`, and git answers with a
pathspec error. Still true at f96d499b: reproduced with temporary repositories.
The merge is not reported as a success, but the user must apply the rename by
hand. Its only caller is `_resolve_git_conflicts_with_ai` (`merge.py`).

`--no-renames` alone is not enough. Two cases then go wrong:

- The base deleted the file the task renamed. The old name is "deleted on both
  sides", the new name is copied, and the merge reports success. git itself
  calls this a rename/delete conflict.
- Both sides renamed it to the same name. The old name is reported as "deleted
  by the task, changed on the base", which is a false conflict. The new name is
  merged with no common ancestor, so a change made on one side only can be lost.

## Proposed outcome

- **O1.** A file the task renamed is applied: old name removed, new name
  written. This includes a rename with an edit and a rename into a folder.
- **O2.** If the base changed, deleted or renamed elsewhere the file the task
  renamed, the merge is not a success and names the real file. The base's
  content is not removed. If the base has a file of its own at the new name, the
  two are merged there, never copied over.
  The same holds for a task delete, plus an unrelated add, against a base
  rename to that name, and for a base that deleted the old file and put an
  unrelated file at the new name. The old name is kept when the new one is not
  written.
- **O3.** If both renamed it to the same name, the two are merged with the old
  file as the ancestor, and the old name is not reported. This also holds for a
  rename that only changes letter case, on every disk.
- **O4.** On a disk that ignores letter case, no file is lost or overwritten
  because of a name that differs only in case: the merge is refused before
  anything is written. On a disk that keeps case nothing changes.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

1. `git_utils.py`: add `--no-renames` to the diff. A rename arrives as `D old`
   plus `A new`.
2. `merge.py`: the existing `-M` diff for the base's renames becomes a helper
   `renames(ref)`, returning old name to new name. It is run for the base
   (`moved`, as today) and for the task (`renamed`).
3. "Renamed the same way" means both end-to-end rename diffs pair the old name
   with the same new name. It does not depend on the commit-by-commit path
   mapping, so a base that removed the file in one commit and added it in a
   later one counts too.
4. In the delete/change check:
   - `D old`, renamed the same way: nothing to delete and nothing to report. A
     task delete plus an unrelated add at the base's name stays a conflict.
   - `D old` that the task renamed, gone on the base, and not renamed the same
     way: reported as "renamed to <new> by the task, deleted on the base". This
     holds also when the base has an unrelated file at the new name. The new
     file is still written or merged, so the task's work is not dropped.
   - `D old` whose new name is already in the remaining conflicts (quoted by
     git, folder in the way, changed locally, failed copy): old is reported and
     kept.
5. For a name both sides renamed the same file to, the AI merge gets the old
   file's merge-base content as the ancestor.
6. Letter case: one check, `_case_clash`, before anything is written.
   - `_ignores_case` asks the disk: is `.git` the same file as `.GIT`? The
     platform name and `core.ignorecase` are not used. It reads one folder, the
     checkout root; the code says so in a `shortcut:` comment.
   - If so, each new name of the task, and each folder on the way to it, is
     compared without case with: the paths on the base branch, the entries in
     the checkout (untracked ones too), and the task's
     other new names. A name the task deletes needs no check of its own: if the
     base still has it, it is among the base's paths; if not, there is no file
     to lose. So the same case-only rename on both sides is merged.
   - One name that differs only in case refuses the whole merge. The message is
     fixed and names both paths: "this disk ignores letter case, so it takes
     these two paths for one: <new> and <other>. Nothing was changed."
   - So a case-only rename cannot be merged by this command on such a disk.

How each use of `A` and `D` is covered:

| Use | With a rename as D + A |
| --- | --- |
| `added` / `mapped()` | the new name never follows a base rename |
| `new_files` copy | a new name the base also has, spelled the same, is in `conflicting_files` (`merge_tree` runs with `--no-messages`, so `_check_git_conflicts` takes every name both sides changed), so it is not copied over. Another spelling is item 6 |
| delete/change check | cases above; base edited or renamed elsewhere is already reported |
| `D` in the copy loop | reached only when the base still has the old file unchanged |

| Case | Result |
| ---- | ------ |
| base unchanged | applied |
| base edited the old file | conflict on old; base keeps old, new is written too |
| base renamed it to another name | conflict on old; both new names exist |
| base deleted it | conflict on old; new is written |
| both renamed to the same name | merged from the old file, old gone |
| task deleted, added an unrelated file; base renamed old to that name | conflict on old |
| new name not written (quoted, folder to file, changed locally, failed copy) | old kept, both reported |
| base added a different file at the new name | the two go to the AI merge, as any add on both sides does; old removed |
| base deleted old and added an unrelated file at the new name | conflict on old; the two new files go to the AI merge |
| disk ignores case, a new name clashes in case only | whole merge refused, nothing touched |

`test_ai_path_reports_a_rename_it_cannot_apply` asserted only that the merge
fails, because it could not apply the rename. It becomes
`test_ai_path_applies_a_rename`: success, old gone, new present.

Rejected:

- Parsing the two paths of an `R` line: every consumer would need a third
  status, and the delete/change check already handles D + A.
- A guard in `new_files` against a different base file at that name: with the
  same spelling it cannot be reached (see the table).
- Case rules per file (not writing one name, keeping another): the review
  found two ways they still lost a file. One refusal up front covers all.
- Reading `core.ignorecase`: it is a stored setting and can be out of date for
  a copied repository. The `samefile` test asks the disk itself.

Not changed, and why:

- When the base edited the old file, git could often merge the edit into the
  new name. This path asks the user instead. Nothing is lost.
- A rename so heavily edited that git does not pair it is a delete plus an
  unrelated add, as in git.
- If the new name is in the AI merge (the base added it) and that merge fails,
  the old name is still removed. The task's file stays on the task branch and
  the new name is reported.
- A folder with its own case rule, below a root that keeps case, is not
  detected.
- The case check is tested on Linux by making `_ignores_case` return true. It
  was not run on macOS or Windows.

Documentation: the `--merge` paragraph in `apps/backend/README.md` and
`CHANGELOG.md` under Unreleased, Fixed. No guide or OpenAPI file describes this.

## Done when

`T` is `tests/test_cli_merge_task_rename.py`.

| Outcome | Proven by | When |
|---|---|---|
| O1 a renamed file is applied | `T`: `test_a_rename_is_applied` | pre-merge |
| O2 nothing of the base is lost | `T`: `test_the_base_work_is_never_lost`, `test_a_delete_and_an_unrelated_add_at_the_base_name_is_a_conflict`, `test_the_base_deleted_old_and_added_an_unrelated_file_at_the_new_name`, `test_the_old_name_stays_when_the_new_one_is_not_written` | pre-merge |
| O3 the same rename on both sides is merged | `T`: `test_the_same_rename_on_both_sides_merges_from_the_old_file`, `test_the_same_case_only_rename_on_both_sides_is_merged` | pre-merge |
| O4 letter case loses nothing | `T`: the `test_a_case_clash` tests | pre-merge |

## Steps

1. Apply the design in `git_utils.py` and `merge.py`; add the tests; update the
   one old test, the README and the changelog. Deps: none.

## Tests

`tests/test_cli_merge_task_rename.py` (new, 35 tests, temporary repositories):

- plain, edited and into-folder rename;
- base edited, renamed elsewhere, deleted, deleted with a task edit;
- same name on both sides (neither, base, both edited), and made by the base in
  two commits;
- base added the new name; base deleted old and added an unrelated new;
- delete plus unrelated add against a base rename;
- old stays when new is not written: quoted name, folder in the way, changed
  locally, failed copy;
- case: the disk check itself; refusal with nothing touched for a case-only
  rename, a folder, a base file and a base folder, each paired and unpaired;
  a clash only in the checkout, only on the base and between two new names; a
  deleted name that is gone on the base is no clash; the same case-only rename
  on both sides is merged; no clash still merges; a case-only rename is applied
  when the disk keeps case.

Red (on the old code, the new file and the followups fail: 34 failed, 28
passed):
`pytest --asyncio-mode=auto tests/test_cli_merge_task_rename.py tests/test_cli_merge_followups.py`

Then, with the same option: `test_cli_merge_delete_conflict.py`,
`test_cli_merge_keeps_changes.py`, `test_cli_merge_not_a_file.py`,
`test_cli_merge_submodule.py`, `test_worktree_merge_dirty.py`,
`test_merge_parallel.py`, `test_parallel_merge_fail_reset.py`. Lint with
`ruff check` and `ruff format --check` (default config) and `ruff check
--config standards/ruff.toml` (no new finding; `merge.py` has old ones).

## Rollback

Revert the commit. No stored data or format changes.

## Deviations

## Evidence

- 1 red: `pytest tests/test_cli_merge_task_rename.py tests/test_cli_merge_followups.py` on dev without this change → 34 failed, 28 passed
- 1: `pytest tests/test_cli_merge_task_rename.py` → 35 passed
- 1: `pytest tests/test_cli_merge*.py tests/test_merge*.py tests/test_parallel_merge*.py tests/test_worktree_merge_dirty.py` → 466 passed
- 1: `scripts/cq_ratchet.py` with ruff and with mypy → nothing regressed
- O1: `pytest tests/test_cli_merge_task_rename.py -k test_a_rename_is_applied` → passed
- O2: `pytest tests/test_cli_merge_task_rename.py` → 35 passed
- O3: `pytest tests/test_cli_merge_task_rename.py -k "same_rename or same_case_only"` → passed
- O4: `pytest tests/test_cli_merge_task_rename.py -k case` → passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 [blocker] On a case-blind disk a base file that differs only in case is overwritten => fixed (3b547a3d)
- agy-plan r1 F2 [blocker] On a case-blind disk an unpaired case-only rename deletes the old file => fixed (3b547a3d)
- agy-plan r1 F3 The base deleted old and added an unrelated new: a silent success => fixed (3b547a3d)
- agy-plan r1 F4 Tests for these and for two ways a new name is not written are missing => fixed (3b547a3d)
- agy-plan r2: 4 findings
- agy-plan r2 F1 The same case-only rename on both sides is refused without need => fixed (18b15c6f03)
- agy-plan r2 F2 Whether the old name stays depends on the order when the new one fails inside the loop => rejected: a link in the checkout refuses the whole merge before that loop (tried with a test), and a name git cannot list is a git failure that hits both names
- agy-plan r2 F3 Done when leaves out O4 => fixed (18b15c6f03)
- agy-plan r2 F4 O2 does not say that the base's own file at the new name is merged => fixed (18b15c6f03)
- agy-diff r1: 1 finding
- agy-diff r1 F1 The test of the same case-only rename does not look at the files => fixed (152bd6e068)
