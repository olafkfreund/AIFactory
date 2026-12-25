---
status: approved
issue: 2495
author: olafkfreund
---

# Intent: a spec being written is visible to every replica

## Problem

The process that writes a task's spec is known only to the server that started
it (`running_tasks` in `services/agent_spec_creation.py`). It has no job row and
no claim. With two replicas, or during a rolling update, the other replica sees
an idle task. It can start a second spec creation or a fixer, start a build,
merge, discard or delete the task, and its watchdog can mark it failed.

Checked on origin/dev at 5a9b9226: still true. A two-instance test on one SQLite
job store shows `fixer_works` and `claim_fixer` on the second instance treat the
task as free.

## Proposed outcome

- **O1.** While a spec is written, another replica refuses a second spec
  creation, a fixer, a build, merge, discard and delete, and its 409 says why.
- **O2.** The record ends when the process ends or the start fails, stays across
  a retry, and expires by itself when its server dies.
- **O3.** While its server stays up, the replica that writes the spec behaves as
  today: Stop, Recover, the restart of a stale spec process and the build that
  follows all work. After a restart the task stays busy until the claim expires
  (up to two minutes).
- **O4.** The watchdog on another replica does not mark that task failed.

## Affected users and systems

AIFactory control plane with more than one replica, or during a rolling update.

## Constraints

No new table, setting or mechanism: reuse the claim of #2489 or a job row. A
single-replica installation behaves as today, except for that wait after a
restart. #2494 (stop and its wait) is
handled elsewhere.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- Reuse the fixer claim, not a job row: a build row would count against the
  concurrency cap and be read as a build.
- Stop from another replica stays out of scope (it answers 404 today).
