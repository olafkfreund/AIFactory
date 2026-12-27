---
status: approved
issue: 2538
author: olafkfreund
---

# Intent: Auto-Fix starts a limited number of runs per poll (#2538)

## Problem

With Auto-Fix on, one poll (`POST /api/projects/{id}/auto-fix/check-new`,
sent by the page every 5 minutes and on Refresh) imports and starts every
listed issue that has no spec yet. There is no limit, so up to 100 paid runs
can start at once. `APP_MAX_CONCURRENT_TASKS` only queues them; every one
still runs.

Checking the code showed two more ways to pay twice:

- Two polls that overlap (two tabs) each see the same issue as new and each
  write a spec and start a run for it.
- The page sends `/auto-fix/{N}/start` again for every issue `check-new` just
  started. For a delegated task whose planner has ended, that runs the planner
  again and posts to the issue again.

## Proposed outcome

- **O1.** One poll of a project starts at most 3 new issues by default, oldest
  first; the operator can change the number.
- **O2.** The others wait, start in later polls, and the log and the
  `check-new` answer say how many wait.
- **O3.** Polls that overlap start no issue twice and no more than one poll's
  limit.
- **O4.** The page does not start again what the server has just started.

## Affected users and systems

AIFactory web server and web portal. Projects with Auto-Fix on. TFactory and
PFactory have the same service and copy the change later.

## Constraints

No new dependency, table or service. No new page-code lint warnings.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- Default 3, one server-wide setting, not a per-project field.
- A "round" is one poll. Polls that do not overlap each count.
- A poll reads the newest 1000 open issues on GitHub (was 100), so waiting
  ones stay in view. GitLab and Azure DevOps stay at 100. This also means
  Auto-Fix now works through an older backlog that it never saw before.
- The label intake poller has no limit either; it is left unchanged.
