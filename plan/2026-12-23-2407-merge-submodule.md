---
status: approved
issue: 2407
tiers:
  1: "standard - one local branch in conflict handling, with a regression test"
reviewers:
  - agy  # plan review, before approval
  - agy  # diff review; Claude implements
files:
  - plan/2026-12-23-2407-merge-submodule.md
  - apps/backend/core/workspace/merge.py
  - tests/test_cli_merge_submodule.py
dependencies: []
---

# Plan: a submodule changed on both sides must not be skipped (#2407)

## Why

In `_resolve_git_conflicts_with_ai` (`core/workspace/merge.py`), a
conflicting path whose content cannot be read on either side is skipped:
`if main_content is None and worktree_content is None: continue`. The code
takes this to mean "deleted on both sides". It is also true for a submodule:
the entry is in both trees, but `git show` cannot read a commit that lives in
another repository. The file is counted as resolved.

Reproduced with temporary repositories: the base and the task pin `sub` to
different commits, and the task worktree has no `sub` folder.
`merge_existing_build` returns True and prints "FEATURE ADDED TO YOUR
PROJECT", with nothing merged for `sub`.

The same cause also bites when only one side is unreadable. That side reads
as "deleted", so the file is removed and the merge reports success:

- the base edits the file `sub` and the task turns it into a submodule
  (the base edit is lost);
- the base replaces the submodule with a file and the task moves the pin
  (the base file is lost).

With the usual empty `sub` folder, the both-pointers merge fails today for
another reason: the evolution refresh tries to read the folder
(`IsADirectoryError`), and the plain git merge runs instead and stops on the
conflict. So the skip is hidden by that error, not fixed.

## Proposed outcome

- A conflicting path that either side holds but git cannot show as text is a
  remaining conflict. The merge is not reported as a success and the base
  keeps its entry.
- A file both sides deleted stays a success.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23:

- For each side whose content is `None`, ask its tree: `git ls-tree` for the
  base branch (the mapped path) or the task branch (the original path). If it
  lists an entry, add a remaining conflict.
- A failed listing counts as present, so it can never become a success.
- Only then treat `None` as absent: skip when both are `None`, otherwise
  keep the existing new-file and delete branches.
- No submodule merging, and no change to the evolution refresh.
- No documentation edit: no guide or API text describes per-file conflict
  handling, and this repo writes `CHANGELOG.md` at release time.

Base: #2384 (branch with b5c841ff) merges first; this change sits on top of it.

## Steps

1. In `core/workspace/merge.py` add a `listed(ref, path)` helper and check
   every unreadable side before the new-file, delete and skip branches. Add
   `tests/test_cli_merge_submodule.py`: five submodule cases (both
   repin; base removes, task repins; base repins, task removes; base edits a file
   the task makes a submodule; base makes a file, task repins), and the
   deleted-on-both-sides case with a working and a failing listing, also for
   a file named `-x.txt`. It uses
   the helpers of `test_cli_merge_keeps_changes.py`.
   -> verify: `pytest tests/test_cli_merge_submodule.py --asyncio-mode=auto`
   gives 6 failed, 2 passed before the change and 8 passed after it; the
   other `test_cli_merge_*` files stay green.
   Deps: #2384 merged
   Traps: put `--` before the path. `git ls-tree` reads a path literally, so no pathspec flag is needed. The tests remove the worktree's `sub`
   folder; with it, the run never reaches this code. git does not report a
   delete on both sides as a conflict, so that test adds the path to the
   conflict list itself.
   Skills: none

## Tests

Temporary HOME, `--asyncio-mode=auto`. Tried on a copy of the #2384 branch:

- without the change the new file gives 6 failed, 2 passed;
- with it, the files below give 451 passed, 2 skipped;
- removing the task-side check, the base-side check or the return-code check
  each fails at least one new test;
- ruff check and format are clean.

Files run:

- `tests/test_agent_service_parallel_fallback.py`
- `tests/test_agent_worktree_sync_mixin.py`
- `tests/test_cli_merge_followups.py`
- `tests/test_cli_merge_keeps_changes.py`
- `tests/test_cli_merge_submodule.py`
- `tests/test_create_and_run_parallel.py`
- `tests/test_gemini_trust_workspace.py`
- `tests/test_memory_sync_merges.py`
- `tests/test_merge_driver_pins.py`
- `tests/test_merge_parallel.py`
- `tests/test_parallel_cmd_threading.py`
- `tests/test_parallel_integration_task_id.py`
- `tests/test_parallel_merge_fail_reset.py`
- `tests/test_parallel_provider_error_logging.py`
- `tests/test_parallel_runner.py`
- `tests/test_project_workspace_cloning.py`
- `tests/test_settings_parallel_execution.py`
- `tests/test_solo_parallel_waves.py`
- `tests/test_spec_runner_parallel_flags.py`
- `tests/test_sync_merge.py`
- `tests/test_workspace_fetch_correction.py`
- `tests/test_workspace_fetch_plan.py`
- `tests/test_workspace_fetch_pr_review.py`
- `tests/test_workspace_fetch.py`
- `tests/test_workspace_lock_permissions.py`
- `tests/test_workspace.py`
- `tests/test_workspace_store_integration.py`
- `tests/test_workspace_store.py`
- `tests/test_worktree_merge_dirty.py`

Not tested: `--literal-pathspecs`, the mapped path on the base-side check, a
real `git submodule add` setup, and the full suite.

## Known limits

Not changed here. Both are older behaviour and need their own issue:

- A readable file deleted on one side and edited on the other is applied
  without a conflict: the task's delete removes the base edit, and the task's
  edit brings back a file the base deleted. Both print success (reproduced).
- The loop over files changed only by the task was not checked for
  submodules.

## Rollback

Revert the one commit. No data or setting changes.

## Evidence

- 1 red: `pytest tests/test_cli_merge_submodule.py --asyncio-mode=auto` on the old code → 6 failed, 2 passed
- 1: `pytest tests/test_cli_merge_submodule.py --asyncio-mode=auto` → 8 passed
- 1: 132 test files that touch merging or workspaces → 3565 passed, 44 skipped
- 1: `scripts/cq_ratchet.py`, ruff and mypy → 0 regressed
- O1: `pytest -k test_submodule_conflict_is_left_for_the_user` → passed
- O2: `pytest -k test_file_deleted_on_both_sides_is_a_success_only_if_listed` → passed

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 the five cases are not named and the -- before the path is missing => fixed (bc35770211)
- agy-plan r1 F2 the pathspec flag and the mapped path are untested => rejected: the flag was dropped, and the mapped path stays untested, as the plan says
- agy-plan r1 F3 a submodule change outside the conflict list can still be left out => rejected: a known limit in the plan
- agy-diff r1: 3 findings
- agy-diff r1 F1 git ls-tree expands wildcards, so a normal merge can be refused => rejected: measured on git 2.54, "*.txt" and "[a]*" match nothing; only a name starting with ":(" fails, and that ends as a reported conflict
- agy-diff r1 F2 the plan's triage says untested cases were tested => fixed (plan/2026-12-23-2407-merge-submodule.md)
- agy-diff r1 F3 a path that is not UTF-8 raises an error => rejected: it is caught and reported as a conflict, the safe side
