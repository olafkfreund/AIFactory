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
  - tests/test_ask_human_pause.py               # a capped run now says so
  - tests/test_plan_review_gate_snapshot.py     # as above
  - tests/test_run_gates_snapshot.py            # as above
  - tests/test_build_interrupt_resume_approval.py  # as above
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
- After the review: the worker's task is passed to `WorktreeManager(worker_task=...)`
  instead of being read from the name; step ids that map to the same folder name get a
  hash; a worker whose changes cannot be committed fails and keeps its folder; the serial
  turn after a wave counts its own commits only; no wave starts while an answer is unread;
  only a run that reached `--max-iterations` is excused (the loop returns that reason);
  an unreadable plan fails the build.

## Evidence

- 1 red: `pytest tests/test_parallel_wave_refused.py` with the old `core/worktree.py` → 4 failed, "Unverified approved branch handoff"; a held task's worker was not refused
- 1: `pytest tests/test_parallel_wave_refused.py` → 16 passed (real git, a faked agent session)
- 2 red: `get_next_subtask` after a refused wave → None with both steps `in_progress` (asserted in the test)
- 2: `pytest tests/test_parallel_wave_refused.py` → 16 passed
- 3: `pytest apps/backend/cli/test_build_noop_guard.py` → 25 passed
- O1: `pytest tests/test_parallel_wave_refused.py` → 16 passed
- O2: `pytest tests/test_parallel_wave_refused.py` → 16 passed
- O3: `pytest apps/backend/cli/test_build_noop_guard.py` → 25 passed
- O2: all 236 test files that use these parts → passed (4495 backend, 1638 web-server)

## Review triage

- codex-diff r1: 8 findings
- codex-diff r1 F1 [blocker] a task named like a worker is checked under the wrong name => fixed (tests/test_parallel_wave_refused.py)
- codex-diff r1 F2 [blocker] different step ids can share one worktree => fixed (tests/test_parallel_wave_refused.py)
- codex-diff r1 F3 [blocker] a worker branch can be the approved source branch => fixed (tests/test_parallel_wave_refused.py)
- codex-diff r1 F4 [blocker] work that could not be committed is deleted => fixed (tests/test_parallel_wave_refused.py)
- codex-diff r1 F5 [blocker] the serial turn takes a refused wave's commits as its own => fixed (tests/test_parallel_wave_refused.py)
- codex-diff r1 F6 [blocker] a resumed wave starts before answers are delivered => fixed (tests/test_parallel_wave_refused.py)
- codex-diff r1 F7 any `--max-iterations` run is excused => fixed (tests/test_parallel_wave_refused.py)
- codex-diff r1 F8 an unreadable plan counts as finished => fixed (apps/backend/cli/test_build_noop_guard.py)
- codex-diff r2: 6 findings
- codex-diff r2 F1 [blocker] a failed `git add` still counts as committed => fixed (tests/test_parallel_wave_refused.py)
- codex-diff r2 F2 [blocker] a resumed interactive build skips the check => fixed (tests/test_build_interrupt_resume_approval.py)
- codex-diff r2 F3 [blocker] a guardrail halt reads as a reached cap => fixed (tests/test_parallel_wave_refused.py)
- codex-diff r2 F4 a literal step id can equal a hashed one => fixed (tests/test_parallel_wave_refused.py)
- codex-diff r2 F5 a plan with wrong collection types counts as finished => fixed (apps/backend/cli/test_build_noop_guard.py)
- codex-diff r2 F6 worker statistics include the task's own commits => fixed (tests/test_parallel_wave_refused.py)
