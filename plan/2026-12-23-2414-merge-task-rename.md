---
status: draft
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
pathspec error. Still true at 6a431611: reproduced with temporary repositories.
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
  content is not removed or overwritten.
  The same holds for a task delete, plus an unrelated add, against a base
  rename to that name. The old name is kept when the new one is not written.
- **O3.** If both renamed it to the same name, the two are merged with the old
  file as the ancestor, and the old name is not reported.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

1. `git_utils.py`: add `--no-renames` to the diff. A rename arrives as `D old`
   plus `A new`.
2. `merge.py`: the existing `-M` diff for the base's renames becomes a helper
   `renames(ref)`, returning old name to new name. It is run for the base
   (`moved`, as today) and for the task (`renamed`).
3. In the delete/change check:
   - `D old`, where the task and the base renamed it to the same name (both
     rename diffs say so): nothing to delete and nothing to report. A task
     delete plus an unrelated add at the base's name stays a conflict.
   - `D old` whose new name is already in the remaining conflicts (quoted by
     git, folder in the way, changed locally, failed copy): old is reported and
     kept.
   - `D old` that the task renamed, gone on the base, with nothing at the new
     name there: reported as "renamed to <new> by the task, deleted on the
     base". The new file is still written, so the task's work is in the
     checkout.
4. Before a new file is copied: if its name differs only in case from a deleted
   one and already exists on disk (a case-blind disk), it is reported and not
   written. Item 3 then keeps the old file.
5. For a name both sides renamed the same file to, the AI merge gets the old
   file's merge-base content as the ancestor.

How each use of `A` and `D` is covered:

| Use | With a rename as D + A |
| --- | --- |
| `added` / `mapped()` | the new name never follows a base rename |
| `new_files` copy | a new name the base also has is always in `conflicting_files` (git's default rename detection in `_check_git_conflicts` lists it for both sides), so it is not copied over |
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
| new name not written (quoted, folder to file, failed copy) | old kept, both reported |
| case-only rename on a case-blind disk | not written, old kept, reported |
| base added a different file at the new name | the two go to the AI merge, as any add on both sides does; old removed |

`test_ai_path_reports_a_rename_it_cannot_apply` asserted only that the merge
fails, because it could not apply the rename. It becomes
`test_ai_path_applies_a_rename`: success, old gone, new present.

Rejected:

- Parsing the two paths of an `R` line: every consumer would need a third
  status, and the delete/change check already handles D + A.
- A guard in `new_files` against a different base file at that name: it cannot
  be reached (see the table).

Not changed, and why:

- When the base edited the old file, git could often merge the edit into the
  new name. This path asks the user instead. Nothing is lost.
- A rename so heavily edited that git does not pair it is a delete plus an
  unrelated add, as in git.

- If the new name is in the AI merge (the base added it) and that merge fails,
  the old name is still removed. The task's file stays on the task branch and
  the new name is reported.
- The case-only check is tested by simulating `Path.exists`. It was not run on
  macOS or Windows.

Documentation: the `--merge` paragraph in `apps/backend/README.md` and
`CHANGELOG.md` under Unreleased, Fixed. No guide or OpenAPI file describes this.

## Done when

- O1 to O3 hold in the tests, and the existing command-line merge tests pass.

## Steps

1. Apply the design in `git_utils.py` and `merge.py`; add the tests; update the
   one old test, the README and the changelog. Deps: none.

## Tests

`tests/test_cli_merge_task_rename.py` (new, temporary repositories): plain,
edited and into-folder rename; base edited, renamed elsewhere, deleted, deleted
with a task edit; same name on both sides (neither, base, both edited); base
added the new name; delete plus unrelated add against a base rename; new name
quoted or blocked by a folder; case-only rename (simulated). Plus `tests/test_cli_merge_followups.py`.

Run with `--asyncio-mode=auto`: the two files above, then
`test_cli_merge_delete_conflict.py`, `test_cli_merge_keeps_changes.py`,
`test_cli_merge_not_a_file.py`, `test_cli_merge_submodule.py`,
`test_worktree_merge_dirty.py`, `test_merge_parallel.py`,
`test_parallel_merge_fail_reset.py`. Lint with `ruff check` and
`ruff format --check` (default config) and `ruff check --config
standards/ruff.toml` (no new finding; `merge.py` has old ones).

## Rollback

Revert the commit. No stored data or format changes.

## Deviations

## Evidence

Trial copy, not the branch: the new file, the followups and the other seven
merge test files give 261 passed. On the old code the new file and followups
give 15 failed, 28 passed. Default ruff is clean; `standards/ruff.toml` gives
no new finding.

## Review triage

Two checks of the trial fix, all four distinct defects confirmed and fixed:
a task delete plus unrelated add hid a delete/change conflict; the old name was
removed when the new one was not written (quoted name, folder to file); a
case-only rename could lose the file on a case-blind disk.
