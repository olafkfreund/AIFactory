---
status: approved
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
  - apps/web-server/tests/test_resolve_conflicts_reads_the_commit.py
dependencies: []
---

# Plan: a paused task is not merged (#2363)

## Decisions

- A paused task is one where `paused_reason(read_control(spec_dir))` is set
  (`needs_input`, `approval_rejected`, `plan_review`). The set is unchanged.
- `require_unpaused` also refuses with 409 (`the task control file cannot be
  read`) when `task_control.json` exists but does not parse to an object
  (manager decision after the third diff review): `read_control` would fall
  back to the legacy plan and lift the pause. `read_control` is shared and not
  changed; its other users are #2376.
- Refusal is `HTTPException(409, "task is paused: <reason>")`, as create-pr.
- Guard the merge route, `resolve-conflicts` and `resolve-uncommitted`: on
  entry, and again before each write to the checkout that follows slow work.
- `resolve-conflicts` only writes to, or commits, a merge it started itself. A
  merge already in the project checkout on arrival is refused with 409:
  nothing there says which task began it, and branch names can move, so it is
  not inferred (fail closed; `abort-merge` and a new call recover, nothing is
  deleted). The portal calls this route only when its preview reports no merge
  in progress (`useTaskDetail.ts`, `unifiedMerge`).
- The route marks its own merge: it passes `git merge -m` a message holding a
  fresh random token, which git keeps in `MERGE_MSG` until that merge is
  committed or aborted. No other merge can carry it. `MERGE_MSG` and
  `MERGE_HEAD` are found with `git rev-parse --git-path` (a project checkout
  may be a linked worktree, where `.git` is a file).
- After each AI await, before each `git add` that follows no await, and before
  each commit, the task must be unpaused and `MERGE_MSG` must still hold the
  token. A `git merge` that leaves no such merge (already up to date) commits
  nothing: today it would commit whatever else is staged.
- A late refusal leaves a merge in progress; no automatic abort (the merge in
  the checkout may no longer be this request's). `abort-merge` clears it.
- `resolve-uncommitted` takes its project from the qualified task id, so the
  pause check reads the requested task's control file, not that of the first
  project with the same spec id.
- `resolve-git-merge` is not changed. It refuses every HTTP request today: the
  access check requires `project_id:spec_id` and the handler's id barrier
  rejects the colon. So it cannot merge a paused task, and making it parse the
  id would switch on a commit path, which is not this task. A test pins the
  refusal, and a follow-up carries the checks it needs when it is fixed.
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
| O3 resolve routes refuse and commit nothing | resolve-route tests, and the pinned refusal of resolve-git-merge | pre-merge |
| O4 unpaused merges, correction unchanged | unpaused tests and full web-server suite | pre-merge |

## Steps

Line numbers are from `dev` at `b05efd16`; locate by the quoted code.

1. New `apps/web-server/tests/test_merge_paused_guard.py` (see Tests). Follow
   `tests/test_pr_paused_guard.py` for the client and `write_control`; use a
   real temporary git repo where HEAD is asserted → verify: on unchanged code
   the pause, merge-already-in-progress, duplicate-spec-id, nothing-to-merge
   and linked-worktree tests fail; the plain unpaused merges and the pinned
   `resolve-git-merge` refusal pass.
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
   - Add three module helpers.
     - `_git_path(repo: Path, name: str) -> Path`: `repo` joined with the
       output of `git rev-parse --git-path <name>` (`cwd=repo`,
       `env=child_env()`, `check=True`).
     - `_is_own_merge(repo: Path, token: str) -> bool`:
       `_git_path(repo, "MERGE_MSG")` is a file and its text
       (`errors="replace"`) contains `token`.
     - `_require_own_merge(spec_dir: Path, repo: Path, token: str)`:
       `require_unpaused(spec_dir)`, then raise
       `HTTPException(409, "the merge in progress changed")` unless
       `_is_own_merge(repo, token)`.
   - `resolve_worktree_conflicts`: `require_unpaused` after
     `if not spec_dir.exists()` (line 604). Replace the resume branch
     `if merge_head.exists():` (line 649, today it only logs) with
     `if _git_path(project_path, "MERGE_HEAD").exists():` raising
     `HTTPException(409, "a merge is already in progress in the project
     checkout; abort it first")`, dedent the `else` body, and delete the now
     unused `merge_head` (line 641). Call `require_unpaused` directly before
     `merge_result = subprocess.run(` with `"merge", work_ref, "--no-commit"`
     (line 660); before it set `token = uuid.uuid4().hex` and add
     `"-m", f"Merge {worktree_branch} into current branch [resolve {token}]"`
     to that argv. Directly after that run, before the `returncode == 0`
     branch: when `not _is_own_merge(project_path, token)` there is no merge to
     finish, so return at once, committing nothing: `success: True` with the
     message `Already up to date` when `returncode == 0`, else
     `success: False` with the existing merge-failed error shape. Call
     `_require_own_merge(spec_dir, project_path, token)`: directly before the
     commit run after a clean merge (line 675); directly before the
     `"commit", "--no-edit"` run (line 795); directly before the `git add` of a
     file without conflict markers (line 862); right after
     `await conflict_service.resolve_conflict_markers(` (line 873), before the
     result is used; and directly before the commit run under
     `# All conflicts resolved - commit the merge` (line 945).
   - Add `except HTTPException: raise` above the `except Exception` of the
     per-file loop (line 917) and of the last commit block (line 964).
   - `resolve_uncommitted_conflicts`: where it splits the id (line 998), keep
     the project part (`None` for a bare id). When it is set, search only that
     project: the entry under that key, or the list item with that `id`; none
     found falls through to the existing `Task ... not found`. A bare id (only
     direct calls; the access check refuses it over HTTP) searches as today.
     Keep the `safe_spec_component` barrier directly after the split. Call
     `require_unpaused` after the loop's `Task ... not found` return
     (line 1036).
   → verify: all tests from step 1 pass.
   Deps: 2
   Traps: without the `except HTTPException: raise`, the broad catch swallows
   the 409 and the route answers success. `abort-merge`, `discard` and
   `resolve-git-merge` stay as they are.
   `test_a_failing_commit_is_not_reported_as_success` relies on committing
   staged work with no merge: give its task branch one real commit in the
   test's `_stage` worktree for that test, made before the failing signing
   program is configured, and drop its staged `new.txt` so the project index
   is clean when the merge starts; the refused commit is then the merge
   commit. Keep its assertions. `test_worktree_branch_as_truth.py` and
   `test_spec_id_path_traversal.py` also cover this module; keep them passing
   without weakening them.
   Skills: none

## Post-merge

1. It ships with the next release; no migration or setting.
2. File a follow-up issue: `abort-merge` and the merge preview read
   `.git/MERGE_HEAD` literally, so they miss a merge where the project checkout
   is a linked worktree (`git merge --abort` there recovers).
3. File a follow-up issue: `resolve-git-merge` rejects every qualified task
   id; the change that fixes it must add the project selection, pause and merge
   own-merge rule of `resolve-conflicts`.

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
- `resolve-conflicts` and `resolve-uncommitted`, paused on entry: 409, no git
  call.
- `resolve-uncommitted`, two projects with the same spec id, the paused one
  listed second and named in the request: 409; neither checkout changes.
  Unpaused, the second project is the one acted on.
- `resolve-conflicts`, a merge already in progress (another paused task's, and
  the task's own leftover): 409; HEAD, `MERGE_HEAD` and `git ls-files --stage`
  unchanged; after `abort-merge` the same unpaused request merges. This rule
  reads no branch name, so it also covers branches that share a commit or have
  moved since.
- `resolve-conflicts`, a pause written as `merge_driver_pins` returns: 409
  with the detail and no `git merge` ran.
- `resolve-conflicts`, a real repo, 409 with HEAD unchanged and `MERGE_HEAD`
  still there. Each case reaches a different guard: a pause written after a
  clean `git merge --no-commit`; by the fake conflict service during AI
  resolution; after the last successful `git add` (the guard before the final
  commit); and, with the two file-listing calls stubbed to find nothing, during
  that listing (the guard before the `--no-edit` commit). Every late-pause
  and replaced-merge case asserts the exact 409 `detail` (the pause reason,
  or `the merge in progress changed`) and, by recording the `subprocess.run`
  calls, that no `git commit` ran: git itself refuses to commit unmerged
  files, so an unchanged HEAD alone does not prove the guard.
- the fake AI call replaces the merge (abort, then another branch that
  conflicts on the same path; and again the same commit merged anew), and
  separately only aborts it: 409, HEAD, the file's bytes and
  `git ls-files --stage` are as they were when the fake call returned.
- `resolve-conflicts` with a task branch that has nothing to merge and an
  unrelated staged file: success, HEAD and the staged entry unchanged.
- the registered project checkout itself a linked worktree: a leftover merge
  is 409, after `git merge --abort` the request merges, and a merge replaced
  by the fake AI call is 409.
- the merge replaced during the file listing, by one whose unmerged file has no
  conflict markers left (the `git add` guard): 409, HEAD unchanged and
  `git ls-files --stage` as the swap left it.
- `resolve-git-merge`, a qualified id with the task paused and a merge in
  progress: `success` false with `Invalid task ID format`, HEAD and
  `MERGE_HEAD` unchanged. This passes today; its comment says a change to the
  parsing must bring the pause and merge tests with it.
- a `task_control.json` that is truncated, not an object or not UTF-8: `merge`
  and both resolve routes answer 409 and no `subprocess` call runs.
- `resolve-uncommitted`, a pause written while the first `git stash push` fails:
  409, no second stash, the local change stays in the checkout.
- `resolve-conflicts`, the task ref removed before it is resolved to a commit:
  the structured `Git merge failed` answer, not an unhandled error; checkout
  unchanged.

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

- Step 3, `resolve-uncommitted`: besides the entry check, the pause is checked
  again before the stash and after each AI call, and a refusal after the stash
  keeps it (the 409 says so). The spec held the entry check enough because the
  route commits nothing, but it writes the merged files and then drops the
  stash. Reason: the Decisions line on checks after slow work, and the safest
  option (diff review F1). The check also runs when the AI call raises, so a
  pause set during a failing call keeps the stash too (PR review F1).
- Step 3: when `git merge` returns 0 and leaves no merge of ours, `Already up
  to date` is answered only if the task commit is contained in HEAD, else 409
  `the merge in progress changed` (diff review F2).
- Step 3: ownership is checked again directly before the `git add` of an
  AI-resolved file, and `MERGE_MSG` is read once (diff review F3, F4). It is
  also checked directly before that file is written (PR review F2). A short
  window remains between any check and the write that follows it.
- Second diff review: `/merge` checks the pause again before it removes the
  generated marker files, and `resolve-uncommitted` checks it again directly
  before the stash is dropped (one handler now covers every refusal after the
  stash). The merged files stay written in that case and the stash is kept.
- Second diff review: `resolve-conflicts` resolves the task ref to one commit
  id and uses it for both `git merge` and the containment check, so conflict
  markers are labelled with the id, not the branch name.
- Tests: the test repositories set `rerere.enabled=false`, because a
  developer's own git settings otherwise resolve the conflicts.
- Fourth diff review: `require_unpaused` reads an existing control file once and
  decides from that record, and `resolve-uncommitted` drops the stash only after
  a completed run, so any error keeps it (before, only a 409 did). Reason: lose
  no data. The success path, including #2374, is unchanged.
- Fifth diff review: `require_unpaused` also refuses a `task_control.json` that
  is a dangling link, or nested too deeply to parse. Reason: fail closed.

## Evidence

Line numbers in Steps matched `dev` at implementation time; `origin/dev` was
merged at `f04f2c7a`, and again at `11fa0d26` for the PR review fixes.

- 1: 51bcd3b0
- 1 red: `pytest apps/web-server/tests/test_merge_paused_guard.py` on unchanged
  code → 49 failed, 5 passed (the two unpaused merges and the pinned
  `resolve-git-merge` refusal)
- 2: 51bcd3b0
- 2 red: same command → every merge pause test failed
- 3: 51bcd3b0, 72859efa
- 3 red: same command → every resolve-route pause, replaced-merge,
  merge-in-progress, duplicate-id and nothing-to-merge test failed; the five
  tests added for the diff review failed before 72859efa
- PR review red: `pytest apps/web-server/tests/test_merge_paused_guard.py` at
  `11fa0d26` with the new tests → 4 failed, 59 passed; green after the fixes.
  Removing the check before `git add` fails the `before_add` case
- `origin/dev` merged again at `b43bba3c` (docs only) before the second
  review fixes; ruff and mypy ratchets → 0 regressed
- Second diff review red: the same command with the new tests, before the
  fixes → 7 failed, 63 passed; green after them
- After the second fixes: `pytest apps/web-server/tests -q -o
  asyncio_mode=auto -n 6` → 2031 passed, 1 failed
  (`test_project_onboarding_workflow`, which fails the same way on a clean
  `origin/dev` checkout at `b43bba3c`); the three root test files → 69 passed
- Third diff review red: the guard tests with the two source files as before
  the fixes → 13 failed, 70 passed; the two touched test files → 85 passed
  after them
- Fourth diff review red: the two new tests with the two source files as before
  the fixes → 2 failed; after them `test_merge_paused_guard.py`,
  `test_question_guards.py` and `test_resolve_conflicts_reads_the_commit.py` →
  131 passed
- After the fourth fixes (`origin/dev` at `b720d732` merged): all of
  `apps/web-server/tests` in 6 pytest processes → 2069 passed; the three root
  test files → 69 passed; ruff, format and both `cq_ratchet.py` ratchets → no
  regression
- Fifth diff review red: the new test with the source file as before the fixes
  → 2 failed; after them all of `apps/web-server/tests` in 6 pytest processes →
  2071 passed, and the three root test files → 69 passed (`origin/dev` at
  `b720d732`, already merged)
- O1: `apps/web-server/tests/test_merge_paused_guard.py`
- O2: `apps/web-server/tests/test_merge_paused_guard.py`
- O3: `apps/web-server/tests/test_merge_paused_guard.py`
- O4: `pytest apps/web-server/tests -q -o asyncio_mode=auto` → 2025 passed
- Root tests: `pytest tests/test_merge_driver_pins.py
  tests/audit/test_task_action_audit.py tests/test_mcp_stdio_task_access.py -q`
  → 69 passed
- Gates: `pre-commit`, `ruff format --check`, `cq_ratchet.py` (ruff and mypy)
  → pass, no regression
- Guards: each pause and ownership check of 51bcd3b0 was removed in turn, and
  at least one test failed each time
- Post-merge follow-ups filed: #2372 (linked worktree), #2373
  (`resolve-git-merge`). Also filed #2374: `resolve-uncommitted` drops local
  changes it did not rewrite (present before this change, not fixed here)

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
- codex r5: 3 findings
- codex r5 F1 [blocker] resolve-uncommitted could check the control file of another project with the same spec id => fixed (project taken from the qualified id, step 3)
- codex r5 F2 [blocker] the planned guard on resolve-git-merge is unreachable, its id barrier rejects every qualified id => fixed (route left as it is and its refusal pinned by a test; follow-up in Post-merge)
- codex r5 F3 [blocker] a merge replaced during the AI call by one at the same commit passed the check => fixed (sole-branch rule on every check, step 3)
- codex r6: 2 findings
- codex r6 F1 [blocker] ownership inferred from current branch names could name the wrong task once a branch moved => fixed (no resume and no inference; only a merge the request started, step 3)
- codex r6 F2 step 1 expected the duplicate-spec-id test to pass on unchanged code => fixed (step 1)
- codex r7: 4 findings
- codex r7 F1 [blocker] a merge replaced between `git merge` returning and the first stamp would be taken as the request's own => fixed (token in `MERGE_MSG`, step 3, from r8)
- codex r7 F2 [blocker] `.git/MERGE_HEAD` is not the path in a linked-worktree checkout => fixed (`git rev-parse --git-path`, step 3; abort-merge and preview in Post-merge)
- codex r7 F3 [blocker] an already-up-to-date merge went on to commit unrelated staged work => fixed (returns without committing, step 3)
- codex r7 F4 [blocker] `run_gh_command` may mint a token over HTTP after the pause check => rejected: the `gh pr view` lookup just before goes through the same token cache, so a mint needs the token to cross its 60 s refresh floor between the two calls (`services/github_app.py`, `_READ_TTL`); inside the accepted window
- codex r8: 4 findings
- codex r8 F1 [blocker] a later merge of the same commit could repeat the inode and mtime stamp => fixed (stamp replaced by a random token in `MERGE_MSG`, step 3; `git merge -m` text confirmed kept through conflict and `git add`, removed by abort, with git 2.54.0)
- codex r8 F2 [blocker] no late-pause test reached the two final commit guards on their own => fixed (Tests)
- codex r8 F3 the marker-free replacement test swapped too early => fixed (Tests)
- codex r8 F4 step 1 expected the nothing-to-merge test to pass on unchanged code => fixed (step 1)
- codex r9: 2 findings
- codex r9 F1 [blocker] the `--no-edit` late-pause test would pass with its guard removed, since git refuses to commit unmerged files => fixed (assert the exact detail and that no commit ran, Tests)
- codex r9 F2 the failing-commit fixture change was not explicit => fixed (step 3)
- codex r10: 1 finding
- codex r10 F1 no test reached the pause check directly before `git merge` => fixed (Tests)
- codex r11: 4 findings
- codex r11 F1 [blocker] a pause set during the AI call let resolve-uncommitted write and drop the stash => fixed (72859efa)
- codex r11 F2 a clean merge aborted by someone else was reported as already up to date => fixed (72859efa)
- codex r11 F3 no ownership check between writing an AI result and staging it => fixed (72859efa)
- codex r11 F4 MERGE_MSG removed between the two reads raised instead of refusing => fixed (72859efa)
- PR review (Codex, on c5d4a7ca): 2 findings
- PR review F1 [material] a pause set during an AI call that then raised let resolve-uncommitted drop the stash => fixed (check on the exceptional exit too; test added)
- PR review F2 the AI result was written before the ownership check => fixed (check directly before the write; the test now asserts the file bytes, and a second case keeps the check before `git add` covered)
- Second diff review: 3 findings
- Second review F1 `/merge` removed marker files after a pause set during the branch lookup => fixed (check before the removal; test added)
- Second review F2 a pause set after the last AI call still let resolve-uncommitted drop the stash => fixed (check before the drop; test added)
- Second review F3 containment was checked against the ref name, not the merged commit => fixed (one commit id for both; test added)
- Third diff review (Codex, on 3c98a0eb): 3 findings
- Third review F1 a task ref removed before it was resolved raised an unhandled error => fixed (structured failure; test added)
- Third review F2 the fallback stash ran without a pause check => fixed (check before the retry; test added)
- Third review F3 a damaged control file let the guard pass => fixed in `require_unpaused` (test added); other users of the reader: #2376
- Fourth diff review (Codex, on 62d3a659): 2 findings
- Fourth review F1 the control file was read twice, and a second read that failed lifted the pause => fixed (one read; test added)
- Fourth review F2 an error other than the 409 still dropped the stash (present before this change) => fixed (drop only after a completed run; test added)
- Fifth diff review (Codex, on 2a10ad1b): 3 findings
- Fifth review F1 a dangling control-file link was read as no control file => fixed (refused; test added)
- Fifth review F2 a too deeply nested control file raised past the guard => fixed (refused; test added)
- Fifth review F3 `resolve-uncommitted` drops the stash when a file failed (present before this change) => not fixed here: #2374
