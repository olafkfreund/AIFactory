---
status: approved
issue: 2381
spec: spec/2026-12-23-2381-keep-local-work.md
tiers:
  1: "heavy — data loss in the project checkout"
  2: "heavy — data loss, two merge routes"
  3: "heavy — data loss, writes files directly"
  4: "standard — messages and one early return, with tests"
  5: "heavy — removes a reset that runs from a poll"
  6: "heavy — data loss in a direct build"
  7: "light — a test that pins today's behaviour"
reviewers:
  - codex  # plan review: second provider on a data-loss design
  - codex  # diff review: a provider that did not implement it
files:
  - intent/2026-12-23-2381-keep-local-work.md
  - spec/2026-12-23-2381-keep-local-work.md
  - plan/2026-12-23-2381-keep-local-work.md
  - apps/backend/core/worktree.py
  - apps/backend/core/merge_refusal.py
  - apps/backend/agents/self_heal_integration.py
  - apps/backend/agents/coder.py
  - apps/web-server/server/routes/worktree_merge.py
  - apps/web-server/server/services/project_workspace_service.py
  - apps/web-server/openapi.yaml  # only if a docstring changes
  - apps/frontend-web/src/components/task-detail/hooks/**
  - tests/test_cli_merge_keeps_changes.py
  - tests/test_worktree_merge_dirty.py
  - tests/test_self_heal*.py
  - tests/test_project_workspace_cloning.py
  - apps/web-server/tests/test_keep_local_work.py
  - apps/web-server/tests/test_workspace_dirty_resync.py
  - apps/web-server/tests/test_merge_paused_guard.py
  - apps/web-server/tests/test_resolve_uncommitted_keeps_changes.py
dependencies: []
---

# Plan: no other path discards local work (#2381)

## Decisions

Base `dev`. No stash, no backup, no new setting.

- The merge part of `WorktreeManager._merge_refusal` moves to
  `merge_refusal(project_dir, base, branch, pins)` in the new
  `core/merge_refusal.py` (building a manager can rewrite `core.bare` and
  replaces the base); the staged/branch-switch check stays in the manager. It
  also refuses when a path the merge adds (tree from `git merge-tree` against
  `HEAD`, `--diff-filter=A --no-renames`) is blocked by something untracked:
  at the path itself, inside a directory at that path, or at a parent that is
  not a directory. "Untracked" is `git --literal-pathspecs ls-files --others`
  without exclude rules, so ignored files count. The early return for a
  checkout without deleted or flagged files goes.
- `git merge --no-overwrite-ignore` is not used for real merges: git 2.54
  ignores it there. It works for `checkout` and `merge --ff-only`.
- Both web routes that run `git merge` call it with base `HEAD`, then do the
  last pause check, then merge. The resolve route passes its pinned commit.
- `merge_worktree` no longer deletes `.aifactory-security.json` and
  `.aifactory-status`.
- A merge git refuses returns git's text, which names the files, and the web
  page shows that text.
- `resolve-uncommitted` says which files are merged and not committed; the web
  page's combined merge stops there when files were merged.
- `clone_or_update`: `merge --ff-only --no-autostash --no-overwrite-ignore
  @{upstream}` instead of `pull --ff-only`; on failure warn and return the
  clone unchanged. A clone with changes to tracked files is not updated; if it
  is also on another branch than asked, the call fails. Switch only when the
  branch differs, with `--no-overwrite-ignore`. No `reset --hard`, no `clean`. Registration of a dirty
  clone still succeeds (#738).
- `self_heal_subtask(isolated=False)`: rollback only when true; `coder.py`
  passes `source_spec_dir is not None`.
- Both conflict loops check just before writing that the path is still a
  regular file with the bytes the AI was given; a changed file is reported as failed, not written, not staged.
- Squash: no code change.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A local merge that would replace an ignored or untracked local file is refused, names the file, and changes nothing. | tests/test_cli_merge_keeps_changes.py, test_keep_local_work.py | pre-merge |
| O2 After uncommitted changes are merged with the task's, the user is told which files to commit before merging again. | test_keep_local_work.py, frontend hook test | pre-merge |
| O3 Updating a project cloned from a URL never removes local commits, uncommitted changes, untracked files or ignored files. | test_workspace_dirty_resync.py on real repositories | pre-merge |
| O4 A self-heal rollback never touches a checkout that is not the build's own worktree. | tests/test_self_heal_integration.py | pre-merge |
| O5 A failed squash leaves commits, index and files as they were. | test_keep_local_work.py | pre-merge |
| O6 A conflicted file edited while the AI resolves it keeps that edit, and is reported as not resolved. | test_keep_local_work.py | pre-merge |

## Steps

1. `apps/backend/core/worktree.py:751-855,1410,1432` and the new
   `core/merge_refusal.py`: move and extend the refusal; `--no-overwrite-ignore` on the branch switch → verify by
   `pytest tests/test_cli_merge_keeps_changes.py tests/test_worktree_merge_dirty.py`
   Deps: none
   Traps: names may not be UTF-8 (`_git_paths`); a directory at the path that
   holds only tracked files is not a blocker; list only the paths concerned,
   never the whole ignored set (`node_modules`).
   Skills: none
2. `apps/web-server/server/routes/worktree_merge.py:728,2187-2204,2247`: call
   the check in both merge routes; drop the unlink of the two files; return git's text on a refusal (`:2306`) → verify by
   `pytest apps/web-server/tests/test_keep_local_work.py apps/web-server/tests/test_merge_paused_guard.py`
   Deps: 1
   Traps: keep every `require_unpaused` call; the last one stays directly
   before the merge, after the check; run the check in a worker thread; a check
   that raises refuses; test a detached `HEAD`.
   Skills: none
3. `worktree_merge.py:991` and the write in `resolve_git_merge_conflicts`:
   compare before writing → verify by `pytest apps/web-server/tests/test_keep_local_work.py`
   Deps: none
   Traps: keep `_require_own_merge` right before the write.
   Skills: none
4. `worktree_merge.py:1579-1597` message; `useTaskDetail.ts:473-483` early stop
   → verify by the route test and the frontend hook test
   Deps: none
   Traps: a resolve that merged nothing must still continue to the merge;
   `:516-524` replaces git's text; the modal closes on `success` with `data`,
   so the early stop returns `success: false`.
   Skills: none
5. `apps/web-server/server/services/project_workspace_service.py:321-357,431`:
   fast-forward or leave alone → verify by
   `pytest apps/web-server/tests/test_workspace_dirty_resync.py tests/test_project_workspace_cloning.py`
   Deps: none
   Traps: `_run_git` allows https/ssh/git only, so the tests need a real
   repository with the transport check stubbed; credential restore paths stay;
   `_GIT_SUBCOMMANDS` lists every subcommand used.
   Skills: none
6. `apps/backend/agents/self_heal_integration.py:50-84`,
   `apps/backend/agents/coder.py:1317`: `isolated` → verify by
   `pytest tests/test_self_heal_integration.py tests/test_self_heal.py`
   Deps: none
   Traps: the outcome must still say escalated.
   Skills: none
7. `test_keep_local_work.py`: squash with a failing commit hook → verify by the
   same file
   Deps: none
   Traps: none
   Skills: none

## Tests

`GRAPHITI_ENABLED=false APP_DISABLE_AUTH=true <venv>/bin/pytest` on the files
above, then the backend and web-server suites; the frontend's unit tests and
type check. AIFactory's pre-commit needs ruff 0.14.10 first on `PATH`.
`test_kubejob_build_ownership.py` fails under xdist; run it alone.

## Rollback

Revert the squash commit. No data or format changes.

## Deviations

None yet.

## Evidence

None yet.

## Review triage

- codex r1: 6 findings
- codex r1 F1 [blocker] merge route deletes two local files before any check => fixed (spec/2026-12-23-2381-keep-local-work.md)
- codex r1 F2 [blocker] clone update can switch branches and restore deleted files => fixed (spec/2026-12-23-2381-keep-local-work.md)
- codex r1 F3 WorktreeManager is the wrong way to share the check => fixed (spec/2026-12-23-2381-keep-local-work.md)
- codex r1 F4 the check would run after the last pause check => fixed (plan/2026-12-23-2381-keep-local-work.md)
- codex r1 F5 text comparison misses line endings and links => fixed (spec/2026-12-23-2381-keep-local-work.md)
- codex r1 F6 the web page hides the file names => fixed (plan/2026-12-23-2381-keep-local-work.md)
