---
status: approved
issue: 2381
intent: intent/2026-12-23-2381-keep-local-work.md
---

# Spec: refuse, or leave the checkout alone

## Design

### 1. One refusal check for every local merge (O1)

`WorktreeManager._merge_refusal` (`apps/backend/core/worktree.py`) already
refuses a command-line merge that git would let run over local work. Its merge
part moves to a function, `merge_refusal(project_dir, base, branch, pins)` in
the new `apps/backend/core/merge_refusal.py`, that also refuses what is in the
way of a new file. A function, because building a `WorktreeManager` can rewrite
`core.bare` and replaces a base it does not accept. The branch-switch check
stays in `WorktreeManager`.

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
`resolve_worktree_conflicts` in `worktree_merge.py`) call the same check, then
do their last pause check, then merge. They return the reason. They gain the
older refusals (locally deleted, assume-unchanged and skip-worktree files) with
it. The base is `HEAD`, so a detached checkout works; the resolve route checks
the same pinned commit it merges.

`merge_worktree` also deletes `.aifactory-security.json` and
`.aifactory-status` from the checkout before it knows whether anything will be
merged. That goes, as it did for the command line in #2380: if the branch adds
one of them, the refusal names it.

### 2. Say what to do next (O2)

- `resolve-uncommitted`: the success message names the merged files and says
  they are not committed yet.
- The web page's combined merge stops after that step when files were merged,
  and shows the message. Today it runs on into a merge that must refuse.
- When git refuses the merge over local files, the merge route returns git's
  own text, which names them, instead of a reference number. The web page shows
  that text; today it replaces it with a general sentence.

### 3. Fast-forward or leave alone (O3)

In `clone_or_update`, `pull --ff-only` becomes
`merge --ff-only --no-autostash --no-overwrite-ignore @{upstream}`: the fetch
just above already has the commits, so no second network call can fail, and git
honours the ignore flag on a fast-forward. If it fails, the clone is left as it
is and a warning says it was not updated. `reset --hard` and `clean -fd` go.

A clone with changes to tracked files (staged, edited or deleted) is not
updated at all, because git restores a deleted file without a word. When it is
on another branch than the one asked for, the call fails, as it already does
when git refuses the switch. `checkout <branch>` runs only when the branch
differs, with `--no-overwrite-ignore`.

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

In both conflict loops, read the file as bytes, and just before writing check
that it is still a regular file with the same bytes. A link is never written
through. When it differs, do not write or stage it; report it as failed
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
- Edits hidden from git (assume-unchanged, skip-worktree) in a clone made from
  a URL are left to git's own behaviour.
- Merges refused now used to run. The message names the files.
- A file created between the check and the merge can still be overwritten; the
  same small window exists between the comparison and the write in 6.
- `git merge-tree` now runs for every local merge: one extra in-memory merge.
- Out of scope: the user-requested `git pull` button overwrites ignored files
  as git does by default.

## Verification

- O1: real-repository tests for the command line and both routes: ignored file,
  untracked file, ignored directory in the way of a file, ignored file in the
  way of a directory; a merge beside an unrelated ignored file still works;
  detached `HEAD` and an unusual branch name; a pause set during the check;
  both AIFactory files with the user's content; and git's own flag behaviour.
- O2: route test for the message and for git's text; a frontend test that no
  merge call follows a resolve that merged files.
- O3: real-repository tests with a dirty, a diverged and an ignored-file clone,
  and a failing git command: nothing removed, the call succeeds; a locally
  deleted file, a staged edit, and another branch asked for; a clean clone
  still moves to the newest commit.
- O4: a test per value of `isolated`, and one that the coder passes it.
- O5: squash with a failing hook: same `HEAD`, index and files.
- O6: a resolver stub that edits the file, changes only its line endings, or
  replaces it with a link: the change survives and is not staged, in both loops.
