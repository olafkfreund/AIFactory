---
status: draft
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
  a remaining conflict, so the result is not a success. A name that git quotes
  is listed as a remaining conflict and skipped by all three loops.
- O4: `merge_refusal` raises "git 2.38 or newer is needed" on exit 129.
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
  quoted name, checkout error). Those runs did not apply the file.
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
- O4: test with `merge-tree` exiting 129.
