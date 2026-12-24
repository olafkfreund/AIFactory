---
status: approved
issue: 2384
---

# Intent: finish the command-line merge follow-ups from #2380

## Problem

Checked against `origin/dev` at 6f245017, in temporary repositories.

1. `_local_changes` (`core/workspace/merge.py`) still reads flags from the
   whole index on every call, and compares names read as text, so a flagged
   name with a carriage return does not match.
2. The AI merge path copies files as text. Worse than the issue says:
   - a binary file changed by the task is skipped with a warning and the
     merge reports success;
   - a CRLF file is written with LF and the merge reports success;
   - a new binary file is reported as a failure and not copied;
   - a binary file the base renamed ends the run with a traceback.
3. Plain command-line path, flagged name with a carriage return: already
   fixed by #2386 (git output is read as bytes). Only a test is missing.
4. A git older than 2.38 has no `merge-tree --write-tree`.
   - The plain merge refuses every merge with git's usage text.
   - The default `--merge` path reads that error as a conflict. It copies and
     stages files without committing and reports success.
5. The AI path reports success for files it did not apply:
   - a name git quotes, also as the new name of a file the base renamed;
   - a file the task emptied and the base renamed;
   - a file the base renamed twice (the change lands in the middle name).

## Proposed outcome

- **O1.** The AI path reads flags only for the path it is about to write, and sees them for any name.
- **O2.** The AI path writes a copied file exactly as the task branch has it, and reports failure for any file it could not apply.
- **O3.** A test shows the plain merge reads a flagged name with a carriage return correctly.
- **O4.** Both merge paths refuse a git that is too old, name 2.38, and change nothing. The requirement is documented.
- **O5.** The AI path reports success only when every changed file was applied, lock files excepted (they are regenerated, as before).

## Affected users and systems

People who run `run.py --spec <id> --merge`. The web portal shares only the
refusal in `core/worktree.py`; its routes do not change.

## Constraints

- No change may lose uncommitted work or report a success that is not one.
- No route file changes. #2373 is merged and changed only the route file.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- A rename by the task stays unapplied; it is now reported instead of passing.
- File names that git quotes (non-ASCII) stay unapplied, on either side of a
  base rename; they are now reported instead of passing. Reading names with
  `-z` is a follow-up.
- A path-mapped file the task emptied is applied as an empty file, only when
  the base did not change its content. Otherwise, or when it cannot be read,
  it is reported and nothing is written.
- A git older than 2.38 is refused, with no fallback.
