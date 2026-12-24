---
status: approved
issue: 2384
intent: intent/2026-12-23-2384-cli-merge-followups.md
---

# Spec: command-line merge follow-ups

## Design

- O1: `_local_changes` runs `ls-files -v -z -- <path>` for each path and
  blocks on any entry flagged assume-unchanged or skip-worktree, including
  entries under it. No names are compared. A failed read blocks the path.
- O2: new helper `_checkout_from_ref` runs `git checkout <branch> -- <path>`
  with the existing driver and filter pins, literal pathspecs and
  `child_env()`, which turns hooks off. It writes and stages bytes, mode and
  symlinks. A folder at the path is refused before git runs. A non-zero exit
  writes the old file back if git removed or changed it, then raises. It replaces the text copy for new
  files and for modified files that keep their path. `kept()` still runs
  first. Both copy loops and the rename categorising loop turn an error into
  a remaining conflict, so the result is not a success.
- O4: new `merge_tree` in `core/worktree.py` runs the check for both
  `merge_refusal` and `_check_git_conflicts` and raises "git 2.38 or newer is
  needed" on exit 129. `_check_git_conflicts` lets that error through, and the
  smart merge returns it as a refusal.
- O5: these are listed as remaining conflicts and skipped by all loops: a name
  git quotes, on either side of a base rename, and a file the base renamed
  twice. A mapped file is sent to the AI only when both sides have content.
  Otherwise it is copied: unread content is an error. A file the task emptied
  is written empty only when the base content equals the merge-base content;
  else it is a remaining conflict and nothing is written.
  When the base emptied a file the task edited, or there is no rename, git
  already lists it as a conflict and it goes to the conflict merge.
- O3: tests only.

## Alternatives rejected

- `git show` bytes plus `write_bytes`: loses mode and symlinks, keeps three
  steps.
- `git restore`: needs a newer git and runs the same hook.
- A version check at start: more code, and it can disagree with what git does.
- A plumbing fallback for old git: not worth it for a release from 2022.
- Applying renames or reading names with `-z`: a change to which files are
  merged, and a half fix could overwrite base changes.

## Risks

- A merge that reported success before can now report failure (rename,
  quoted name, second base rename, checkout error). Those runs did not apply
  the file, or applied it under the wrong name.
- Text written to a new name by a base rename, and AI output, is written as
  text, so CRLF line ends become LF. Not changed here.
- A folder where a file goes is refused, even an empty one, as before. A
  task that turns a folder into a file is reported: the file is not written,
  and the task's own removals under the folder are still applied.
- A changed submodule pointer is a folder too, so it is reported, not applied.
- With `git lfs` (a required filter, pinned away) a task's LFS files are
  reported and left as they were. A filter that is not required is skipped,
  so the file is written as git stores it, as before.
- If the process dies between git removing a file and the write back, the
  file is missing; it is still in `HEAD` and had no local changes.

## Verification

- O1: tests for the scoped read and for both flags on a name with a carriage
  return.
- O2: byte, mode, symlink and no-hook test; rename and renamed-binary tests;
  required filter, no filter run, quoted names and filled folder tests.
- O3: plain merge tests with a flagged name, edited and not edited.
- O4: both entry points with a `git` on PATH that exits 129 for
  `--write-tree`; the checkout is unchanged.
- O5: one test per case above, and one that shows the emptied cases without a
  false success already reach the conflict merge.
