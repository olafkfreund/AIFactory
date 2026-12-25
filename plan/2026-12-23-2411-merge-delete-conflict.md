---
status: approved
issue: 2411
tiers:
  1: "standard - local conflict handling in one function, with regression tests for both directions"
reviewers:
  - agy  # plan review, before approval
  - agy  # diff review; Claude implements
files:
  - plan/2026-12-23-2411-merge-delete-conflict.md
  - apps/backend/core/workspace/merge.py
  - apps/backend/README.md  # says what --merge does with a delete against a change
  - tests/test_cli_merge_delete_conflict.py
dependencies: []
---

# Plan: a delete against a change is a conflict in the CLI merge (#2411)

## Why

`_resolve_git_conflicts_with_ai` (`apps/backend/core/workspace/merge.py`) reads
a missing file as "nothing to lose". It never compares the side that still has
the file with the merge-base.

- The task deletes a file that the base edited. The delete is staged, the merge
  reports success, and the base edit is gone.
- The base deletes a file that the task edited. The file is written back and
  the merge reports success.

The same gap covers lock files and a file the base renamed. Plain `git merge`
reports a conflict in all of these. The new tests show it: 11 fail on the
present code.

This branch sits on the #2407 branch, which merges first. That branch added
`listed()` and the submodule check used here.

## Proposed outcome

- **O1.** A file the task deleted and the base changed or moved is a remaining
  conflict. Its reason says so, nothing is staged for it, and the merge is not
  a success.
- **O2.** A file the base deleted and the task changed is the same, with its own
  reason. The base keeps it deleted.
- **O3.** A delete of a file the other side did not touch, and a file both sides
  deleted, stay a success.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23:

- One check, before the categorising loop, over every file the task changed
  (`changed_files`). The delete and copy branches live in three places (the
  conflicting loop, the simple merges, the non-conflicting loop). All of them
  already honour `skipped`, so one check covers every route, lock files too.
- Compare tree entries (mode and object id), not text. So `listed()` returns
  the entry: `""` when there is none, `"?"` when git cannot be asked. Its two
  present callers only test truth, so they behave as before. A `"?"` in the
  new check is a remaining conflict with its own reason.
- A file absent at the merge-base is new in the task and is not checked.
- The base path is the mapped one. A file the base renamed and the task
  deleted is a conflict even when only moved, as in git.
- `path_mappings` comes from `git log`, which pairs renames commit by commit.
  A move made as a remove and a later add is not in it, so a file gone on both
  sides is also looked up in the base's end-to-end renames
  (`git diff -M merge_base base_branch`). Without this the task's delete was
  dropped and the merge reported success.
- Without a merge-base the check is skipped. The task branch is cut from the
  base, so one exists.
- The other files of the build are still merged, as for other conflicts.

Alternatives rejected:

- Taking the conflict list from `git merge-tree` messages: parsing text, and the
  non-conflicting loop would still need the check.
- A check inside each delete and copy branch: three copies of one rule.

Risk: a merge that used to report success now stops on these files. That is the
point. The person resolves them by hand.

The web merge does not use this function. It runs `git merge`, which already
refuses these cases ("Merge conflicts detected. Please resolve manually.", or
"resolve this conflict by hand and run git add" in the resolve route). Its
wording does not say which side did what. It loses nothing and is not changed.

Known limit, not changed here: when git reads the task's delete plus a
similar new file as one rename, the changed-file list holds `old<TAB>new`. The
check does not match it, and the merge reports a `pathspec` error instead of
saying which side did what. It is not a success and the base edit is kept. The
AI route cannot apply any task rename today, so this goes to a follow-up issue
(#2414).

A file that the base moved in two commits and the task edited stops too, where
plain git would merge it into the new name. The reason says it was moved.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 task delete against a base change is a conflict | `test_delete_against_change_is_left_for_the_user[task-*]`, `test_task_delete_of_a_file_the_base_renamed`, `..._moved_in_two_commits`, `..._made_executable`, `test_a_failed_listing_is_left_for_the_user` | pre-merge |
| O2 base delete against a task change is a conflict | `test_delete_against_change_is_left_for_the_user[base-*]`, `test_base_delete_after_rename_is_a_conflict` | pre-merge |
| O3 a plain delete stays a success | `test_delete_of_an_untouched_file_is_a_success` | pre-merge |

## Steps

1. Three edits and one new test file.
   - `apps/backend/core/workspace/merge.py`, `listed()` (about line 985): call
     `git --literal-pathspecs ls-tree`, so a name starting with `:(` can be asked
     too (git reads other names literally already), and return `str` instead of
     `bool`:

     ```python
     def listed(ref: str, path: str) -> str:
         """``ref``'s mode and id at ``path``: "" if none, "?" if it cannot be asked."""
         ...
         return "?" if entry.returncode != 0 else entry.stdout.split("\t")[0]
     ```

   - Same file, directly after `listed()` and before
     "Categorize conflicting files for processing" (`pins` is the function's
     `merge_driver_pins`, required by `tests/test_merge_driver_pins.py`):

     ```python
     # #2411: deleted on one side and changed on the other is for the user. Decided
     # here, before the delete and copy branches below can act on it.
     # path_mappings pairs renames commit by commit, so a move made as a remove
     # and a later add is only seen end to end.
     moved = set()
     if merge_base:
         diff = subprocess.run(  # noqa: S603
             ["git", *pins, "diff", "--no-ext-diff", "--no-textconv", "--name-status"]  # noqa: S607
             + ["-M", "--diff-filter=R", merge_base, base_branch],
             cwd=project_dir,
             capture_output=True,
             text=True,
             check=True,
         )
         moved = {line.split("\t")[1] for line in diff.stdout.splitlines()}
     for file_path, _ in changed_files:
         if not merge_base or file_path in skipped:
             continue
         before = listed(merge_base, file_path)
         if not before:
             continue  # new in the task: there is nothing to have deleted
         target = _apply_path_mapping(file_path, path_mappings)
         ours = listed(base_branch, target)
         theirs = listed(spec_branch, file_path)
         if "?" in (before, ours, theirs):
             reason = "git could not list it, so it was not applied"
         elif not theirs and (
             (ours != before or target != file_path) if ours else file_path in moved
         ):
             reason = "deleted by the task, changed on the base"
         elif not ours and theirs and theirs != before:
             how = "moved" if file_path in moved else "deleted"
             reason = f"{how} on the base, changed by the task"
         else:
             continue
         skipped.add(file_path)
         print(error(f"    ✗ {file_path}: {reason}"))  # noqa: T201
         remaining_conflicts.append(
             {"file": file_path, "reason": reason, "severity": "high"}
         )
     ```

   - `apps/backend/README.md`, after the command table (about line 57):

     ```markdown
     `--merge` does not choose between a delete and a change. A file that one side
     (the task or the base branch) deleted and the other changed or moved is listed
     as a remaining conflict, the base branch keeps its version, and the merge is
     not reported as a success.
     ```

   - `tests/test_cli_merge_delete_conflict.py`: new, reusing the temporary
     repository helpers of `tests/test_cli_merge_keeps_changes.py`. It covers
     both directions (plain and lock file), the base rename and two-commit move
     cases (task deletes, task edits), a file name starting with `:(`, a mode-only change, a failed listing and the three plain deletes.

   Verify by the commands under Tests.
   Deps: none
   Traps: do not add a changelog entry, `CHANGELOG.md` is written at release.
   Run tests with a temporary HOME.
   Skills: none

## Tests

`pytest --asyncio-mode=auto tests/test_cli_merge_delete_conflict.py`: on the old
code 11 fail and 3 pass, with the fix all 14 pass.

`pytest --asyncio-mode=auto tests/test_cli_merge*.py tests/*merge*.py`: all pass
(430 in the trial).

`ruff check` and `ruff format --check` on the two Python files: clean.

## Rollback

Revert the commit. No data, schema or setting changes.

## Deviations

- After the diff review, step 1 differs in three points. A directory in the
  file's place counts as "no file" (`file_at`). A file whose
  rename the base took back is left for the user. A file gone on both sides is skipped, so a directory that replaced it is
  left alone. Three tests cover this.
- The counts under Why and Tests are from the trial run (14 tests). The file now
  holds 19.


## Evidence

- 1 red: `pytest tests/test_cli_merge_delete_conflict.py --asyncio-mode=auto` on the old code → 16 failed, 3 passed
- 1: `pytest tests/test_cli_merge_delete_conflict.py --asyncio-mode=auto` → 19 passed
- 1: the test files that touch merging or workspaces → 3592 passed, 44 skipped
- 1: `scripts/cq_ratchet.py`, ruff and mypy → 0 regressed
- O1: `pytest -k "task and delete"` in that file → passed
- O2: `pytest -k "base_delete or delete_against_change"` in that file → passed
- O3: `pytest -k "untouched_file or both_sides"` in that file → passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 bracket and wildcard names are read as patterns, so an edit is lost => rejected: measured with real files on git 2.54, ls-tree reads them literally; the flag is added for names starting with :(
- agy-plan r1 F2 a file the base moved in two commits is called deleted => fixed (7f43baa109)
- agy-plan r1 F3 one test may pass on the old code => rejected: the listing test asserts the new reason, and fails there
- agy-plan r1 F4 a failing rename diff ends in a traceback => rejected: the merge then falls back to plain git merge, which refuses the conflict
- agy-diff r1: 3 findings
- agy-diff r1 F1 [blocker] a file deleted on both sides is refused when a directory replaced it => fixed (apps/backend/core/workspace/merge.py)
- agy-diff r1 F2 [blocker] an edit is lost when the base took a rename back => fixed (apps/backend/core/workspace/merge.py)
- agy-diff r1 F3 the test counts in the plan are out of date => fixed (plan/2026-12-23-2411-merge-delete-conflict.md)
- agy-diff r2: 3 findings
- agy-diff r2 F1 [blocker] dropping the stale rename loses the base's edit when the task edited the file => fixed (apps/backend/core/workspace/merge.py)
- agy-diff r2 F2 the rename is dropped after the checks that used it => fixed (apps/backend/core/workspace/merge.py)
- agy-diff r2 F3 the base is asked twice for one file => fixed (apps/backend/core/workspace/merge.py)
