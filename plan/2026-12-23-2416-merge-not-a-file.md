---
status: approved
issue: 2416
tiers:
  1: "standard - a one-line check in three readers, with regression tests"
  2: "standard - one more refusal in an existing check, with regression tests"
reviewers:
  - agy  # plan review, before approval
  - agy  # diff review; Claude implements
files:
  - plan/2026-12-23-2416-merge-not-a-file.md
  - apps/backend/core/workspace/merge.py
  - apps/backend/merge/file_evolution/modification_tracker.py
  - apps/backend/merge/timeline_git.py
  - apps/backend/merge/timeline_tracker.py
  - tests/test_cli_merge_not_a_file.py
  - tests/test_cli_merge_submodule.py
  - CHANGELOG.md
dependencies: []
---

# Plan: a changed path that is not a file must not stop the smart merge (#2416)

## Why

`refresh_from_git` (`merge/file_evolution/modification_tracker.py`) reads each
changed path from the task worktree after `current_file.exists()`. A folder
exists too, so `read_text` raises `IsADirectoryError`. Only `CalledProcessError`
is caught there.

Reproduced with temporary repositories, on a changed submodule, a folder put
where a file was, and a link repointed to a folder. `run.py --merge` prints
`Smart merge error: [Errno 21] Is a directory` and runs a plain `git merge`.
If the branches also conflict, the build is not merged. The same call serves
the merge preview (`cli/workspace_commands.py`).

Two more readers in the merge package have the same test.
`capture_worktree_state` (`merge/timeline_tracker.py`) stops at the first
folder and records none of the files after it.
`get_worktree_file_content` (`merge/timeline_git.py`) raises.

## Proposed outcome

- **O1.** A changed submodule, link to a folder, or folder in place of a file
  does not stop the smart merge.
- **O2.** A changed submodule in a conflicting merge is still left for the user.
- **O3.** A link changed only by the task merges as a link, as before.
- **O4.** A path that both sides changed, and that is a symbolic link on either
  side, is left for the user with a reason. It is never written as text.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23:

- The three readers use `is_file()` instead of `exists()`. A path that is not a
  regular file is recorded as deleted (refresh), skipped (timeline capture) or
  empty (timeline read), as a missing path already is.
- `is_file()` follows links. A link to a file reads the target's text, as today.
  A link to a folder and a broken link count as no file.
- Git does the writing from refs, so the recorded `""` never becomes file
  content.
- `baseline_capture.py` needs no change: `storage.read_file_content` already
  catches the error and the path is skipped.
- `core/workspace/merge.py` gets one more refusal, in the check #2411 added
  before the conflict route. When both sides changed a path to different
  entries and either entry has mode 120000, the path is skipped and reported:
  "a symbolic link changed on both sides, not merged". Without it, the route
  reads the link's target as text, merges it with the other side's text and
  writes a regular file, and reports success. Tried: four of four cases where
  the task made the link lost it, for a link to a folder and to a file. For a
  link to a file this can happen on dev already; for a link to a folder the old
  crash hid it.
- This branch builds on #2411 and is built after that is merged.

Known limits, checked, when the branches also conflict (the smart merge is now
reached):

- A folder in place of a file (`f/a.txt` is "under a file") and a link
  repointed to another target (#2380) are refused, and nothing is written.
  Before this change both ended unmerged too, through the plain `git merge`.
  The same results were seen with the `merge.py` of the #2411 branch.
- A submodule repinned by both sides is left to the user.
- A submodule repinned only by the task is also left to the user, but the other
  files are staged and the reason given is "a folder is in the way". The old pin
  stays; no merge commit is pending, so the task branch keeps its pin. Before,
  nothing was written. Fixing this is in `merge.py`: a follow-up.
- The same holds for a submodule that both sides repinned: sibling files of the
  task can be staged although the merge ends as not done, as with every other
  conflict that is left for the user since #2411. No commit is made.
- Two readers of a file at a ref (`timeline_git.py`, `git_utils.py`) raise on a
  submodule path. Not reproduced here; recorded in #2419.
- New submodules and links, and a file turned into one, are merged and staged.

Not changed: the by-ref branch of `refresh_from_git` reads git, not the
worktree. For a folder, `git show head:path` returns a tree listing, recorded
as the new text. It only feeds analysis; git writes the merge from refs.

Rejected: catching `OSError` around the read, which would hide real read
errors; reading the submodule pin, which nothing here uses.

Documentation: `CHANGELOG.md`, Unreleased, Fixed. No guide or API text
describes this behaviour.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 no smart merge error | `pytest tests/test_cli_merge_not_a_file.py` | pre-merge |
| O2 submodule left for the user | `pytest tests/test_cli_merge_not_a_file.py -k submodule` | pre-merge |
| O3 links as before | `pytest tests/test_cli_merge_not_a_file.py -k link` | pre-merge |
| O4 link conflict left for the user | `pytest tests/test_cli_merge_not_a_file.py -k both_sides` | pre-merge |

## Steps

1. In `apps/backend/merge`, change `exists()` to `is_file()` at
   `file_evolution/modification_tracker.py:287` (with a comment saying why, and
   the `else` comment "No file there any more"),
   `timeline_tracker.py:573` and `timeline_git.py:266`.
   Add `tests/test_cli_merge_not_a_file.py`: a folder in place of a file (with
   and without a conflict), a real submodule repinned on both sides, links to a
   file, to a folder and broken (with and without a conflict), the refresh
   and timeline readers on a folder, and the refresh's text for a link to a
   file. It imports the helpers of
   `test_cli_merge_keeps_changes.py` and names `_isolated_git` in `__all__`.
   In `tests/test_cli_merge_submodule.py` remove the four lines (comment and
   `rmdir`) that worked around this bug. Add the `CHANGELOG.md` entry under
   `## [Unreleased]`, `### Fixed`.
   -> verify: `pytest tests/test_cli_merge*.py --asyncio-mode=auto` passes; the
   new file gives 6 failed, 5 passed without the code change and 11 passed with
   it.
   Deps: none
   Traps: the submodule test needs `-c protocol.file.allow=always`. The refresh
   records only paths with a baseline, so its test captures baselines first.
   Run tests with a temporary `HOME`.
   Skills: none

2. In `apps/backend/core/workspace/merge.py`, in the loop over the changed
   files that #2411 added, refuse a path that both sides changed differently
   when either side is a link. The "git could not list it" reason stays first.
   Add `test_a_link_changed_on_both_sides_is_left_for_the_user` to
   `tests/test_cli_merge_not_a_file.py`: the link made by the task or by the
   base, to a folder or a file, on a file both know or a new one. The base's
   entry must be unchanged, and where the task made the link the merge must
   report the path.
   -> verify: `pytest tests/test_cli_merge*.py --asyncio-mode=auto` passes; the
   cases where the task made the link fail without this step.
   Deps: 1
   Traps: `_apply_path_mapping` gives the base's name of a renamed file; use the
   entries the loop already read.
   Skills: none

## Post-merge

None.

## Tests

With `--asyncio-mode=auto`: `tests/test_cli_merge*.py`, `tests/test_merge*.py`,
`tests/test_worktree_merge_dirty.py`, `apps/backend/merge/test_merge_policy.py`,
and in `apps/web-server/tests`
`test_control_plane_reads_the_pushed_work.py`,
`test_no_worktree_head_as_branch.py` and
`test_semantic_conflicts_read_the_pushed_work.py`. Ruff check and format.

## Rollback

Revert the one commit. No data or setting changes.

## Deviations

- Step 2: the check also refuses a link where the base renamed the file, even
  if the base did not edit it: the route would write the link's target into the
  renamed file. A path that is new since the merge base is looked up under its
  own name, not through the renames, and "git could not list it" is checked for
  such a path too. Found by the code review; three test cases added.
- Step 2: one lookup, `mapped()`, now gives the base's name of a path in all six
  places of `_resolve_git_conflicts_with_ai`, and never renames a file the task
  added. Before, a new file of the task could be merged into an unrelated file
  that the base had renamed from the same name, and overwrite it. Found by the
  second code review; reproduced; two test cases added.

## Evidence

- 1 red: `pytest tests/test_cli_merge_not_a_file.py tests/test_cli_merge_submodule.py` on the old code → 17 failed, 15 passed
- 1: `pytest tests/test_cli_merge*.py tests/test_merge*.py tests/test_worktree_merge_dirty.py apps/backend/merge/test_merge_policy.py` → 451 passed
- 1: `pytest` on the three web-server merge files → 13 passed
- 2 red: `pytest tests/test_cli_merge_not_a_file.py -k both_sides` with step 1 only → 4 failed, 4 passed; `-k "renamed or unrelated"` before the review fix → 3 failed
- 2: `pytest tests/test_cli_merge_not_a_file.py` → 24 passed
- 2: `cq_ratchet.py` with ruff and with mypy → no regression
- O1: `pytest tests/test_cli_merge_not_a_file.py` → passed, red on the old code
- O2: `pytest tests/test_cli_merge_not_a_file.py -k submodule` → passed
- O3: `pytest tests/test_cli_merge_not_a_file.py -k merged_as_a_link` → passed
- O4: `pytest tests/test_cli_merge_not_a_file.py -k both_sides` → passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 [blocker] A link to a folder changed on both sides would be merged as text and lost => fixed (00c5db7aca)
- agy-plan r1 F2 A both-sides submodule conflict can stage sibling files; the known limits missed it => fixed (00c5db7aca)
- agy-plan r1 F3 Two readers of a file at a ref raise on a submodule path => deferred: #2419
- agy-plan r1 F4 Verification gaps: a file after the folder is asserted, the link conflict gets its own test => fixed (00c5db7aca)
- agy-diff r1: 3 findings
- agy-diff r1 F1 [blocker] A link in place of a file the base renamed is merged as text into the renamed file => fixed (b8498b191d)
- agy-diff r1 F2 A new path is mapped through an unrelated rename of the base => fixed (b8498b191d)
- agy-diff r1 F3 The could-not-list reason is skipped for a new path => fixed (b8498b191d)
- agy-diff r2: 3 findings
- agy-diff r2 F1 [blocker] A new file of the task is still mapped through an unrelated rename in other places and can overwrite that file => fixed (60752833fc)
- agy-diff r2 F2 A new file already copied is later reported as not applied when git cannot list it => fixed (60752833fc)
- agy-diff r2 F3 The unrelated-rename test does not check the merge's result => fixed (60752833fc)
