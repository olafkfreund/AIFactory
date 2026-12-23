---
status: draft
issue: 2384
spec: spec/2026-12-23-2384-cli-merge-followups.md
tiers:
  1: "standard — narrows a safety check, with regression tests"
  2: "heavy — data loss, writes files in the project checkout"
  3: "light — tests only, no code change"
  4: "light — one message and two doc lines, with a test"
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

Base `dev` at 55f342c1. Decided by the manager on the owner's pre-approval of
2026-12-23. #2373 changes none of these files.

- Flags are read per path; names are not compared.
- Files that keep their path are copied with `git checkout`, never as text,
  with driver and filter pins; `child_env()` turns hooks off.
- A copy never leaves a file missing, and never replaces a folder.
- Any file that could not be applied makes the result a failure.
- Task renames and quoted (non-ASCII) names are reported, not applied.
- The plain path's carriage-return case is already fixed (#2386): test only.
- No CHANGELOG edit: this repo writes it at release time.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Flags are read only for the written path, for any name | `test_local_changes_*` | pre-merge |
| O2 Copies are exact and anything not applied is a failure | `test_ai_path_*` in the new file | pre-merge |
| O3 A flagged name with a carriage return is read correctly by the plain merge | `test_flagged*` | pre-merge |
| O4 An old git is named in the refusal and in the docs | `test_git_too_old_for_the_merge_check_is_named` | pre-merge |

## Steps

1. `core/workspace/merge.py` `_local_changes` (line 731): drop the whole-index
   `ls-files` and the `flagged` set. Inside the loop run
   `git("ls-files", "-v", "-z", "--", path)`; block when it fails or any entry
   starts with a lowercase letter or `S`. Keep the `MERGE_HEAD` check.
   → verify by `test_local_changes_*`
   Deps: none
   Traps: the `git` closure already adds pins and `--literal-pathspecs`.
   Skills: none
2. `core/workspace/merge.py`: add `_checkout_from_ref(project_dir, ref, path,
   pins)` above `_resolve_git_conflicts_with_ai` (line 795):
   - raise when the target is a folder (checkout would delete what the base
     committed under it);
   - keep the bytes and mode of an existing file;
   - run `git *pins --literal-pathspecs checkout ref -- path` with
     `env=child_env()`;
   - on failure write the kept file back if it is gone or changed (checkout
     removes it before a required filter fails), then raise
     `RuntimeError(stderr)`.

   Also, before `kept()`: collect the names git quotes (first character `"`)
   from `changed_files` and `conflicting_files`, list each as a remaining
   conflict, and skip them in the three loops.
   - new-files loop (about line 923): `kept(file_path)`, then the helper, then
     `resolved_files`. Keep its `except`. No path mapping: an added file has
     no earlier path.
   - rename categorising loop (`for file_path, status in non_conflicting`,
     about line 1200): wrap the body in `try`, append a remaining conflict.
   - simple-copy loop (about line 1306): when `target_file_path == file_path`
     use the helper; keep the text write only for a mapped target. Its
     `except` appends a remaining conflict instead of only warning.
   → verify by `test_ai_path_*`
   Deps: none
   Traps: `kept()` must run before every write; AI output is still written as
   text.
   Skills: none
3. `tests/test_cli_merge_followups.py` (new): the tests of the trial, which
   reuse the helpers of `test_cli_merge_keeps_changes.py`. That file does not
   change.
   → verify by the Tests command
   Deps: 1, 2
   Traps: temporary HOME; `--asyncio-mode=auto`.
   Skills: none
4. `core/worktree.py` `merge_refusal` (line 418): before the other exit check,
   `if merged.returncode == 129: raise WorktreeError("git 2.38 or newer is
   needed to check a merge first")`. Add "Git 2.38+" to
   `apps/backend/README.md` Requirements and `CONTRIBUTING.md` Prereqs.
   → verify by `test_git_too_old_for_the_merge_check_is_named`
   Deps: none
   Traps: none
   Skills: none

## Tests

```
pytest tests/test_cli_merge*.py tests/test_worktree*.py tests/test_merge*.py \
  tests/test_workspace*.py --asyncio-mode=auto
cd apps/web-server && pytest tests/test_keep_local_work.py \
  tests/test_merge_paused_guard.py --asyncio-mode=auto
```

All pass. `ruff check` and `ruff format --check` on the changed files pass.

## Rollback

Revert the squash commit. No data or schema changes.

## Deviations

None yet.

## Evidence

On the trial copy, 2026-12-23, base 55f342c1:

- Tests command: 591 passed, 2 skipped; web-server files 123 passed.
- New tests on old code: 10 failed, 7 passed.
- Without the pins in the checkout argv, 2 new tests fail.
- `ruff check` and `ruff format --check` pass.

## Review triage

Plan review of the first draft, two reviewers. Each was reproduced first.

- Blocker, required filter deletes the file: fixed (kept file written back).
- Blocker, checkout deletes a folder the base filled: fixed (folder refused).
- Major, quoted name deleted or changed on both sides passes: fixed.
- Major, no test for the pins: added `test_ai_path_runs_no_content_filter`.
- Minor, extra `core.hooksPath` flag: dropped.
