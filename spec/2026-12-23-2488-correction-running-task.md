---
status: approved
issue: 2488
intent: intent/2026-12-23-2488-correction-running-task.md
---

# Spec: no correction next to a running build (#2488)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

In `apply_task_correction` (`apps/web-server/server/routes/execution.py`), in
the existing `if request.confirm:` block, refuse when
`keeps_queued_place(...)` or `service.is_running_anywhere(task_id)` is true.
Queued is asked first, because a task only moves from queued to running
(`agent_queue.py`). One 409 message covers both.

An unreadable job store: the queued check is strict and answers 503 first, which
TFactory retries. If only the second read fails, `is_running_anywhere` reads as
running and the answer is the 409, which TFactory also retries. Nothing is
written in either case.

The direct callers are `_fix_fn` and `_conflict_fixer` in
`completion_orchestration.py`. They do not run inside the build's completion:
`run_pr_endgame` starts `watch_and_finish` as a background task that first polls
30 s later, for up to 20 minutes. The build has ended by then, and a new build
can start (Start or Recover, no Stop needed).

So the watcher gets an optional `busy` hook, asked next to `_paused` on each
poll. `completion_orchestration.py` passes
`is_queued_anywhere(task_id)` first, then `is_running_anywhere(task_id)`: a
queued build can be promoted at any moment. While either is true the watcher reads no verdict
and starts no fixer, rebase, push or merge, and no fix cycle is used. One check
in the watcher also covers the rebase, which runs before the conflict fixer.

Auto-Fix and delegation do not call `apply_correction`.

## Alternatives rejected

- A check inside `qa.correction.apply_correction`: the backend cannot see the
  web server's running tasks, and it comes after the conflict rebase.
- A 409 raised from `_fix_fn` and `_conflict_fixer`: the conflict path swallows
  it, and has already rebased the worktree.
- 503 for a running task: TFactory retries it, but the issue asks for 409.
- A second message without the TFactory phrase: TFactory would record the
  hand-back as failed and not send it again.
- A change in TFactory: not needed.

## Risks

- TFactory gives up after 20 attempts or 24 hours. A task that runs longer
  records the hand-back as failed.
- A resend of an already accepted hand-back gets 409, not `duplicate`, while the
  task runs. The next retry gets `duplicate`.
- The 409 text is a contract with TFactory `agents/handback/retry.py`. The new
  test pins the phrase.
- A build that starts after the check, while a fixer works, is not stopped, and
  `_fix_fn` then pushes HEAD. This needs a per-task claim (follow-up).
- A build longer than the watcher's 20 minutes ends it as `paused_timeout`: the
  findings are not fixed by that watcher and it does not merge. The new build
  starts no endgame of its own (`.pr_endgame_done` is there), so the pull
  request stays open for a person.
- A job row left at `running`, or an unreadable store, holds the watcher the
  same way (fail closed).
- Kubernetes builds were not tested: the watcher may wait some extra polls
  until the reconcile loop drops the finished build.

## Verification

- O1: `tests/test_running_task_correction.py`, the three refusal tests.
- O2: the same file (preview, idle task) and `tests/test_queued_second_worker.py`.
- O3: the same file, `test_endgame_leaves_a_building_worktree_alone`.
