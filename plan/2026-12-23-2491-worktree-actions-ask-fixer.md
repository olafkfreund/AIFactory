---
status: approved
issue: 2491
spec: spec/2026-12-23-2491-worktree-actions-ask-fixer.md
tiers:
  1: "heavy — concurrency: claim around merge, discard, delete, resolve and spec creation"
  2: "heavy — concurrency: asks on archive, abort-merge and the two hand-overs, with regression tests"
  3: "heavy — concurrency: cancel a hung watcher fixer and its CLI before the claim ends"
  4: "light — changelog, guide and regenerated autonomy matrix"
reviewers:
  - agy (plan)   # heavy concurrency change
  - agy (diff)   # a provider other than the implementer
files:
  - intent/2026-12-23-2491-worktree-actions-ask-fixer.md
  - spec/2026-12-23-2491-worktree-actions-ask-fixer.md
  - plan/2026-12-23-2491-worktree-actions-ask-fixer.md
  - apps/web-server/server/routes/task_service.py
  - apps/web-server/server/routes/worktree_merge.py
  - apps/web-server/server/routes/tasks.py
  - apps/web-server/server/routes/projects.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/services/completion_orchestration.py
  - apps/backend/providers/antigravity.py
  - apps/backend/providers/antigravity_agentic.py
  - apps/backend/core/proc_tree.py
  - apps/backend/tools/executor.py
  - apps/backend/providers/codex.py
  - apps/backend/providers/codex_agentic.py
  - apps/backend/providers/copilot_agentic.py
  - apps/backend/providers/opencode_agentic.py
  - tests/test_worktree_actions_ask_fixer.py
  - tests/test_build_backend_503.py
  - tests/audit/test_task_action_audit.py
  - apps/web-server/tests/test_keep_local_work.py
  - apps/web-server/tests/test_merge_paused_guard.py
  - apps/web-server/tests/test_questions_api.py
  - apps/web-server/tests/test_task_status_writer.py
  - guides/pr-endgame.md
  - CHANGELOG.md
  - docs/docs/compliance/autonomy-matrix.md
  - docs/static/compliance/autonomy-matrix.json
dependencies: []
---

# Plan: actions on a task's worktree ask whether an agent works in it (#2491)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Decisions

- Reuse #2489's claim. New helpers in `routes/task_service.py`:
  `hold_worktree(task_id, agent_service=None, *, late=False)` (context manager;
  409 "A build or a fixer is working on this task; nothing was changed. Try
  again after it ends.", `late` drops "nothing was changed") and
  `holds_worktree` (decorator, first parameter `task_id`).
- Claim (also refuses a queued or running build): merge, discard, delete, the
  three resolve routes, Start's spec creation.
- Ask only: archive, abort-merge, handoff-tfactory, dispatch-to-copilot.
- Merge claims after `keeps_queued_place`; delete after its dequeue and running
  check; dispatch asks before `keeps_queued_place`.
- Watcher fixer: `asyncio.wait_for(_run_fixer_bg(spec), MAX_FIXER_SECONDS)`
  inside its thread; no new setting. The claim is released after the thread
  returns, as now.
- No route docstring or OpenAPI change.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 claimed actions refused beside a build or fixer, claim held while they run | tests/test_worktree_actions_ask_fixer.py, tests/test_build_backend_503.py | pre-merge |
| O2 ask-only actions refused beside a fixer | tests/test_worktree_actions_ask_fixer.py | pre-merge |
| O3 hung watcher fixer cancelled, then released | test_a_hung_watcher_fixer_is_cancelled, test_a_cancelled_cli_session_kills_its_subprocess, test_a_stopped_bash_tool_writes_nothing_afterwards | pre-merge |
| O4 queued delete, watcher merge and stop unchanged | tests/test_status_edit_queued.py, tests/test_stop_queued_task.py, apps/web-server/tests/test_pr_endgame.py | pre-merge |

## Steps

A tried diff is at `wave4/aif2491.patch` in the research scratchpad, with the new
test file in `wave4/aif2491-tests/`. Line numbers are of origin/dev at 5a9b9226.
Write the tests first and see them fail.

1. Claim.
   - `routes/task_service.py` (before `keeps_queued_place`, line 1527): add the
     two helpers; import `functools` and `AsyncIterator, Awaitable, Callable`.
   - `routes/worktree_merge.py`: `@holds_worktree` directly above the function,
     under `@honest_status`, on resolve_worktree_conflicts (1000),
     resolve_uncommitted_conflicts (1486), resolve_git_merge_conflicts (1720)
     and discard_worktree (2757). In merge_worktree (2015) wrap everything after
     `await keeps_queued_place(...)` in
     `async with hold_worktree(f"{project_id}:{spec_id}")` (reindent only;
     review with `git diff -w`).
   - `routes/tasks.py:767`: `async with hold_worktree(..., service)` around
     `shutil.rmtree(spec_dir)`.
   - `routes/execution.py:749`: `async with hold_worktree(task_id,
     agent_service, late=True)` around `start_spec_creation`; change its
     `except BuildBackendUnavailableError: raise` to also re-raise
     `HTTPException`, or the `except Exception` below swallows the 409.
   - `routes/execution.py:679`: the simple fast path asks `refuse_while_fixing`
     again right before it writes; it writes without an await in between.
   - Tests: add the new file; give the fake agent services a `claim_fixer`
     (test_merge_paused_guard.py, which also needs `fixer_works`,
     test_keep_local_work.py, test_build_backend_503.py, the delete case in
     test_task_action_audit.py); add the 409 spec-creation test; in
     test_task_status_writer.py slice up to `"# No PR"` (the indent changed).
   → verify by `pytest tests/test_worktree_actions_ask_fixer.py
   tests/test_status_edit_queued.py tests/test_build_backend_503.py
   apps/web-server/tests/test_merge_paused_guard.py
   apps/web-server/tests/test_keep_local_work.py`
   Deps: none
   Traps: MCP stdio calls merge_worktree directly, so the check stays in the
   function, not in a `Depends`.
   Skills: none
2. Ask.
   - `routes/projects.py` archive_tasks, after the running check: append
     "Task <id> has a fixer working; try again later" when `fixer_works`.
   - `routes/worktree_merge.py:1922`, after the running refusal of abort-merge:
     `await refuse_while_fixing(task_id, get_agent_service())`.
   - `routes/execution.py`: the same in handoff_to_tfactory (after the spec
     check) and in dispatch_task_to_copilot (before line 2177).
   - Fakes: `fixer_works` in test_questions_api.py and in the handoff case of
     test_task_action_audit.py.
   → verify by `pytest tests/test_worktree_actions_ask_fixer.py
   tests/audit/test_task_action_audit.py tests/test_kubejob_delegation.py
   apps/web-server/tests/test_questions_api.py
   apps/web-server/tests/test_worktree_merge_abort.py`
   Deps: 1
   Traps: dispatch must not refuse a running planner (test_kubejob_delegation).
   Skills: none
3. Hung fixer.
   - `services/completion_orchestration.py`: add `_run_fixer_limited(spec_dir)`
     before `_claim_fixer` (58), import `MAX_FIXER_SECONDS` from
     `.fixer_claim`, use it at lines 549 and 654.
   - New `apps/backend/core/proc_tree.py`: `kill_descendants` (`/proc`, by
     parent id; SIGSTOP each found process and scan again until none is new,
     then SIGKILL all; does nothing for an ended process or pid <= 1) and
     `kill_tree` (that, then kill and await, at most 5 s). No new process group,
     so a build stop still reaches every child.
   - The five providers: `except asyncio.CancelledError:` calls `kill_tree`
     and re-raises; the timeout branch calls `kill_tree` too. codex_agentic
     `__aexit__` calls `kill_tree` when the session ends with an exception or
     the server does not stop in time; test it with a server that has a child.
   - `tools/executor.py` `_exec_bash`: `kill_tree` on cancel and on timeout.
   → verify by the hung-fixer, CLI and bash-tool tests, and
   `pytest apps/web-server/tests/test_pr_endgame.py tests/test_tool_executor_env.py
   tests/test_codex_stderr_drain.py`.
   Deps: none
   Traps: never release the claim from outside the thread.
   Skills: none
4. `CHANGELOG.md` (Fixed) and `guides/pr-endgame.md` (the one-agent paragraph);
   regenerate both autonomy-matrix files after the import changes.
   → verify by reading the diff.
   Deps: 1, 2, 3
   Traps: none
   Skills: none

## Tests

`pytest tests/` and `pytest apps/web-server/tests` with a temporary HOME; compare
with origin/dev. Queue tests also with
`DATABASE_URL=postgresql+asyncpg://nobody@127.0.0.1:1/none`.

## Rollback

Revert the commit. No data or schema changes.

## Deviations

- `tests/test_qa_providers.py` is changed too: the fake process in the two
  timeout tests needs an awaitable `wait`, because a timeout now waits for the
  killed process.
- `tests/test_handoff_push_lease.py` is changed too: it calls the hand-over
  route, which now asks the job store; without one (the Postgres CI job) that
  counts as a working fixer.

## Evidence

- 1 red: `pytest tests/test_worktree_actions_ask_fixer.py tests/test_build_backend_503.py` on origin/dev → 39 failed, 8 passed (test_a_detached_child_does_not_hang_a_command_timeout only because the module is new)
- 1: 324ced53
- 1: `pytest --asyncio-mode=auto -n 4 tests` in apps/web-server → 2855 passed, 1 skipped
- 2 red: `pytest tests/test_worktree_actions_ask_fixer.py` on origin/dev → fails for archive, abort-merge, hand-over and Copilot dispatch, part of the 39
- 2: `pytest` on the 96 related root test files with an unreachable Postgres URL → 2772 passed, 3 skipped, 2 failed (the fake processes in test_qa_providers.py, then fixed: 124 passed)
- 2: `pytest` on the archive and worktree-action tests after moving the busy check into a helper → 109 passed
- 3 red: `pytest tests/test_worktree_actions_ask_fixer.py` on origin/dev → fails for the hung watcher fixer and the cancelled CLI and bash calls, part of the 39
- 3: `pytest tests/test_worktree_actions_ask_fixer.py tests/test_build_backend_503.py tests/test_codex_stderr_drain.py` → 64 passed
- 4: guides/pr-endgame.md
- O1: `pytest tests/test_worktree_actions_ask_fixer.py tests/test_build_backend_503.py` → passed, part of the 64
- O2: `pytest tests/test_worktree_actions_ask_fixer.py` → passed, part of the 64
- O3: `pytest tests/test_worktree_actions_ask_fixer.py` → passed, part of the 64 (fake work and shell processes, no real agent)
- O4: `pytest` on the 96 related root test files and the web-server suite → no failure in the queue, stop and watcher tests

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] Timeout branches and the Codex server exit kill without waiting, so the claim can end before the process has stopped => fixed (plan/2026-12-23-2491-worktree-actions-ask-fixer.md)
- agy-plan r1 F2 The kill by parent id does not state its guards and can miss a process forked during the scan => fixed (plan/2026-12-23-2491-worktree-actions-ask-fixer.md)
- agy-plan r1 F3 Start's simple fast path writes spec files after an early check only => fixed (plan/2026-12-23-2491-worktree-actions-ask-fixer.md)
- agy-plan r1 F4 The decorated routes take the claim before the spec id is validated => rejected: project access is checked before the route runs, and the claim is released as soon as the route refuses the id
- agy-plan r1 F5 No test for the Codex server session, and both watcher closures should be covered (the closures already are, by test_a_hung_watcher_fixer_is_cancelled) => fixed (plan/2026-12-23-2491-worktree-actions-ask-fixer.md)
- agy-diff r1: 4 findings
- agy-diff r1 F1 [blocker] The two autonomy matrix files are not regenerated => rejected: regenerated with scripts/gen_autonomy_matrix.py, the output is identical and its --check passes
- agy-diff r1 F2 resolve_uncommitted_conflicts also accepts a bare spec id, which would claim another name than the fixer holds => rejected: over HTTP the access check requires project and spec id, and only tests call the function with a bare id
- agy-diff r1 F3 The Codex server exit calls kill_tree twice after an exception => rejected: the second call does nothing on an ended process, as the finding says
- agy-diff r1 F4 The refusal test accepts 400 and 409 for every action, and the detached-child test is said to pass without the change => fixed (tests/test_worktree_actions_ask_fixer.py)
