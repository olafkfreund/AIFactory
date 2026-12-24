---
status: draft
issue: 2399
intent: intent/2026-12-23-2399-delegated-approve.md
---

# Spec: an approved delegated task is delegated, not built here

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

1. **One rule for "delegate this".** `delegation_runner.delegation_issue(
   project_id, project, spec_dir)` returns the issue number, or `None` for a
   local build. It reads the flags with `_read_task_metadata`, so flags that
   Auto-Fix keeps only in `requirements.json` count. It needs
   `enableDelegation`, GitHub or GitLab, and a numeric issue. It returns `None`
   when `delegation_closed` is true: the delegation was declined or is finished.
   A missing issue number is logged. Start, Approve, Recover and the start after
   spec creation all use it.
2. **Approve.** With `auto_restart` and an issue number, approve-plan runs
   `run_delegation` in place of the local start. The check runs before the block
   that swallows restart failures, so a failing check is an error. The
   delegation runs after the audit entry, outside that block. A failure answers
   like Start: 409 when paused, 503 when the build backend is unavailable, else
   500. The approval stays recorded. The response gains `delegated` and
   `copilotAssigned`. A closed delegation starts locally (`autoRestarted`).
3. **No planner for an existing plan.** `run_delegation` starts no process when
   the plan already has subtasks. It posts that plan and assigns the agent. This
   is the normal approve case, on both build backends.
4. **Parked status.** On every way out, `run_delegation` moves a task still
   `in_progress` with no review reason to `backlog`. An active status with no
   process reads as stuck and offers Recover. Start delegates again.
5. **Other local builds.** Recover ignores `autoRestart` for a delegated task.
   The auto-start after spec creation calls `run_delegation`.
6. **Planning only.** In `agents/coder.py`, `stop_after_planning` returns at once
   when a plan with subtasks exists (it can exist only in the worktree), and
   never uses the inline solo session.
7. **Monitor.** Exit 0 of a command with `--stop-after-planning` is not
   continued and records no status. It sends a non-terminal usage snapshot, so
   the planner's spend still reaches CFactory. A non-zero exit is still failed.
8. **UI.** `PlanReviewSection.tsx` says it was delegated, that no agent was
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
  planner timeout without one.
- A delegated task shows in Backlog after a reload, not as delegated. The
  `delegated` live event is unchanged.
- First-run planning on kubejob (no plan yet) is not waited for, and reconcile
  still records that Job as completed. Left to #2408.
- The Auto-Fix start route (`start_auto_fix`) keeps its own flag check. Asked by
  issue number, it delegates again, also over a `declined` item. #2400 left it so.
- A planner run retried after a rate limit loses the flag in the monitor and is
  recorded `completed`. It does not continue into a build.
- The from-issue and trusted-plan routes build without reading
  `enableDelegation`. Not examined whether they can carry it; not changed.
- Nothing was run on a live portal or cluster.

## Verification

- O1, O5, O6: `apps/web-server/tests/test_approve_delegated.py`.
- O2: the two new tests in `tests/test_plan_review_gate_snapshot.py`.
- O3: `test_a_planner_only_run_is_not_continued_or_completed` and
  `test_a_failed_planner_run_is_still_recorded`.
- O4: the text is read in diff review or on a live portal. `tsc` only checks types.
