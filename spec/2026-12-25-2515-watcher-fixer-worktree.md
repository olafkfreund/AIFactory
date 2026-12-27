---
status: approved
issue: 2515
intent: intent/2026-12-25-2515-watcher-fixer-worktree.md
---

# Spec: The pull request watcher's fixers run in the task's worktree (#2515)

Decided by the manager on the owner's pre-approval of 2026-12-23. This covers
every decision below.

## Design

`completion_orchestration.py` builds both fixers and knows the project, the task
and the pull request branch, so it decides the folder. A new `_own_worktree`
returns `.aifactory/worktrees/tasks/<spec>` only when the watcher's folder is
that path, it is not a symlink, it has its own `.git` and it is on the pull
request branch. In the
middle of a rebase `HEAD` is detached, so the conflict case reads the rebase's
`head-name`. A refusal logs a warning and the fixer returns False. The watch ends
with `fix_failed` (review) or `merge_conflict_unresolved` (conflict), and the
pull request stays open.

The rebase of the conflict path runs before its fixer. So `watch_and_finish`
takes `conflict_ready`, the same check, and calls it before
`resolve_pr_conflicts`. When it says no, nothing is fetched, rebased or pushed
and the watch ends with `merge_conflict_unresolved`.

`_run_fixer_bg` gets `tree`. When it is set, the agent runs there, and the
assertion guard's baseline is taken from that tree, not from the main checkout.
`_run_fixer_limited` requires it, so no watcher call can fall back to the main
checkout, and returns the fixer's result.

A new `_run_watcher_fixer` serves both fixers. It raises, with a warning, when
the fixer reports no fix, and it checks the worktree and branch again after the
fixer. The fixer prompt tells the agent to commit. In a stopped rebase that
commit would replace the replayed one, so it is undone with `reset --soft` and
`rebase --continue` commits the changes with the original message and author.
The reset goes to the `HEAD` recorded before the fixer. It is only safe while
the rebase is at the same commit: a fixer that ran `rebase --continue` or
`--skip` has changed `REBASE_HEAD`, and a reset then would drop replayed
commits. Such a fixer is refused.

A refused or failed conflict fixer may have ended the rebase itself, so
`rebase --abort` has nothing to abort and the branch keeps a skipped commit or
an unverified resolution. `_resolve_pr_conflicts` records the branch and `HEAD`
before the rebase and, when the abort fails after the fixer ran, puts them back
with `checkout -qf -B <branch> <head>`. The rebase runs with `--no-autostash`,
so it starts on a clean tree and `-f` drops only what the abort would drop. New
files of a failed conflict fixer are staged, so the abort removes them too and a
later `git add` cannot publish them.

A failed, hung or branch-leaving review fixer is set aside by `_set_aside`: what
it left is committed (`land_correction(..., push=False)`), the branch tip is
saved as `refs/aifactory/failed-fix/<spec>/<sha>`, and the task branch goes back
to the `HEAD` recorded before the fixer (`reset --keep`, or `update-ref` when
the fixer left the branch). A later push therefore does not carry a failed fix.

After a review fix, `land_correction(spec_dir, tree, push=False)` (the #2503
helper) commits what the fixer left uncommitted, without bookkeeping files. The
watcher's own push stays as it is, with its pause check and its warn-and-push
handling of LFS (#1721).

AIFactory copies `.env*` files into task worktrees. Neither `land_correction` nor
the `git add` of the conflict path in `pr_endgame.py` adds an untracked one.
`land_correction` turns rename detection off for this check, so an env file
cannot pass as a rename of a deleted file, and it logs the names it leaves out.

The conflict fixer's instructions say not to run `git rebase --continue` or
`--abort`; `resolve_pr_conflicts` does that.

## Alternatives rejected

- Choose the folder inside `_run_fixer_bg` from the spec folder (the #2503
  `human` flag). It does not know the pull request branch, fails on the detached
  `HEAD` of a rebase, and brings the portal note's assertion guard with it.
- Let `land_correction` also push. It does not push when the LFS upload fails,
  which changes #1721, and a pause would not reach the watcher as an exception.
- Run the fixer in the build clone of a Job-built task. The clone is on the base
  branch.

## Risks

- A Job-built task loses the automatic fix. Today that fix runs in the main
  checkout and never reaches the branch, so nothing that works is lost.
- Changes already uncommitted in the worktree before the fixer are committed and
  pushed with the fix, as #2503 does for a portal note. The new head is reviewed
  again before any merge.
- An env file that the fixer itself commits or stages is still pushed. A new
  `.env*` file of any kind, also an example file, is left uncommitted. The env
  rule in `land_correction` also applies to #2503's portal note. The conflict
  path leaves such a file out without a log line.
- Changes that were uncommitted in the worktree before a failed review fixer
  move to the failed-fix ref with its work. They are kept, not lost.
- The failed-fix refs are never pushed or removed by the server.
- If git cannot set a failed review fix aside (for example a stale
  `index.lock`), the run fails and the work stays in the worktree, where a later
  fix could publish it.
- A new untracked `.env*` file of a failed fixer stays in the worktree.
- With `rebase.autoStash` set, a dirty worktree now ends the conflict rebase
  instead of being stashed.
- The assertion guard only logs for the watcher, as before.

## Out of scope

`apply-correction` with a source other than `human_review` and no
`tfactory_task_id` still runs its fixer in the main checkout (`execution.py`,
read from code, not run). It needs its own issue.

## Verification

`tests/test_watcher_fixer_worktree.py` drives the real closures with a fake
agent, real git and a local bare origin: 23 cases. On the old code 22 fail; the
harmless assertion-guard case passes there. Three existing test files that hand
the watcher a folder that is not a task worktree get a real one.
