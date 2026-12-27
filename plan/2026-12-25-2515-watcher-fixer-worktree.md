---
status: approved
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
dependencies:
  - "AIFactory#2503 and #2502 merged: land_correction comes from #2503"
---

# Plan: The pull request watcher's fixers run in the task's worktree (#2515)

Decided by the manager on the owner's pre-approval of 2026-12-23. This covers
every decision below.

Intent: `intent/2026-12-25-2515-watcher-fixer-worktree.md`. Spec:
`spec/2026-12-25-2515-watcher-fixer-worktree.md`.

## Before you start

#2503 and #2502 must be on `dev`; rebase the branch on it first.
`land_correction` and the `human` flag of `_run_fixer_bg` come from #2503. The
change was tried on `dev` at 218b3871 plus #2503 at 8eb40d3b and #2502 at
17a9d6b4; it does not apply without them.

## Decisions

Both watcher fixers run only in `<project>/.aifactory/worktrees/tasks/<spec>`
(not a symlink) with its own `.git` and on the pull request branch (mid-rebase:
the rebase's `head-name`), checked before and after the fixer. The conflict path
is also checked before `resolve_pr_conflicts` fetches and rebases, so nothing is
rebased or pushed in another folder. Otherwise a warning says why
and the watch ends with `fix_failed` or `merge_conflict_unresolved`. A Job-built
task (build clone only) gets no automatic fix; a person has to fix the pull
request.

`_run_fixer_limited` requires the folder and returns the fixer's result. A fixer,
review or conflict, that does not report a fix gets nothing left on the branch
or pushed. A commit the conflict fixer made in the stopped rebase is
undone with `reset --soft` to the `HEAD` recorded before the fixer ran, so the
replayed commit keeps its message and author. A conflict fixer that moves the
rebase on (`REBASE_HEAD` changed or gone) is refused before any reset.
After a failed or refused conflict fixer the branch is as before: the rebase is
aborted, and if the fixer had already ended it, the recorded branch and `HEAD`
are put back with `checkout -qf -B`. The rebase runs with `--no-autostash`, so
this drops only what the abort would drop. The fixer's new non-env files are
staged first, so the abort removes them.

A failed, hung or branch-leaving review fixer is set aside: its commits and
leftovers are saved as `refs/aifactory/failed-fix/<spec>/<sha>` and the task
branch goes back to where it was. A review fixer's work is kept there, and no
later push carries it. If git cannot set it aside (a stale `index.lock`), the
run fails and the work stays in the worktree.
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
- No worktree, a plain folder, a symlink, another clone or another branch: no
  agent runs, nothing is rebased and the log names the folder (O3).
- A fixer that reports an error, or leaves the branch, pushes nothing, also not
  with a later fix (O4).
- A conflict fixer that skips or continues the rebase leaves the branch at its
  old `HEAD` (O4).
- The replayed commit keeps its subject and author, and no untracked env file is
  committed (O5).

## Steps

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
     `add -u` and `add -A -- . ':(exclude,glob)**/.env*'`. Record
     `rev-parse HEAD` and `symbolic-ref -q --short HEAD` before the rebase and add
     `--no-autostash` after the base ref. The three aborts after the fixer call
     a local `abort()`: `rebase --abort`, and when that fails
     `checkout -qf -B <branch> <head>`. The abort for a rebase without
     conflicted files stays plain.
   - `completion_orchestration.py`: `_run_fixer_limited(spec_dir, tree) -> bool`
     passes `tree`. New `_own_worktree(project_path, spec_id, cwd, branch,
     logger, rebasing=False)` (refuses a symlink), and `_run_watcher_fixer(...)`:
     when rebasing, record `HEAD` and `REBASE_HEAD`; run, raise on False, check
     `_own_worktree` again, raise if `REBASE_HEAD` differs, and when `HEAD` is
     detached and moved, `reset --soft` to the recorded `HEAD`. On any raise
     (also the timeout and a cancel): when rebasing, `git add` the untracked
     non-env files that are new since before the fixer; else `_set_aside`. New
     `_set_aside(spec_dir, tree, spec_id, branch, to)`: on the branch,
     `land_correction(..., push=False)`; if the branch tip is not `to`, save it
     with `update-ref` under `refs/aifactory/failed-fix/<spec>/<sha>`, then
     `reset --keep to`, or `update-ref` of the branch when the tree is not on it. `_fix_fn` and `_conflict_fixer`
     call `_own_worktree` with `ctx["branch"]` first (the conflict one with
     `rebasing=True`) and run the fixer through `_run_watcher_fixer`. The
     conflict instructions say not to run `git rebase --continue` or `--abort`.
     `_fix_fn`
     then calls `land_correction(spec_dir, tree, push=False)` inside the
     `unpushed` branch and returns False when it fails. A clean tree (the fixer
     committed itself) returns True. A new closure `_conflict_ready()` returns
     whether `_own_worktree(..., ctx["branch"])` holds (no rebase yet) and is
     passed to `run_pr_endgame` with the conflict fixer. No check of the
     `started` flag of `apply_correction` is needed: the watcher passes
     `confirm=True` and no triage report or tested SHA, so it runs the fixer or
     raises.
   - `pr_endgame.py`: `run_pr_endgame` and `watch_and_finish` get
     `conflict_ready: Callable[[], bool] | None = None`. When it returns False,
     `watch_and_finish` does not call `resolve_pr_conflicts` and ends with
     `merge_conflict_unresolved`.
   - `apps/backend/qa/correction.py`: annotate the `note` dict of
     `apply_correction` as `dict[str, Any]` (mypy).
   - Add `tests/test_watcher_fixer_worktree.py` (23 cases, listed under Tests).
     Give the watcher a real task
     worktree in the three existing test files under `tests/` and in
     `test_pause_publish_guard.py`; the hung-fixer fake takes `**_kwargs`.
   - Check: the command under Tests passes.
   - Traps: `git` answers for the main checkout in a folder without its own
     `.git`. `HEAD` is detached during the conflict rebase. Run tests with a
     temporary `HOME`; they write under `~/.aifactory`.
2. **Documentation.** `guides/pr-endgame.md`, after the auto-feedback loop: where
   the fixers run, the commit, the failed-fix refs, and what happens without a
   worktree.
   `CHANGELOG.md`, Unreleased, Fixed: one line (before the #2501 line).
   - Check: both say that Job-built tasks get no automatic fix.

## Tests

`tests/test_watcher_fixer_worktree.py` drives the real closures with a fake
agent, real git and a local bare origin:

| Test (cases) | Shows |
| --- | --- |
| review fix is committed and pushed from the worktree (2) | O1, O2 |
| conflict fixer resolves in the worktree (2) | O1, O2, O5 |
| no fixer without the task worktree (5: none, plain folder, other branch, build clone, symlink) | O3 |
| the watch does not rebase another folder (2: build clone, plain folder) | O2, O3 |
| a failed review fix, committed or not, is not pushed then or later (2) | O4 |
| a failed conflict fixer does not resolve, even with the markers gone; its new file is gone | O4 |
| nothing is pushed after a branch switch or a failed commit (2) | O4 |
| a fixer that moves the rebase loses no commit: stops again, continues to the end, skips (3) | O4, O5 |
| an env file is not committed, also as a rename (2) | O5 |
| the assertion guard compares the worktree with itself (2; the harmless case passes on old code too) | the guard |

Run `python -m pytest` on it and on every test file under `tests/` and
`apps/web-server/tests/` that names `resolve_pr_conflicts`, `land_correction`,
`_run_fixer`, `correction`, `watch_and_finish` or `run_pr_endgame` (the
web-server files with `-o asyncio_mode=auto`, from the repo root). Then
`ruff check`, `ruff format --check` and `mypy --strict` counts on the changed
files: none may rise.

Trial: `tests/` 477 passed; web-server 781 passed, 1 skipped. With the three
source files unchanged, 22 of the 23 new cases fail. Without `--no-renames`, the
rename case fails.

## Rollback

Revert the commit. There is no data, setting or schema change.

## Deviations

- The two helpers take the spec folder instead of the project and the id (lint limit).
- New files of a conflict fixer are made known to git also after a reported fix, so an
  aborted rebase drops them (diff review).

## Evidence

- 1 red: `pytest tests/test_watcher_fixer_worktree.py` with dev's code → 23 failed, 1 passed
- 1: `pytest` over the watcher, fixer, conflict and worktree tests → 4274 passed, 28 skipped
- 1: `pytest apps/web-server/tests` → 2984 passed, 1 skipped
- 1: the four lint and type gates against dev → 0 regressed
- 2: 862debbe
- O1: `pytest tests/test_watcher_fixer_worktree.py` → 24 passed
- O2: `pytest tests/test_watcher_fixer_worktree.py` → 24 passed
- O3: `pytest tests/test_watcher_fixer_worktree.py` → 24 passed
- O4: `pytest tests/test_watcher_fixer_worktree.py` → 24 passed
- O5: `pytest tests/test_watcher_fixer_worktree.py` → 24 passed

## Review triage

- agy-plan r1: 6 findings
- agy-plan r1 F1 [blocker] conflict path fetches and rebases before the worktree check, then can force-push the base branch or move the main checkout => fixed (apps/web-server/server/services/pr_endgame.py: conflict_ready gates resolve_pr_conflicts; completion_orchestration.py: _conflict_ready; tests/test_watcher_fixer_worktree.py::test_the_watch_does_not_rebase_another_folder)
- agy-plan r1 F2 [blocker] reset --soft after a fixer ran rebase --continue drops replayed commits => fixed (completion_orchestration.py: _run_watcher_fixer refuses when REBASE_HEAD changed; pr_endgame.py: _resolve_pr_conflicts restores the recorded branch and HEAD when the fixer ended the rebase; test_a_fixer_that_moves_the_rebase_loses_no_commit: stops_again, completes, skips)
- agy-plan r1 F3 land_correction could commit when apply_correction did not start the fixer; clean-tree return unverified => rejected: the watcher passes confirm=True with no triage report, tested SHA or tfactory_task_id, so every started=False return in apps/backend/qa/correction.py is unreachable and it runs the fixer or raises; land_correction(push=False) returns True on a clean tree (test_review_fix_is_committed_and_pushed_from_the_worktree[True] passes)
- agy-plan r1 F4 plan lists no tests, points to absent files, two tests pass on the old code => fixed (plan Tests table; the patch reference is gone; only the harmless assertion-guard control passes on the old code)
- agy-plan r1 F5 dependencies: [] contradicts Before you start => fixed (plan/2026-12-25-2515-watcher-fixer-worktree.md frontmatter)
- agy-plan r1 F6 a symlink at the task worktree path can lead to the main checkout => fixed (completion_orchestration.py: _own_worktree refuses a symlink; test_no_fixer_without_the_task_worktree[linked_main])
- agy-diff r1: 3 findings
- agy-diff r1 F1 [blocker] a new file of a refused conflict fix stays and is pushed later => fixed (tests/test_watcher_fixer_worktree.py::test_a_fix_with_markers_left_leaves_no_new_file)
- agy-diff r1 F2 a failed commit after a reported fix is not set aside => rejected: setting it aside starts with the same commit and would fail the same way; the change is the fix the agent reported, it stays on the task's branch and nothing is pushed in that round
- agy-diff r1 F3 the plan's files do not name the intent and the spec => rejected: a task's own documents are left out of that list by the rule
