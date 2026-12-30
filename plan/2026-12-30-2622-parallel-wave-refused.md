---
status: approved
issue: 2622
spec: spec/2026-12-30-2622-parallel-wave-refused.md
tiers:
  1: "heavy — contract check for parallel workers"
  2: "heavy — which steps run after a concurrent wave"
  3: "standard — exit code of an unfinished build, with regression tests"
reviewers:
  - codex (diff)   # another provider than the implementer
files:
  - apps/backend/core/worktree.py
  - apps/backend/core/progress.py
  - apps/backend/agents/parallel_integration.py
  - apps/backend/agents/coder.py
  - apps/backend/cli/build_commands.py
  - apps/backend/cli/test_build_noop_guard.py
  - tests/test_parallel_wave_refused.py
  - intent/2026-12-30-2622-parallel-wave-refused.md
  - spec/2026-12-30-2622-parallel-wave-refused.md
  - plan/2026-12-30-2622-parallel-wave-refused.md
dependencies: []
---

# Plan: a build with refused parallel workers finishes its work or fails

Workers are checked with the contract of their task and get their own branch. Unfinished
steps go back to `pending` before the loop picks the next one. A build with unfinished
steps exits 1 and names them, unless it is paused or was capped by `--max-iterations`.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 workers of a verified task run, a held one is refused | tests/test_parallel_wave_refused.py | pre-merge |
| O2 unfinished steps are done by the serial loop | tests/test_parallel_wave_refused.py | pre-merge |
| O3 an unfinished build fails and names the steps | apps/backend/cli/test_build_noop_guard.py | pre-merge |
| O4 a signed task builds with a parallel wave on the cluster | the next proof run | post-merge |

## Steps

1. `core/worktree.py` `_handoff_metadata`: worker names resolve to their task; `parallel_integration._child_spec_name` uses the same constant → verify by the new tests
   Deps: none
   Traps: the check may not get weaker
2. `core/progress.py` `requeue_unfinished_subtasks`, called in `agents/coder.py` before `get_next_subtask` in the loop → verify by the new tests
   Deps: none
   Traps: never while a wave runs; write atomically, the web server reads the plan
3. `cli/build_commands.py`: `unfinished_subtasks` guard after the no-op guard → verify by the guard tests
   Deps: 2
   Traps: a pause is not a failure

## Tests

The new tests, all worktree, wave, parallel, progress, gate and build-command tests, then CI.

## Rollback

Revert the pull request.

## Deviations

- Step 1 also starts a worker from the local task branch. `create_worktree` fetched the
  branch from `origin` first; after a retry, a resumed question or on an adopted branch
  that is an older version, without the steps built in this run.

## Evidence

- 1 red: `pytest tests/test_parallel_wave_refused.py` with the old `core/worktree.py` → 4 failed, "Unverified approved branch handoff"; a held task's worker was not refused
- 1: `pytest tests/test_parallel_wave_refused.py` → 7 passed (real git, a faked agent session)
- 2 red: `get_next_subtask` after a refused wave → None with both steps `in_progress` (asserted in the test)
- 2: `pytest tests/test_parallel_wave_refused.py` → 7 passed
- 3: `pytest apps/backend/cli/test_build_noop_guard.py` → 20 passed
- O1: `pytest tests/test_parallel_wave_refused.py` → 7 passed
- O2: `pytest tests/test_parallel_wave_refused.py` → 7 passed
- O3: `pytest apps/backend/cli/test_build_noop_guard.py` → 20 passed
- O2: all 235 test files that use these parts → 4486 backend and 1638 web-server tests passed

## Review triage
