---
status: draft
issue: 2384
---

# Intent: finish the command-line merge follow-ups from #2380

## Problem

Checked against `origin/dev` at 55f342c1, in temporary repositories.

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
4. A git older than 2.38 refuses every command-line merge with git's usage
   text. Since #2386 this is every merge, not only those with deleted or
   flagged files.

## Proposed outcome

- **O1.** The AI path reads flags only for the path it is about to write, and sees them for any name.
- **O2.** The AI path writes a copied file exactly as the task branch has it, and reports failure for any file it could not apply.
- **O3.** A test shows the plain merge reads a flagged name with a carriage return correctly.
- **O4.** A git that is too old is refused with a message naming 2.38, and the requirement is documented.

## Affected users and systems

People who run `run.py --spec <id> --merge`. The web portal shares only the
refusal in `core/worktree.py`; its routes do not change.

## Constraints

- No change may lose uncommitted work or report a success that is not one.
- No overlap with #2373, which changes `routes/worktree_merge.py`.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- A rename by the task stays unapplied; it is now reported instead of passing.
- File names that git quotes (non-ASCII) stay unapplied; they are now reported
  instead of passing. Reading names with `-z` is a follow-up.
