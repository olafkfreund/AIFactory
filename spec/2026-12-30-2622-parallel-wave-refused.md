---
status: approved
issue: 2622
intent: intent/2026-12-30-2622-parallel-wave-refused.md
---

# Spec: a build with refused parallel workers finishes its work or fails

## Design

1. `core/worktree.py` owns the worker name `<task>__w__<step>`. For a worker,
   `_handoff_metadata` runs the full check on the parent task and then returns no
   metadata: the worker never adopts the approved branch, it gets `aifactory/<worker>`.
   A held, missing or changed contract still raises.
2. The coder loop puts every `in_progress` step back to `pending` before it picks the
   next one. At that point no worker runs, so such a step is unfinished by definition.
   `pending` stays the one queue for the plan model, the serial loop and the waves (#1176).
3. After the agent run, `run.py` exits 1 when steps are unfinished, with their ids.
   Excluded: the PAUSE file, plan status `human_review`, and a run with
   `--max-iterations`, where stopping early was asked for. A failed Job is recorded as
   failed and is not handed over; the branch is still pushed by the existing `finally`.

## Alternatives rejected

- Skip the check for workers: a held contract would then run.
- Let the serial loader take `in_progress` too: the three layers would disagree again.
- Check in the web server only: the local and subprocess backends would stay wrong.

## Risks

- A build that so far ended "completed" with stuck steps now fails. That is wanted.
- Workers now really run in parallel for signed tasks. The merge and gate code is used
  as before, but it has not run with such a task. The next proof run shows it.

## Verification

- O1: a real git repository and a signed contract: verified, held, changed, and with an adopted branch.
- O2: a plan with an `in_progress` step through the real loop function; a refused wave followed by the serial loop.
- O3: the guard for each status, pause and cap; the exit code of the build command.
