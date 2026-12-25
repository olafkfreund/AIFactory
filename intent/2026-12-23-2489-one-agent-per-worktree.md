---
status: approved
issue: 2489
author: olafkfreund
---

# Intent: one agent per task worktree (#2489)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Problem

A QA fixer is not visible to the build queue. #2488 only asks whether a build
runs or waits. So on `dev`:

- two confirmed corrections for an idle task start two fixers in one worktree;
- Start and Recover start a build next to a correction fixer;
- the pull request watcher starts its fixer or rebase next to a correction
  fixer and pushes HEAD, and a correction starts next to the watcher's fixer;
- a build can start between the #2488 check and the start of the fixer.

Reproduced with `tests/test_one_fixer_per_task.py`: with the code of `dev` all
18 cases fail.

## Proposed outcome

- **O1.** Of two confirmed corrections one starts a fixer. The other is a 409
  that TFactory retries, and writes nothing.
- **O2.** While a fixer works, no build of the task starts, on any replica.
- **O3.** The watcher starts no fixer or rebase next to a correction, and a
  correction is refused while the watcher's fixer works.
- **O4.** The claim ends with the fixer (in process or Job). A dead replica does
  not block the task for ever.
- **O5.** Build, then correction, then re-test still works, and so do the
  watcher's own fix cycles.

## Affected users and systems

The `apply-correction` route and its MCP proxy, Start, Recover, plan approval, every
caller of `start_task_execution`, the PR endgame, the job store (`job_states`), TFactory
hand-backs.

## Constraints

Keep the rules of #2095, #2116, #2178, #2472, #2476, #2484 and #2488. No new
table, setting, service or dependency. No change in TFactory.

## Open questions

None. Settled by the manager:

- A Start during a fixer is refused, not queued.
- Worktree merge, discard, task delete and archive, and Copilot dispatch, are
  not guarded here. File a follow-up.
