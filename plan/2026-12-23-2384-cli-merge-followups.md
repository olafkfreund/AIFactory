---
status: approved
issue: 2384
spec: spec/2026-12-23-2384-cli-merge-followups.md
tiers:
  1: "standard - narrows a safety check, with regression tests"
  2: "standard - one shared check and its handling, with a test of both entry points"
  3: "heavy - data loss, writes files in the project checkout"
  4: "heavy - a wrong rule here loses a change or reports a false success"
reviewers:
  - agy  # plan review, before approval
  - agy  # diff review; Claude implements
files:
  - intent/2026-12-23-2384-cli-merge-followups.md
  - spec/2026-12-23-2384-cli-merge-followups.md
  - plan/2026-12-23-2384-cli-merge-followups.md
  - apps/backend/core/workspace/merge.py
  - apps/backend/core/worktree.py
  - tests/test_cli_merge_followups.py
  - apps/backend/README.md
  - CONTRIBUTING.md
dependencies: []
---

# Plan: command-line merge follow-ups (#2384)

## Decisions

Base `dev` at 6f245017. Decided by the manager on the owner's pre-approval of
2026-12-23:

- Flags are read per path; names are not compared.
- Files that keep their path are copied with `git checkout`, never as text,
  with driver and filter pins; `child_env()` turns hooks off.
- A copy never leaves a file missing, and never replaces a folder.
- Any file that could not be applied makes the result a failure.
- Task renames are reported, not applied.
- A git older than 2.38 is refused on both merge paths, before anything is
  copied or staged. One shared function handles exit 129.
- A name git quotes (non-ASCII), on either side of a base rename, is a
  remaining conflict. No file with a quote in its name is written.
- A path-mapped file the task emptied is applied as an empty file, only when
  the base content equals the merge-base content. If the base changed it, it
  is a remaining conflict and nothing is written.
- Content that cannot be read is a remaining conflict.
- A file the base renamed twice is a remaining conflict.

Other:

- The plain path's carriage-return case is already fixed (#2386): test only.
- No CHANGELOG edit: this repo writes it at release time.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Flags are read only for the written path, for any name | `test_local_changes_*` | pre-merge |
| O2 Copies are exact and a failed copy is a failure | step 3 tests | pre-merge |
| O3 The plain merge reads a flagged name with a carriage return | `test_flagged*` | pre-merge |
| O4 Both paths name git 2.38 and change nothing; docs say it | `test_git_too_old*` | pre-merge |
| O5 No success unless every changed file was applied (lock files excepted) | step 4 tests | pre-merge |

## Steps

Each step adds its own tests to `tests/test_cli_merge_followups.py`. Step 1
creates the file. It imports the helpers of `test_cli_merge_keeps_changes.py`,
which does not change. Those helpers have no types, so the new file disables
the mypy codes `no-untyped-call` and `attr-defined`. Run tests with a
temporary HOME and `--asyncio-mode=auto`.

1. `core/workspace/merge.py` `_local_changes`: drop the whole-index `ls-files`
   and the `flagged` set. Inside the loop run
   `git("ls-files", "-v", "-z", "--", path)`. Block when it fails or any entry
   starts with a lowercase letter or `S`. Keep the `MERGE_HEAD` check.
   Tests: `test_local_changes_*`, `test_flagged*`.
   -> verify by `-k "local_changes or flagged"`
   Deps: none
   Traps: the `git` closure already adds pins and `--literal-pathspecs`.
   Skills: none
2. Old git.
   - `core/worktree.py`: add `merge_tree(cwd, pins, base, branch)` above
     `merge_refusal`. It runs `merge-tree --write-tree --no-messages` through
     `_git` and raises `WorktreeError("git 2.38 or newer is needed to check a
     merge first")` on exit 129 (a named constant). `merge_refusal` calls it.
   - `core/workspace/merge.py`: import `WorktreeError` and `merge_tree` from
     `worktree`. `_check_git_conflicts` calls `merge_tree` and re-raises
     `WorktreeError` before its `except Exception`.
     `_try_smart_merge_inner` catches it, prints "Error: merge refused: ..."
     and returns `{"success": False, "refused": True}`.
   - Add "Git 2.38+" to `apps/backend/README.md` Requirements and
     `CONTRIBUTING.md` Prereqs.

   Test: `test_git_too_old_for_the_merge_check_is_named`, both entry points.
   -> verify by `-k "too_old or local_changes or flagged"`
   Deps: 1 (test file)
   Traps: both functions have a broad `except` that would swallow the error.
   Skills: none
3. `core/workspace/merge.py`: exact copies.
   - Add `_checkout_from_ref(project_dir, ref, path, pins)` above
     `_resolve_git_conflicts_with_ai`. Raise when the target is a folder. Keep
     the bytes and mode of an existing file. Run
     `git *pins --literal-pathspecs checkout ref -- path` with
     `env=child_env()`. On failure write the kept file back if it is gone or
     changed (checkout removes it before a required filter fails), then raise
     `RuntimeError(stderr)`.
   - New-files loop: `kept()`, then the helper, then `resolved_files`. An added
     file has no earlier path, so no mapping. A failure is a remaining
     conflict.
   - Rename categorising loop: wrap the body in `try`,
     `except (OSError, ValueError)`, append a remaining conflict.
   - Simple-copy loop: when the path is not mapped use the helper. Its `except`
     appends a remaining conflict instead of only warning.

   Tests: byte for byte, rename, renamed binary, required filter, no content
   filter, filled folder.
   -> verify by `-k "not quotes and not quoted and not emptied and not cannot_read and not twice"`
   Deps: 2
   Traps: `kept()` must run before every write.
   Skills: none
4. `core/workspace/merge.py`: nothing is skipped silently.
   - Before the new-files loop, collect
     `quoted`: names in `changed_files` and `conflicting_files` where the name
     or `_apply_path_mapping(name, path_mappings)` starts with `"`.
   - Collect `twice`: a changed file whose mapped target differs and is itself
     a key of `path_mappings`.
   - List both as remaining conflicts and skip them in all three loops.
   - Rename categorising loop: first, when the task's content is `""` and the
     base's differs from the merge-base content, raise `ValueError`. The
     loop's `except` lists it.
   - Then AI merge when both contents are non-empty, else simple copy. So an
     emptied file is not dropped.
   - Mapped copy: when the content is `None`, raise. The loop's `except` lists
     it.

   Tests: quoted name, base rename to a quoted name, emptied file, emptied
   file the base changed, emptied and edited files that reach the conflict
   merge, unread file, renamed twice.
   -> verify by the Tests command
   Deps: 3
   Traps: `detect_file_renames` quotes names too.
   Skills: none

## Tests

```
pytest tests/test_cli_merge*.py tests/test_worktree*.py tests/test_merge*.py \
  tests/test_workspace*.py tests/test_git_metadata_baseline.py --asyncio-mode=auto
cd apps/web-server && pytest tests/test_keep_local_work.py \
  tests/test_merge_paused_guard.py --asyncio-mode=auto
```

All pass. `ruff check` and `ruff format --check` on the changed files pass.
Per-rule counts of `standards/ruff.toml` and `mypy --strict` are no higher than
on `dev`. The new test file has no mypy errors.

## Rollback

Revert the squash commit. No data or schema changes.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_cli_merge_followups.py --asyncio-mode=auto` on the old code → 18 failed, 9 passed
- 1: `pytest tests/test_cli_merge_followups.py --asyncio-mode=auto` → 27 passed
- 2 red: `pytest tests/test_cli_merge_followups.py --asyncio-mode=auto -k too_old`, in the run on the old code above → failed
- 2: `pytest tests/test_cli_merge_followups.py --asyncio-mode=auto -k too_old` → passed
- 3 red: the exact-copy tests, in the run on the old code above → failed
- 3: `pytest` on the merge, worktree and workspace test files → 601 passed, 2 skipped
- 4 red: the tests of files that were not applied, in the run on the old code above → failed
- 4: `pytest tests/test_keep_local_work.py tests/test_merge_paused_guard.py` in apps/web-server → 123 passed
- O1: `pytest tests/test_cli_merge_followups.py --asyncio-mode=auto -k local_changes` → passed
- O2: `pytest tests/test_cli_merge_followups.py --asyncio-mode=auto` → 27 passed
- O3: `pytest tests/test_cli_merge_followups.py --asyncio-mode=auto -k flagged` → passed; these guard what #2386 fixed
- O4: `pytest tests/test_cli_merge_followups.py --asyncio-mode=auto -k too_old` → passed
- O5: `pytest tests/test_cli_merge_followups.py --asyncio-mode=auto -k ai_path` → passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 [blocker] an old git reaches the AI path and the merge reports success => fixed (0157a1b19e)
- agy-plan r1 F2 [blocker] a base rename to a quoted name is applied wrongly => fixed (0157a1b19e)
- agy-plan r1 F3 an emptied or unread mapped file is dropped => fixed (0157a1b19e)
- agy-plan r1 F4 step order and tiers do not fit the checks => fixed (0157a1b19e)
- agy-plan r2: 1 finding
- agy-plan r2 F1 a submodule changed on both sides is skipped => deferred: #2407
- agy-diff r1: 1 finding
- agy-diff r1 F1 the renamed-binary test passes without the fix => fixed (43f789c538)
