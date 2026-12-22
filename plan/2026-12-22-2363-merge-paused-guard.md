---
status: draft
issue: 2363
spec: spec/2026-12-22-2363-merge-paused-guard.md
tiers:
  1: "standard — new tests only; they fail until steps 2 and 3"
  2: "heavy — human-gate check on the merge write, with a race to re-check"
  3: "heavy — same gate on routes that commit to the project checkout"
reviewers:
  - codex  # plan review, before approval
  - codex  # diff review; use another provider if Codex implements
files:
  - intent/2026-12-22-2363-merge-paused-guard.md
  - spec/2026-12-22-2363-merge-paused-guard.md
  - plan/2026-12-22-2363-merge-paused-guard.md
  - apps/web-server/server/services/question_guards.py
  - apps/web-server/server/services/approval.py
  - apps/web-server/server/routes/worktree_merge.py
  - apps/web-server/tests/test_merge_paused_guard.py
dependencies: []
---

# Plan: a paused task is not merged (#2363)

## Decisions

- A paused task is one where `paused_reason(read_control(spec_dir))` is set
  (`needs_input`, `approval_rejected`, `plan_review`). The set is unchanged.
- Refusal is `HTTPException(409, "task is paused: <reason>")`, as create-pr.
- Guard the merge route and the three `resolve-*` routes: on entry, and again
  directly before each merge or commit that follows slow work.
- `resolve-conflicts` and `resolve-git-merge` only touch or commit a merge in
  the project checkout whose `MERGE_HEAD` is the requested task's branch head.
  A merge the request did not start is also refused when a branch with another
  name points at that commit: ownership cannot be told apart, so fail closed.
  `abort-merge` and a new `resolve-conflicts` recover. A request that starts
  its own merge is merging its own branch head, as the merge route would.
- After each AI await, before each `git add` that follows no await, and before
  each commit, those two routes require the task
  unpaused and `MERGE_HEAD` as it was when the request took the merge on.
- A late refusal leaves a merge in progress; no automatic abort (the merge in
  the checkout may no longer be this request's). `abort-merge` clears it.
- `apply-correction` is not changed: it merges nothing, already holds on
  `require_approval_clear` (`routes/execution.py`, `apply_task_correction`),
  is the awaited action for `approval_rejected` (#2178), and lifts no other
  pause.
- A refusal deletes no branch or worktree.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 paused merge is 409, nothing merged | entry tests, three reasons | pre-merge |
| O2 late pause is refused | late-pause tests, PR and local path | pre-merge |
| O3 resolve routes refuse and commit nothing | resolve-route tests | pre-merge |
| O4 unpaused merges, correction unchanged | unpaused tests and full web-server suite | pre-merge |

## Steps

Line numbers are from `dev` at `b05efd16`; locate by the quoted code.

1. New `apps/web-server/tests/test_merge_paused_guard.py` (see Tests). Follow
   `tests/test_pr_paused_guard.py` for the client and `write_control`; use a
   real temporary git repo where HEAD is asserted → verify: the pause tests
   fail on unchanged code, the unpaused ones pass.
   Deps: none
   Traps: the router sits behind `require_task_access`; override the dependency
   of each route under test, not only the first route. Fake values only.
   Skills: none
2. Merge route.
   - `services/question_guards.py`, after `paused_reason` (line 16): add
     `require_unpaused(spec_dir: Path) -> None`, raising the 409 above.
   - `routes/worktree_merge.py`, `merge_worktree`: call it right after
     `if not spec_dir.exists()` (line 1873), and on the line directly before
     `result = subprocess.run(merge_cmd, ...)` (line 1970).
   - `services/approval.py`, `merge_pull_request` (line 132): make
     `spec_dir: Path` required; after the `found is None` return, compute
     `body = trailer_block(spec_dir)` first, then call
     `require_unpaused(spec_dir)`, then the `MERGED`/`CLOSED` branches and
     `gh pr merge`. Update the docstring: it raises 409 for a paused task.
   → verify: the merge tests from step 1 pass.
   Deps: 1
   Traps: `@honest_status` and `@audit_task_route` let the exception through;
   do not add a catch. `merge_pull_request` runs in `asyncio.to_thread`; the
   exception propagates. Keep the `isort: split` in `approval.py`.
   Skills: none
3. Resolve routes in `routes/worktree_merge.py`.
   - Add two module helpers.
     `_rev(repo: Path, ref: str) -> str | None`:
     `git rev-parse -q --verify <ref>^{commit}` with `env=child_env()`, `None`
     when it does not resolve.
     `_require_unchanged(spec_dir: Path, repo: Path, merge_sha: str | None)`:
     `require_unpaused(spec_dir)`, then raise
     `HTTPException(409, "the merge in progress changed")` unless
     `_rev(repo, "MERGE_HEAD") == merge_sha`.
   - A third helper, `_task_merge_sha(repo: Path, task_ref: str | None, *,
     resume: bool) -> str | None`, project checkout only. `resume` is true when
     the merge was already there when the request arrived.
     - `merge_sha = _rev(repo, "MERGE_HEAD")`, the only read;
     - `None`: return `None`, or with `resume` raise
       `HTTPException(409, "the merge in progress changed")`;
     - `task_ref` is `None` or `_rev(repo, task_ref) != merge_sha`: raise
       `HTTPException(409, "another merge is in progress in the project checkout")`;
     - with `resume`, the commit must belong to this branch only. Run
       `git for-each-ref --points-at <merge_sha> --format=%(refname)
       refs/heads refs/remotes/origin` (`env=child_env()`), strip the
       `refs/heads/` or `refs/remotes/origin/` prefix, discard `HEAD`, and
       raise the same 409 unless the set of names equals
       `{task_ref.removeprefix("origin/")}` (a failed command gives an empty
       set, so it refuses);
     - return `merge_sha`. It is the baseline for every later check: never read
       `MERGE_HEAD` a second time to set it.
   - `resolve_worktree_conflicts`: `require_unpaused` after
     `if not spec_dir.exists()` (line 604). In the `if merge_head.exists():`
     branch (line 649) set
     `merge_sha = _task_merge_sha(project_path, work_ref, resume=True)`. In
     the `else` branch call `require_unpaused` directly before
     `merge_result = subprocess.run(` with `"merge", work_ref, "--no-commit"`
     (line 660), and set `merge_sha =
     _task_merge_sha(project_path, work_ref, resume=False)` right after that
     run, before the `returncode == 0` branch (`None` is allowed: already up
     to date). Call
     `_require_unchanged(spec_dir, project_path, merge_sha)`: directly before
     the commit run after a clean merge (line 675); right after
     `await conflict_service.resolve_conflict_markers(` (line 873), before the
     result is used; directly before the `git add` of a file without conflict
     markers (line 862); directly before the `"commit", "--no-edit"` run
     (line 795); and directly before the commit run under
     `# All conflicts resolved - commit the merge` (line 945).
   - `resolve_uncommitted_conflicts`: `require_unpaused` after the project
     loop's `Task ... not found` return (line 1036).
   - `resolve_git_merge_conflicts`: `require_unpaused` after its loop's
     `Task ... not found` return (line 1389). After `work_path` is chosen and
     before conflicted files are read, set `merge_sha`:
     - project checkout because `merge_head_main.exists()`: get `task_ref` from
       `resolve_work_ref` as `resolve_worktree_conflicts` does (second item of
       its result; `spec_id=task_id`, `worktree_path=worktree_path`, base from
       `git rev-parse --abbrev-ref HEAD`, `develop` on failure), then
       `merge_sha = _task_merge_sha(project_path, task_ref, resume=True)`;
     - project checkout with no merge (the marker scan): `merge_sha = None`;
     - task checkout: `merge_sha = _rev(work_path, "MERGE_HEAD")`, no
       ownership rule.
     Call `_require_unchanged(spec_dir, work_path, merge_sha)` right after
     `await conflict_service.resolve_conflict_markers(` (line 1525), directly
     before the `git add` of a file without conflict markers (line 1514), and
     directly before the commit run (line 1616, after the `git name-rev`
     lookup).
   - Add `except HTTPException: raise` above the `except Exception` of all four
     handlers that now contain a check: the two per-file loops (lines 917 and
     1573) and the two commit blocks (lines 964 and 1629).
   → verify: all tests from step 1 pass.
   Deps: 2
   Traps: without the `except HTTPException: raise`, the broad catch swallows
   the 409 and the route answers success. `abort-merge` and `discard` stay
   unguarded. `tests/test_resolve_conflicts_reads_the_commit.py` and
   `test_worktree_branch_as_truth.py` drive these routes on real git
   repositories; keep them passing without weakening them.
   Skills: none

## Post-merge

None. It ships with the next release; no migration or setting.

## Tests

`tests/test_merge_paused_guard.py`, each pause case for all three reasons:

- merge, paused on entry: 409 with the detail; `subprocess`,
  `resolve_task_branch_fetching` and `merge_pull_request` not called.
- merge, local path: the stubbed `merge_pull_request` writes the pause and
  returns `(False, "")`: 409, base HEAD unchanged, worktree still there,
  status not `done`.
- merge, PR path: the stubbed `approval._open_pr` writes the pause and returns
  `(7, "OPEN")`, and once `(7, "MERGED")`: 409, `run_gh_command` not called,
  status not `done`.
- merge, unpaused: the local merge lands and the task is `done`; the PR path
  calls `gh pr merge` once.
- each resolve route, paused on entry: 409, no git call.
- `resolve-conflicts`, a real repo, 409 with HEAD unchanged and `MERGE_HEAD`
  still there, for a pause written: after a clean `git merge --no-commit`;
  while an already-staged merge is being inspected; and by the fake conflict
  service during AI resolution.
- `resolve-git-merge`, the fake conflict service writes the pause: 409, HEAD
  unchanged, `MERGE_HEAD` still there.
- two tasks whose branches have different names at the same commit, task A
  paused with its merge in progress: both resolve routes for unpaused task B
  answer 409; HEAD and `MERGE_HEAD` unchanged.
- the merge replaced right after the ownership read by one whose unmerged
  file has no conflict markers left in the working copy, for both routes:
  409, and `git ls-files --stage` is as the swap left it (nothing staged).
- two tasks, task A paused with its merge in progress: `resolve-conflicts` and
  `resolve-git-merge` for unpaused task B answer 409; HEAD and `MERGE_HEAD`
  unchanged.
- the fake AI call replaces the merge (abort, then another branch that
  conflicts on the same path), and separately only aborts it: 409, HEAD, the
  file's bytes and `git ls-files --stage` are as they were when the fake call
  returned.
- the merge is swapped for task A's right after the ownership read of task B's
  request (wrap `_rev` to swap on its first `MERGE_HEAD` read), for both
  routes: 409; HEAD, file bytes and `git ls-files --stage` stay as the swap
  left them.
- `resolve-git-merge` in a task checkout that is its own clone with a conflicted
  merge: unpaused it commits there; a pause written by the fake AI call gives
  409 and no commit.

Commands, from the repo root with a temporary `HOME`, using the backend venv as
CI does (`ci.yml`), `authlib<1.10`, at most 6 pytest workers:

```
GRAPHITI_ENABLED=false APP_DISABLE_AUTH=true apps/backend/.venv/bin/pytest \
  apps/web-server/tests/test_merge_paused_guard.py -q -o asyncio_mode=auto
GRAPHITI_ENABLED=false APP_DISABLE_AUTH=true apps/backend/.venv/bin/pytest \
  apps/web-server/tests -q -o asyncio_mode=auto
apps/backend/.venv/bin/pytest tests/test_merge_driver_pins.py \
  tests/audit/test_task_action_audit.py tests/test_mcp_stdio_task_access.py -q
pre-commit run --files <changed files>
```

Expected: all pass. Also run `scripts/cq_ratchet.py` as `cq-ratchet.yml` does.

## Rollback

Revert the squash commit. No data, schema or setting changes.

## Deviations

None yet.

## Evidence

None yet.

## Review triage

- codex r1: 3 findings
- codex r1 F1 [blocker] resolve routes commit any merge in progress, so another task's request could commit a paused task's merge => fixed (ownership check, step 3)
- codex r1 F2 [blocker] the two early commits and the commit after the name lookup lacked a check => fixed (step 3, check directly before every commit)
- codex r1 F3 [blocker] the automatic abort could destroy a merge this request did not start => fixed (abort removed, step 3)
- codex r2: 3 findings
- codex r2 F1 [blocker] a merge replaced during the AI call could be overwritten and staged before the check => fixed (check after each await, step 3)
- codex r2 F2 [blocker] a merge that disappears during the AI call passed the check => fixed (MERGE_HEAD must be unchanged, step 3)
- codex r2 F3 [blocker] the commit in the task checkout had no defined late check => fixed (same unchanged and pause check there, step 3)
- codex r3: 1 finding
- codex r3 F1 [blocker] the baseline merge was read a second time after the ownership check => fixed (single read, step 3; reviewed in r4)
- codex r4: 2 findings
- codex r4 F1 [blocker] two task branches at the same commit made the ownership check pass for the wrong task => fixed (resume refuses when another branch name points at the commit, step 3)
- codex r4 F2 the `git add` of a marker-free file ran with no check since the ownership read => fixed (check before both calls, step 3)
