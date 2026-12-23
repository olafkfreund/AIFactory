---
status: approved
issue: 2381
intent: intent/2026-12-23-2381-keep-local-work.md
---

# Spec: refuse, or leave the checkout alone

## Design

### 1. One refusal check for every local merge (O1)

`WorktreeManager._merge_refusal` (`apps/backend/core/worktree.py`) already
refuses a command-line merge that git would let run over local work. It becomes
public (`merge_refusal`) and also refuses what is in the way of a new file.

It already computes the tree the merge writes (`git merge-tree`). For each path
that tree adds compared with `HEAD`, the merge is refused when:

- something untracked is at that path (a file, a link, or a directory holding
  anything untracked); or
- a parent of that path is an untracked file or link.

`git ls-files --others` without exclude rules decides "untracked", so ignored
files count. The early return for checkouts without deleted or flagged files
goes away, because the tree is now always needed.

The branch switch before a command-line merge gets `--no-overwrite-ignore`,
which git honours for `checkout`.

The two web routes that run `git merge` (`merge_worktree` and
`resolve_worktree_conflicts` in `worktree_merge.py`) call the same check just
before the merge, after their last pause check, and return the reason. They
gain the older refusals (locally deleted, assume-unchanged and skip-worktree
files) with it. The base is the branch the checkout sits on.

### 2. Say what to do next (O2)

- `resolve-uncommitted`: the success message names the merged files and says
  they are not committed yet.
- The web page's combined merge stops after that step when files were merged,
  and shows the message. Today it runs on into a merge that must refuse.
- When git refuses the merge over local files, the merge route returns git's
  own text, which names them, instead of a reference number.

### 3. Fast-forward or leave alone (O3)

In `clone_or_update`, `pull --ff-only` becomes
`merge --ff-only --no-autostash --no-overwrite-ignore @{upstream}`: the fetch
just above already has the commits, so no second network call can fail, and git
honours the ignore flag on a fast-forward. If it fails, the clone is left as it
is and a warning says it was not updated. `reset --hard` and `clean -fd` go.
`checkout <branch>` gets `--no-overwrite-ignore` too.

Registration still succeeds on a dirty clone (#738), now without the newest
commits in the checkout. Builds are not affected: `_resolve_start_point` cuts
every task branch from the fetched origin tip.

### 4. Roll back only an isolated build (O4)

`self_heal_subtask` takes `isolated: bool = False` and passes no rollback
unless it is true. `coder.py` passes `source_spec_dir is not None`, the signal
`run_gates.py` already uses for a `--direct` build. Without a rollback the
subtask is still reported as escalated.

### 5. Squash (O5)

No code change; a test pins it with a commit hook that fails.

### 6. Check the file before writing the AI's answer (O6)

In both conflict loops, compare the file with what was sent to the AI just
before writing. When it differs, do not write or stage it; report it as failed
with "changed while it was being resolved".

## Alternatives rejected

- **`git merge --no-overwrite-ignore`** (suggested in the #2374 spec). Tested
  with git 2.54: it protects a fast-forward only. A real merge still overwrote
  the file.
- **Move the ignored file aside.** Refusing is simpler and changes nothing the
  user has to find again.
- **Make the merge succeed over the merged files** by updating the index and
  the branch without touching them. Much more plumbing for one commit saved.
- **Save the clone's state to a backup ref, then reset.** Keeps the data but
  takes a user's merged work out of their checkout every poll.
- **Detect a linked worktree in `Checkpointer.rollback`.** A user can run
  `--direct` inside their own linked worktree.

## Risks

- A dirty or diverged clone stays behind until someone cleans it. The warning
  repeats on each poll.
- Merges refused now used to run. The message names the files.
- A file created between the check and the merge can still be overwritten; the
  same small window exists between the comparison and the write in 6.
- `git merge-tree` now runs for every local merge: one extra in-memory merge.
- Out of scope: the user-requested `git pull` button overwrites ignored files
  as git does by default.

## Verification

- O1: real-repository tests for the command line and both routes: ignored file,
  untracked file, ignored directory in the way of a file, ignored file in the
  way of a directory; a merge beside an unrelated ignored file still works.
- O2: route test for the message and for git's text; a frontend test that no
  merge call follows a resolve that merged files.
- O3: real-repository tests with a dirty, a diverged and an ignored-file clone,
  and a failing git command: nothing removed, the call succeeds; a clean clone
  still moves to the newest commit.
- O4: a test per value of `isolated`, and one that the coder passes it.
- O5: squash with a failing hook: same `HEAD`, index and files.
- O6: a resolver stub that edits the file: the edit survives, not staged.
