---
status: approved
issue: 2514
intent: intent/2026-12-25-2514-stop-during-retry.md
---

# Spec: a Stop during an automatic retry ends the retry too

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

Builds on #2494. There `stop_task` sets `stopped_by_user` on the process of
the run it stops, and `monitor_process` checks it once, before any further
step. The mark stays on that process object, also after `stop_task` has
removed the task or a new Start has replaced it.

- Both retry functions in `agent_credential.py` take `run`, the process being
  retried, and start the new one through one helper, `_spawn_retry`. It
  replaces the two copies of the spawn code.
- `_spawn_retry` returns `None` without starting anything when `run` is
  stopped (O1).
- Stop can arrive while the process is being created. `stop_task` then only
  sees the old one. So the helper checks again after the spawn and ends the
  new process with `_kill_process_group`, the bounded kill for a process whose
  output nothing reads yet (O2). No `await` lies between this check and the
  monitor recording the new process, so no Stop can slip in there.
- The helper closes both terminal ends in a `finally` (O3). The model retry
  already closes both today. The helper logs one line when a Stop makes it
  skip or end a retry, so the operator can see that an announced fallback or
  switch did not happen.
- A Stop and a new Start can both happen during a retry's `await`. A retry
  whose `run` is stopped therefore leaves `_task_profiles` alone: the entry
  may be the new run's, and `attempt: 2` in it would refuse that run's own
  retry. No `await` lies between this check and the helper's first one.
- `monitor_process` passes `run=proc` and, after each retry call, returns if
  `proc` is stopped. Without this a `None` result would fall through to the
  other retry and the normal exit handling. In the model path this check
  also keeps a stopped spec creation from chaining into a build (O4). In the
  profile path it is defensive: the later `_task_stopped` check returns too.

## Alternatives rejected

- Check only in the monitor after the retry, and kill there: a process is
  started for a stopped run, which O1 forbids.
- A per-task lock around Stop and retry: more code, and Stop would wait on
  the retry's awaits.
- Read `_task_stopped`: it is keyed by task id and is emptied by the monitor,
  so it can be gone or belong to a later run.

## Risks

- #2494 must be in `dev` first. Without its mark the checks never fire.
- A Stop during the retry may still be followed by the profile switch or
  fallback message, and by the active profile changing on a rate limit. No
  process is started. Accepted.
- `stop_task` can return a moment before the just-started process is ended
  (at most about 10 s, the two graces of `_kill_process_group`).
- A process the new one detached in that moment into its own session is not
  found. It has run for milliseconds. Accepted.
- The profile retry now closes the terminal's master end, as the model retry
  does today. A read of stdin then ends at once instead of hanging. A run
  that took the terminal as its own would be hung up; `run.py` is Python and
  does not open it. A `bash` leader does (seen in a test).
- Not covered: a Stop during the chained starts (build after spec creation,
  auto-continuation). See the intent's open questions.
- Not covered: `_task_stopped` is keyed by task id, and the stopped run's
  monitor clears it only after the retry call returns. A run started and
  stopped, or ended, in that time can lose its own entry or see the old one.
  The time is longer than before only when the Stop hit the spawn itself (at
  most about 10 s). Left for a follow-up; its `stopped_by_user` mark is not
  affected.

## Verification

`tests/test_stop_during_retry.py`, both event loops, both retries:

- O1: Stop during the retry's last `await` before the spawn: nothing spawned,
  and the tracking a new Start recorded meanwhile is unchanged.
- O2: Stop right after the spawn: the process and its child have ended and
  the task is not in `running_tasks`.
- O3: the open descriptor count is the same after three more retries.
- O4: Stop during a spec creation's model retry: no retry and no build is
  started.
- `mypy --strict` error counts of the two changed modules do not rise.
