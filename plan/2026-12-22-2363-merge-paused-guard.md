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
- Guard the merge route and the three `resolve-*` routes, on entry and again
  before a write that follows slow work.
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
3. Resolve routes in `routes/worktree_merge.py`, all using `require_unpaused`.
   - `resolve_worktree_conflicts`: after `if not spec_dir.exists()` (line 604);
     again directly before `merge_result = subprocess.run(` with
     `"merge", work_ref, "--no-commit"` (line 660), and set
     `started_merge = True` there (`False` before the `if merge_head.exists()`);
     again directly before the `try:` under
     `# All conflicts resolved - commit the merge` (line 942). That last one:
     catch `HTTPException`, run `git <pins> merge --abort` in `project_path`
     with `env=child_env()` only when `started_merge`, log a warning if the
     abort fails, and re-raise.
   - `resolve_uncommitted_conflicts`: after the project loop's
     `Task ... not found` return (line 1036).
   - `resolve_git_merge_conflicts`: after its loop's `Task ... not found`
     return (line 1389), and directly before the `try:` under
     `# All conflicts resolved successfully` (line 1595). No abort.
   → verify: all tests from step 1 pass.
   Deps: 2
   Traps: never put a check inside the two commit `try:` blocks; their
   `except Exception` swallows the 409 and `resolve-git-merge` would then
   answer success. The commits at lines 675 and 795 have no `await` since the
   previous check; leave them. `abort-merge` and `discard` stay unguarded.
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
- `resolve-conflicts`, a real conflict, the fake conflict service writes the
  pause: 409, HEAD unchanged, no `MERGE_HEAD`. With a merge already in
  progress on entry: 409 at commit, `MERGE_HEAD` still there.
- `resolve-git-merge`, same fake service: 409, HEAD unchanged, `MERGE_HEAD`
  still there.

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

None yet.
