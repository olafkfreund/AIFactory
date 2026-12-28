---
status: approved
issue: 2523
intent: intent/2026-12-25-2523-stop-between-processes.md
---

# Spec: Stop also works between two processes of a task

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

**One mark per run.** `stop_task` already sets `proc.stopped_by_user`.
`_task_stopped` duplicates it under the task id, so it is removed and its
readers in `process_monitor.py` read the process mark.

**A visible hand-off.** Before the monitor drops the old process to start the
next one, it records it in `AgentService._handoffs[task_id]`. The monitor
wrapper removes the entry when the monitor ends. While the entry is there and
unmarked, `is_running` is true and `stop_task` accepts the Stop.

The monitor starts what comes next through one helper, `_start_next`, which
puts the run in a context variable, `HANDOFF_RUN`. A Stop marks that run
before its first wait, and then:

1. **Nothing new starts.** `_start_next`, `start_task_execution` (every
   backend) and `_spawn_task_execution` (just before the process is made)
   refuse a marked run. The pooled credential is returned.
2. **A start already under way is let finish, then stopped.** Each
   `start_task_execution` records an event in `_starting[task_id]`. A Stop
   during a hand-off waits for it, then ends what is there: the process, the
   Kubernetes Job (its reference is recorded by then) or the queue entry.
   There is no second, later `stop_task` call, which could end a run the user
   started afterwards.
3. **The Kubernetes path is still reached.** `stop_task` tries the Job
   whenever the task has no process, also during a hand-off.
4. **No other Start during a hand-off or its Stop.** The clean-up is by task
   id, so the id is in `_stopping` until `stop_task` returns. `between_runs`
   is true then, and during a hand-off except in the hand-off's own start.
   `start_task_execution` and `start_spec_creation` refuse with "already
   running". `_start_next` drops the hand-off entry once what comes next is
   registered. A second Stop waits for the first and answers success.
5. **A delegation stops.** `_require_not_paused` also raises for a marked run,
   so the plan is not posted and nobody is assigned if the Stop comes before
   that step. `_park` leaves the status alone for a marked run.
6. **Forced Recover** also calls `stop_task` when `between_runs` is true.
7. **An ended run does nothing more by task id.** After every await between the
   end of a process and the end of its monitor, the monitor returns, or skips
   the step, if its run was stopped or another run holds the id. This comes
   before the first thing done by id: the user id and the notification, the
   end events, the rmux reap, the tracking clean-up, a stopped planner's
   partial plan, the log note after the claim is given up, and opening a
   question. The same check follows the review checkpoint's status write.
8. **A stopped run's monitor sends nothing.** The monitor puts its run in a
   second context variable, `MONITORED_RUN`. The two event funnels
   (`_safe_emit_task_update`, `_safe_emit_task_status`) and the progress
   callbacks drop what comes from a stopped one, so a Stop between two events
   of one call ends the later one. `stop_task` runs outside and still announces.
9. **Nothing stale is left behind.** `_starting` drops a task's empty entry.
   Stopping a Kubernetes build removes its id from the in-memory live set, so
   a new Start is not refused until the next reconcile.

The run monitor clears `HANDOFF_RUN` first, so a later queue drain does not
inherit a stopped run's mark.

**Terminal descriptor.** `background.close_when_ended(proc, fd)` closes the
master end once the process has exited. The slave end is closed in a
`finally`, and both are closed when the spawn fails.

**On top of the earlier changes.** `stop_task` keeps dropping a pending
delegation and setting a partial plan aside (#2555). A spec creation takes the
task's claim before it spawns (#2495); the refusal in point 4 comes after it and
releases the claim again. Where the claim cannot be had, the message is "is
busy".

## Alternatives rejected

- Keep the old process in `running_tasks` until the next one is registered:
  every "already running" guard and the concurrency count would need an
  exception for it.
- A `replaces=` argument through `start_task_execution`, the queue and the
  durable path: four signatures for one check.
- Stop the new process after it has started, with a second `stop_task` call
  from `_start_next`: it acts on the task id, so it can end a later run, and
  on the durable path the first Stop can drop a process it has not seen.
- Check the mark inside the Kubernetes dispatch, just before the Job is made:
  waiting for the start and deleting the Job covers it with one rule.
- Close the master end right after the spawn, as the two retries do: the
  child's standard input would end at once. On the main start path that is a
  behaviour change nobody asked for.

## Risks

- `is_running` is true for the whole hand-off. For a build that is a moment;
  for a delegation it is as long as the planner and the posting take. A build
  start, a spec creation or a delete is refused in that time. A Start that
  delegates to Copilot does not pass these guards and is unchanged.
- A correction claim does not look at the hand-off (read from the code): it
  can still be taken between two processes, as before this change.
- A queue drain of this same task, running while its own hand-off is still
  queuing it, would be refused. The window is a few awaits at capacity.
- A Stop that arrives while a start is under way waits for it. A Kubernetes
  dispatch (worktree, upload) can take some seconds.
- A comment or assignment call already sent when the Stop arrives still lands,
  and the task then reads delegated. The Stop answers success.
- Still open, all narrow: the worktree sync sends subtask and log events
  past the funnels (they show the current files); an rmux kill already under
  way when the next run starts names the same session; the completion event of
  an ended run that is already being sent still goes out; a run that ended by
  itself can still have its last event in flight when the user starts again.
- A queue drain of another replica is not covered. The hand-off record is in
  memory, like `running_tasks`: a Stop on another replica is as before.
- A test that fakes `pty.openpty` with invented numbers must also fake
  `close_when_ended`, or a real descriptor with that number is closed later.

## Verification

All in `tests/test_stop_between_processes.py`.

- O1: a stopped run's monitor is held while the next run fails; a run started
  during a stopped delegation is left running and its status is kept; a Stop
  while the old run's end status is being written keeps the next run, its
  user id and terminal, and announces nothing.
- O1 also: a Stop during the end announcement, between two events, at the
  review checkpoint, while the claim ends or a question is announced; a failed
  continuation and a stopped planner leave a newer run alone.
- O2: after spec creation and between sessions, a Stop before and during the
  spawn, with and without the durable store (faked); a Stop while a Job is
  dispatched or a build is queued; during a delegation; nothing starts after.
- O2 also: a second Stop; a spec creation or build start during a hand-off
  or its Stop is refused; forced Recover during a hand-off stops the run.
- O3: the number of open terminal master ends does not grow after successful
  and failed build starts and spec creations.
