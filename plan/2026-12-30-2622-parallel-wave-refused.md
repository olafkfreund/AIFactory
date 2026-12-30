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

None yet.

## Evidence

## Review triage
