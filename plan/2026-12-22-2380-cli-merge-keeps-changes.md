---
status: approved
issue: 2380
spec: spec/2026-12-22-2380-cli-merge-keeps-changes.md
tiers:
  1: "heavy — data loss in the project checkout"
  2: "heavy — data loss, writes files directly"
  3: "heavy — commits in the build tree used by concurrent waves"
  4: "light — two messages, covered by step 1 tests"
reviewers:
  - codex  # plan review: second provider on a data-loss design
  - codex  # diff review; use another provider if Codex implements
files:
  - intent/2026-12-22-2380-cli-merge-keeps-changes.md
  - spec/2026-12-22-2380-cli-merge-keeps-changes.md
  - plan/2026-12-22-2380-cli-merge-keeps-changes.md
  - apps/backend/core/worktree.py
  - apps/backend/core/workspace/merge.py
  - apps/backend/core/workspace/finalization.py
  - apps/backend/agents/parallel_integration.py
  - tests/test_cli_merge_keeps_changes.py
  - tests/test_worktree_merge_dirty.py
dependencies: []
---

# Plan: a command-line merge keeps uncommitted work (#2380)

## Decisions

Base `dev`. PR #2382 is squash-merged first; then merge `origin/dev` into this
branch (no rebase, no force push).

- Never stash. Never delete `.aifactory-security.json` or `.aifactory-status`.
- `merge_worktree`: refuse when `MERGE_HEAD` exists; `git merge
  --no-autostash`; `merge --abort` only when `MERGE_HEAD` exists afterwards.
- Before checkout refuse when a locally deleted path (`git diff --no-ext-diff
  --no-textconv --no-renames --name-only -z --diff-filter=D HEAD`) is in
  `HEAD` against the base branch, or in `<base>...<task>` (same flags). A
  branch switch restores a deleted file. A failed git read refuses.
- Same refusal, same path set, for a path marked assume-unchanged or
  skip-worktree (`git ls-files -v`: lowercase tag or `S`): git does not see
  its edits, and a refused `git merge` can still reset an assume-unchanged one.
- When the base is not the current branch, refuse before checkout if anything
  is staged (`git diff --cached --quiet`): the switch can absorb a staged edit.
- Failure output: git's stdout and stderr (conflicts are on stdout), then "commit or move these files, then run the
  merge again". `delete_after` acts only after a merge, as now.
- `_unstage_gitignored_files` runs only when `MERGE_HEAD` exists.
- AI path: helper `_local_changes(project_dir, paths)` in `merge.py`: a pending
  `MERGE_HEAD`, or `git --literal-pathspecs status --porcelain -z
  --untracked-files=all --ignored -- <paths>`; a failed read counts as changed.
  Check all target paths (mapped changed and conflicting files) before the
  first write: return failure, and `merge_existing_build` returns `False`
  without falling back to `git merge`. Check each path again right before its
  write or unlink: a hit becomes a remaining conflict. A target that is a
  symlink, or under one, counts as changed (`write_text` follows links); so
  does one with `st_nlink > 1`, or marked assume-unchanged or skip-worktree.
- A file edited while the AI runs is left as edited and reported; files the
  run already wrote stay, as with any unresolved conflict today.
- Every git call that takes these paths (`add`, `reset`, `status`) uses
  `--literal-pathspecs` and `--`.
- Parallel: `commit_artifact_gitignore(path)` in `worktree.py` commits only
  `.gitignore`, only when the index is clean and the working content equals
  `HEAD`'s plus the block starting `_GITIGNORE_HEADER`. Called once before the
  waves in `parallel_integration.py`.
- Out of scope: ignored files under plain git (#2381); uncommitted work in the
  task worktree removed by `delete_after`; the web merge routes.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 local work not needed by the merge is unchanged | steps 1 and 2 whole-checkout tests | pre-merge |
| O2 refusals change no file, name the files, report failure | steps 1 and 2 tests | pre-merge |
| O3 interruption leaves work in place | step 1 interrupt tests | pre-merge |
| O4 branch and worktree kept without a merge | step 1 `delete_after` tests | pre-merge |
| O5 unrelated dirty and parallel wave merges succeed | steps 1 and 3 tests | pre-merge |

## Steps

Write each step's tests first in `tests/test_cli_merge_keeps_changes.py`, run
them, record the failure, then change code. One `snapshot(repo)`: every file
outside `.git`, `.aifactory` and `.worktrees` (ignored too) with bytes and
mode, `git ls-files -s`, stash ids, current branch, `MERGE_HEAD`. Each test asserts that only
the paths the merge brought differ.

1. `core/worktree.py` `_do_merge_locked` (1219-1323) and
   `_unstage_gitignored_files` (611): the merge decisions above. Tests: each
   dirty state of the spec table, unrelated and overlapping, commit and
   `no_commit`; conflict; failed checkout; merge in progress (resolved and
   not); a locally deleted file with another version on the base branch stays
   absent; assume-unchanged and skip-worktree edits are refused and kept; a
   staged edit equal to the base branch's version, from another branch, is
   refused on the original branch; a conflict's output names the file; `merge.autostash=true`; `KeyboardInterrupt` at checkout and merge;
   `delete_after`. Change `tests/test_worktree_merge_dirty.py`: the dirty
   `.gitignore` is now refused and kept.
   → verify by `pytest tests/test_cli_merge_keeps_changes.py tests/test_worktree_merge_dirty.py`
   Deps: none. Traps: keep `pins`, `_git_env`, the base-repo lock; read the
   trailer block as now. Skills: none
2. `core/workspace/merge.py` `_resolve_git_conflicts_with_ai` (718-1270) and
   `merge_existing_build` (276-299): helper, up-front and per-write checks.
   Tests with `_run_parallel_merges` stubbed: diverged branches with an edit at
   a conflicting path, a changed path and an untracked new path; unrelated dirt
   succeeds; an edit made inside the stub survives; a symlink target and its
   locally edited referent are unchanged; a hard-linked and an assume-unchanged
   target keep their bytes; a path named `*.txt` stages no other
   file.
   → verify by the same new test file
   Deps: none. Traps: writes and `add` happen at several sites; cover all,
   deletions too. Skills: none
3. `core/worktree.py` `commit_artifact_gitignore`, called in
   `agents/parallel_integration.py` near line 532. Test: real build worktree
   and child worktree; the child merge succeeds; with a user edit also in
   `.gitignore` nothing is committed.
   → verify by the new test file and `pytest tests/test_parallel_merge_fail_reset.py`
   Deps: 1. Traps: never commit other files; hooks stay pinned off. Skills: none
4. `merge.py:330` and `finalization.py:206`: say the merge did not happen and
   point to the message above, not "conflict".
   → verify by `pytest tests/test_workspace.py`
   Deps: 1. Traps: none. Skills: none

## Tests

```
pytest tests/test_cli_merge_keeps_changes.py tests/test_worktree_merge_dirty.py \
  tests/test_worktree.py tests/test_workspace.py tests/test_worktree_security_gate.py \
  tests/test_parallel_merge_fail_reset.py
```

All pass, run with the backend virtualenv and a temporary `HOME`.

## Rollback

Revert the merge commit. No data or schema change.

## Deviations

All take the choice that keeps the user's file; found by prototype (git 2.54.0).

- Refusal path set also holds what the merge writes (`git merge-tree
  --write-tree`, diffed against the base). With a rename on the base side,
  `<base>...<task>` names only the old path: a local deletion of the new one
  was restored, and an assume-unchanged edit lost.
- An assume-unchanged file that differs from the index is refused wherever it
  is, not only on touched paths: when a merge fails, git restores what it
  saved and resets such an edit. Unchanged flagged files still do not block.
- `git merge --commit` for a committed merge: with
  `branch.<name>.mergeoptions=--no-commit` the merge stayed uncommitted while
  `delete_after` removed the task branch.
- Manager addition: a refusal that names `.gitignore` says committing it is
  enough to continue. If both sides added lines at the same place, the next run
  reports an ordinary conflict.
- Manager addition: the smart path's no-conflict branch did report success
  without merging when evolution data existed for a changed file (reproduced
  with seeded baselines; no production caller of `capture_baselines` was found).
  The preview now says it wrote nothing (`preview_only`), so git merges.
- The CLI crashed (`TypeError`) printing the AI path's unresolved entries, which
  the new late refusal uses; `merge.py` now prints them itself. The same crash
  in the semantic-conflict branch is left: it merges nothing and is older.
- The staged-change check lists names instead of using `--quiet`; unstaging uses
  literal pathspecs.
- The smart path's no-conflict branch ran a refused merge a second time; it now
  stops after the first.
- Follow-up, not fixed: the AI path drops a rename made by the task and still
  reports success (reproduced; older than this change).
- Diff review: the artifact `.gitignore` block is appended as bytes, so CRLF
  stays CRLF; the commit helper compares with HEAD as checked out
  (`cat-file --filters`), so `core.autocrlf` checkouts still commit it, and it
  skips the commit on a mode or type change.
- Diff review: the AI path refuses a path under a non-directory, and reports a
  new file it could not copy as a conflict. A new file that is not text was
  dropped silently before and is now reported; copying its bytes is a follow-up.
- Follow-up, not fixed: the refusal check needs `git merge-tree --write-tree`
  (git 2.38 or later). On an older git it refuses every merge; document the
  minimum version or name it in the message.

## Evidence

Temporary repositories and HOME.

- `tests/test_cli_merge_keeps_changes.py` before the change: most cases failed,
  including every overlap, merge-in-progress, AI and parallel case.
- After the change: the new file and the plan's listed suites, plus the
  merge-driver, diff-flag and module-shadowing gates, pass.
- ruff format, the ruff and mypy ratchets: pass.
- Full `tests/` (6 workers): 8804 passed; the failures and errors (Docker, a
  stale local `mcp`, missing optional packages) are the same as on `origin/dev`.
  `test_kubejob_build_ownership.py` run alone (random ids under xdist): 44
  passed. `test_investigate_agent.py` does not import locally
  (`claude_agent_sdk`).
- Web-server tests matching merge, worktree, approve and resolve: the failures
  are the same as on `origin/dev`.
- Diff review done; its findings are under Review triage. The five tests for
  them: four failed before the fix (the `core.autocrlf` one guards it), all
  pass after, with the rest of the new file.

## Review triage

- codex r1: 5 findings
- codex r1 F1 [blocker] deletion check ran after checkout => fixed (check moved before checkout; confirmed in a temporary repository)
- codex r1 F2 [blocker] AI write follows symlinks => fixed (symlinked targets count as changed)
- codex r1 F3 [blocker] staging interpreted pathspecs => fixed (literal pathspecs)
- codex r1 F4 conflict names are on stdout => fixed (print both streams)
- codex r1 F5 snapshot missed `MERGE_HEAD` => fixed (added to snapshot)
- codex r2: 4 findings
- codex r2 F1 [blocker] a branch switch can absorb a staged edit => fixed (refuse staged changes before switching; confirmed in a temporary repository)
- codex r2 F2 [blocker] a late AI refusal leaves earlier writes => fixed (O2 now covers work present at the start; later edits are kept and reported)
- codex r2 F3 [blocker] status hides flagged files => fixed (refused up front; loss under plain merge confirmed in a temporary repository)
- codex r2 F4 hard-linked AI target => fixed (counts as changed)
- diff review F1 [blocker] CRLF `.gitignore` breaks parallel child merges => fixed
- diff review F2 new file under a file was silently missing => fixed (older than this change)
- diff review F3 `.gitignore` mode change committed with the block => fixed
- diff review F4 minimum git version (not reproduced) => follow-up
- second diff review F1 [blocker] a tracked name that is not UTF-8 makes the AI
  path refuse every target => fixed (`ls-files` output decoded with
  `surrogateescape`; its test failed before the fix)
- second diff review follow-ups, not changed: scope the `ls-files` in
  `_local_changes` to the path; copy binary files on the AI path
- third diff review F1 [blocker] an assume-unchanged name that is not UTF-8
  makes the plain path refuse => fixed (`_git_paths` decodes with
  `surrogateescape`; the refusal prints such a name with `?`)
- third diff review F2 the merge preview ran when nothing needed it => fixed
  (skipped when no file is deleted or flagged; with such files git 2.38 or
  newer is still needed)
- third diff review F3 the success helper ignored the index and `MERGE_HEAD`
  => fixed (asserts what is staged and whether a merge is pending)
