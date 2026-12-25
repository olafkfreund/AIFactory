---
status: draft
issue: 2515
spec: spec/2026-12-25-2515-watcher-fixer-worktree.md
tiers:
  1: "heavy - decides where an agent runs and what is committed, reset and pushed"
  2: "light - guide and changelog"
reviewers:
  - agy (plan)   # a second look at the refusal cases and the commit of leftovers
  - agy (diff)   # the implementer's blind spots
files:
  - apps/backend/qa/correction.py
  - apps/web-server/server/services/completion_orchestration.py
  - apps/web-server/server/services/pr_endgame.py
  - tests/test_watcher_fixer_worktree.py          # new
  - tests/test_completion_lands_via_merger.py
  - tests/test_running_task_correction.py
  - tests/test_worktree_actions_ask_fixer.py
  - apps/web-server/tests/test_pause_publish_guard.py
  - guides/pr-endgame.md
  - CHANGELOG.md
  - plan/2026-12-25-2515-watcher-fixer-worktree.md
dependencies: []
---

# Plan: The pull request watcher's fixers run in the task's worktree (#2515)

Decided by the manager on the owner's pre-approval of 2026-12-23. This covers
every decision below.

Intent: `intent/2026-12-25-2515-watcher-fixer-worktree.md`. Spec:
`spec/2026-12-25-2515-watcher-fixer-worktree.md`.

## Before you start

#2503 and #2502 must be on `dev`; rebase the branch on it first.
`land_correction` comes from #2503. The patch below was made and tested on
`dev` at 19405b04 plus #2503 at 95585dca and #2502 at 17a9d6b4; it does not
apply without them.

## Decisions

Both watcher fixers run only in `<project>/.aifactory/worktrees/tasks/<spec>`
with its own `.git` and on the pull request branch (mid-rebase: the rebase's
`head-name`), checked before and after the fixer. Otherwise a warning says why
and the watch ends with `fix_failed` or `merge_conflict_unresolved`. A Job-built
task (build clone only) gets no automatic fix; a person has to fix the pull
request.

`_run_fixer_limited` requires the folder and returns the fixer's result. A fixer,
review or conflict, that does not report a fix gets nothing committed by the
server or pushed. A commit the conflict fixer made in the stopped rebase is
undone with `reset --soft`, so the replayed commit keeps its message and author.
After a review fix, `land_correction(..., push=False)` commits the leftovers,
also ones that were in the worktree before. Untracked `.env*` files are never
added by the server, example files (`.env.example`) included; `land_correction`
logs the names it leaves out. The conflict fixer is told not to run
`git rebase --continue` or `--abort`. The watcher's push, pause check and LFS handling do not
change. The assertion guard takes its baseline from the worktree and only logs.

Not widened: `apply-correction` with a source other than `human_review` and no
`tfactory_task_id` still uses the main checkout. File a follow-up issue.

## Done when

- A review fix, committed by the fixer or not, is on the branch at `origin`; the
  main checkout has the same `HEAD` and a clean status (O1, O2).
- A conflict fixer resolves the files in the worktree and the rebase finishes,
  also when the fixer commits during it (O1, O2).
- No worktree, a plain folder, another clone or another branch: no agent runs and
  the log names the folder (O3).
- A fixer that reports an error, or leaves the branch, pushes nothing (O4).
- The replayed commit keeps its subject and author, and no untracked env file is
  committed (O5).

## Steps

The trial patch `aif2515.patch` and the new test file are the reference.

1. **Code and tests.**
   - `apps/backend/qa/correction.py`: `land_correction` gets
     `*, push: bool = True` and returns True right after the commit when False.
     `_run_fixer_bg` gets `tree: Path | None = None`; when set it is
     `project_dir`, before the hand-back and note branch, and
     `snapshot_correction_workspace(spec_dir, tree)` runs (errors suppressed).
     `land_correction` unstages added files whose name starts with `.env` and
     logs them. It lists them with `--no-renames`, or git pairs an env file with
     a similar deleted file and hides it. The `--no-textconv` flag that #2503
     put on the next `git diff` stays.
   - `pr_endgame.py`, `_resolve_pr_conflicts`: replace `git add -A` with
     `add -u` and `add -A -- . ':(exclude,glob)**/.env*'`.
   - `completion_orchestration.py`: `_run_fixer_limited(spec_dir, tree) -> bool`
     passes `tree`. New `_own_worktree(project_path, spec_id, cwd, branch,
     logger, rebasing=False)`, and `_run_watcher_fixer(...)`: run, raise on False,
     check `_own_worktree` again, and when rebasing with a detached `HEAD` that
     moved, `reset --soft` to the commit before. `_fix_fn` and `_conflict_fixer`
     call `_own_worktree` with `ctx["branch"]` first (the conflict one with
     `rebasing=True`) and run the fixer through `_run_watcher_fixer`. The
     conflict instructions say not to run `git rebase --continue` or `--abort`.
     `_fix_fn`
     then calls `land_correction(spec_dir, tree, push=False)` inside the
     `unpushed` branch and returns False when it fails.
   - Add `tests/test_watcher_fixer_worktree.py`. Give the watcher a real task
     worktree in the three existing test files under `tests/` and in
     `test_pause_publish_guard.py`; the hung-fixer fake takes `**_kwargs`.
   - Check: the command under Tests passes.
   - Traps: `git` answers for the main checkout in a folder without its own
     `.git`. `HEAD` is detached during the conflict rebase. Run tests with a
     temporary `HOME`; they write under `~/.aifactory`.
2. **Documentation.** `guides/pr-endgame.md`, after the auto-feedback loop: where
   the fixers run, the commit, and what happens without a worktree.
   `CHANGELOG.md`, Unreleased, Fixed: one line.
   - Check: both say that Job-built tasks get no automatic fix.

## Tests

`python -m pytest tests/test_watcher_fixer_worktree.py
tests/test_completion_lands_via_merger.py tests/test_pr_endgame_conflict_loop.py
tests/test_one_fixer_per_task.py tests/test_handback_contract.py
tests/test_running_task_correction.py tests/test_worktree_actions_ask_fixer.py
tests/test_qa_correction_task_gc.py tests/test_correction_job.py
tests/test_qa_correction.py apps/web-server/tests/test_pause_publish_guard.py
apps/web-server/tests/test_pr_endgame.py
apps/web-server/tests/test_correction_job_backend.py`, plus every other test
file that names `resolve_pr_conflicts`, `land_correction`, `_run_fixer` or
`correction`, then `ruff check` and
`ruff format --check` on the changed files.

Trial: the 34 files under `tests/`, 656 passed; the 28 web-server files (with
`-o asyncio_mode=auto`, from the repo root), 1005 passed, 1 skipped. New file:
15 passed. With the three source files unchanged, 13 of the 15 fail. Without
`--no-renames`, the rename case fails.

## Rollback

Revert the commit. There is no data, setting or schema change.

## Deviations

## Evidence

## Review triage
