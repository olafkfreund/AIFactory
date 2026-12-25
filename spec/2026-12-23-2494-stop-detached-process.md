---
status: approved
issue: 2494
intent: intent/2026-12-23-2494-stop-detached-process.md
---

# Spec: Stop ends the run, whatever a detached process does

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

1. `_ended(proc)` waits for the exit and then for EOF on both output streams
   (`StreamReader.at_eof()`). uvloop's `wait()` returns at exit; the standard
   one returns only when the pipes close. This gives both the same meaning.
2. `AgentService._stop_process(proc)`:
   SIGTERM to the group, wait `_STOP_GRACE_S` (5 s) on `_ended`. If it ended,
   SIGKILL the group id anyway (a child with redirected output holds no pipe)
   and return. Otherwise `kill_descendants` (from `core/proc_tree.py`, not for a spec Job); SIGKILL
   to the group, also by group id because the leader may be reaped; wait 5 s;
   then close the subprocess transport. That ends the readers and, on the
   standard loop, `wait()`.
3. `stop_task` sets `proc.stopped_by_user` and calls `_stop_process`. The
   monitor returns right after its final file sync when the mark is set, before
   model fallback, profile failover and the next stage. The mark is on the
   process, not the task id, so a new run is not affected. `stop_task` ends
   with `_drain_queue()`, because the monitor may have drained while the slot
   was still taken.
   `_monitor_process` also returns then, without freeing the durable row or
   draining: `stop_task` did both, and a new start of the task may be queued, so
   a late `mark_terminal` would write over its row. The retry spawns in
   `agent_credential.py` get `start_new_session=True` like the first spawn, so
   the group Stop signals is the run's own and never the web server's.
4. The monitor's rate-limit restart uses `_stop_process`. The recover route
   calls `stop_task`, so the old monitor starts no fallback, failover or next
   stage. Seen by the user: a short `human_review` status before the reset
   status, the log phase marked failed, a pending delegation dropped, and the
   queue drained before an auto-restart (FIFO).
   The GitHub runner's timeout uses `kill_tree`.
5. The durable start frees its row on any exception, cancellation included,
   unless a process is already in `running_tasks` or a k8s Job owns the row.

## Alternatives rejected

- Reuse `_kill_process_group`: it reads the pipes with `communicate()`, and the
  output readers already own them.
- Only wrap the wait in `wait_for`: readers and monitor stay alive, and uvloop
  never reaches SIGKILL for a group member.
- Cancel the reader and monitor tasks: needs a task registry at every spawn
  site.
- `kill_descendants` before SIGTERM: removes the graceful stop.
- Record descendant ids before SIGTERM and kill the survivors later: more code,
  and a reused pid could be killed.
- A second "no retry" mark for Recover: two marks and a second clean-up path.

## Unbounded waits after a kill

| Site | Decision |
| ---- | -------- |
| `agent_service.stop_task` | fixed |
| `process_monitor` rate-limit restart (terminate, then wait) | fixed |
| `routes/execution.py` recover (terminate, then wait) | fixed, via `stop_task` |
| `runners/github/gh_client.py` timeout (kill, then wait) | fixed |
| `agent_job_backend.py` cancelled correction Job | left: a Job, no pipes, the wait is wanted |
| `investigation_export.py` `process.wait()` | left: `Popen.wait` does not wait for pipes |

Other `proc.wait()` calls follow a normal end of output, not a kill, or are
already bounded.

## Risks

- `proc._transport` is private. It exists on the stdlib `Process` under both
  loops and is read with `getattr`. The tests run on both loops.
- `at_eof()` is false while bytes sit unread. Readers drain every stopped
  process; if one had died, Stop takes both graces (10 s) and then closes.
- Not solved: a Stop that lands while the monitor is already starting a retry
  or failover process does not stop that new process. Read in the code, not run;
  the same before this change.
- If `stop_task` fails to write the row, the exit monitor no longer writes it a
  second time; startup reconcile handles such a row.
- A spec-creation k8s Job has no local pipe to close, so Stop returns after
  about 10 s even if the Job's runner is still in a slow API call (up to 30 s
  each). Before, Stop waited for the runner. The runner goes on and deletes the
  Job; job names are unique per dispatch, so a new start is not hit. Read in the
  code, not run.
- Closing the pipes drops output a detached process writes after the Stop.
- Not solved: a process in its own session survives a normal Stop. When the
  build ends on SIGTERM it is re-parented, and `kill_descendants` finds nothing
  (checked: the child was alive after `_stop_process`). It is killed only if the
  build's leader is still running after 5 s. It can hold ports and write into
  the worktree while a new run of the same task works there.
- A group child with redirected output is killed as soon as the leader has
  exited, with no grace of its own (`_kill_process_group` does the same).
- Not solved: a cancel inside `create_namespaced_job` frees the row although the
  Job may exist. An ordinary error there does the same today. The window is one
  API call, mostly at shutdown.
- Not solved: queue drain starts (`_drain_queue_durable`) keep
  `except Exception`. A cancel there leaves that row and the other promoted rows
  `running`. The fix is to put them back in the queue, which is its own change.
  Read in the code, not run.
- Not solved: a cancel that lands inside the admission commit itself.
- Lock file pins uvloop 0.23.0; the trial ran 0.24.0.

## Verification

- O1, O2: `tests/test_stop_detached_process.py`, real shell processes, both
  loops: orphaned child, same-group child ignoring SIGTERM (with and without
  the pipe), own-session child with a living parent, no retry after Stop, the
  queue drained after the slot is free.
- O2, O3: the recover and rate-limit tests in the same file; the detached-child
  test in `test_gh_client.py`.
- O1, O2: `test_late_monitor_leaves_a_queued_restart_queued` (real SQLite
  store, full queue, Stop then Start, and Recover with `autoRestart`) and
  `test_a_retried_build_leads_its_own_group`, both loops.
- O4: `test_durable_cancelled_start_frees_the_row`: no owner, a local process,
  a k8s Job.
