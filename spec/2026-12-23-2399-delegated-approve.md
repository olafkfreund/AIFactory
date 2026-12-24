---
status: approved
issue: 2399
intent: intent/2026-12-23-2399-delegated-approve.md
---

# Spec: an approved delegated task is delegated, not built here

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

1. **One rule for "delegate this".** `delegation_runner.delegation_issue(
   project_id, project, spec_dir)` returns the issue number, or `None` for a
   local build. It reads the flags with `_read_task_metadata`, so flags kept only
   in `requirements.json` count. It needs `enableDelegation`, GitHub or GitLab,
   and a numeric issue. It returns `None` when `delegation_closed` is true. A
   missing issue number is logged. Start, Approve, Recover and spec creation all
   use it.
2. **Approve checks first.** With `auto_restart`, it reads the rule and builds
   the provider before it writes anything. A provider error answers 500 and the
   plan stays unapproved.
3. **Approve delegates.** With an issue number it starts no local build and
   awaits `run_delegation` after the audit entry. A failure answers 409 when
   paused, 503 when the build backend is unavailable, else 500. The approval
   stays recorded. The response gains `delegated` and `copilotAssigned`.
4. **No planner for an existing plan.** `run_delegation` posts that plan and
   assigns the agent. This is the normal approve case, on both backends.
5. **No stuck status.** On every way out, `run_delegation` moves a task still
   `in_progress` with no review reason to `backlog`. On an error it also emits
   `backlog`, so the live page follows. Approve does the same when it started
   nothing and nothing runs, including `auto_restart: false`.
6. **Never both.** A delegated task's spec creation runs with `--no-build`, in
   subprocess and kubejob mode. That is decided before the process starts. The
   monitor delegates only if the command stopped there and exited 0. If the flag
   was set while the process ran, the process may have built already, so the
   task is not delegated. If the flag was cleared, the monitor starts the build.
   A failed run of a delegated task builds nothing. The task log says which.
7. **Recover** ignores `autoRestart` for a delegated task.
8. **Planning only.** In `agents/coder.py`, `stop_after_planning` returns at once
   when a plan with subtasks exists, and never uses the inline solo session.
9. **Monitor.** Exit 0 of a `--stop-after-planning` command is not continued,
   records no status and sends no failure notification. It sends a non-terminal
   usage snapshot, so CFactory still gets the planner's spend. Retried runs keep
   their command, so the monitor still sees the flag.
10. **UI.** `PlanReviewSection.tsx` says it was delegated, that no agent was
    assigned, that coding starts, or that coding did not start. A delegation
    error is shown by the existing error box.

## Alternatives rejected

- **Only tell the user it builds locally.** It drops the choice the task made.
- **Have approve-plan call `start_task`.** It takes a raw request, repeats the
  gates and resolves models. The runner is already the shared path.
- **Only fix `coder.py`.** A kubejob planner Job that exits 0 is still recorded
  completed by reconcile, which never reads the flag.
- **A new `delegated` task status.** A larger change across the UI. `backlog`
  claims nothing and Start works from it.
- **Refuse delegated tasks inside `start_task_execution`.** The planner run and
  possible fallback builds go through it. Not examined enough to guard there.

## Risks

- Approve now waits for the delegation: seconds with a plan, up to the 300 s
  planner timeout without one. The same wait now happens in the spec monitor.
- A delegated task shows in Backlog after a reload, not as delegated. The
  `delegated` live event is unchanged.
- First-run planning on kubejob (no plan yet) is not waited for, and reconcile
  still records that Job as completed. Left to #2408.
- The Auto-Fix start route (`start_auto_fix`) keeps its own flag check. Asked by
  issue number, it delegates again, also over a `declined` item. It builds
  nothing. #2400 put this out of scope.
- Every task that auto-starts after spec creation gets one log line "Not
  delegated", also one that never asked for delegation.
- The from-issue and trusted-plan routes build without reading
  `enableDelegation`. Not examined whether they can carry it; not changed.
- Nothing was run on a live portal or cluster.

## Verification

- O1, O5, O6: `apps/web-server/tests/test_approve_delegated.py`.
- O2: the two new tests in `tests/test_plan_review_gate_snapshot.py`.
- O3: the planner-only and retried-run tests.
- O4: `PlanReviewSection.test.tsx`.
