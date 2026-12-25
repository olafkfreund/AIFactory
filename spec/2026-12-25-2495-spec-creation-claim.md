---
status: approved
issue: 2495
intent: intent/2026-12-25-2495-spec-creation-claim.md
---

# Spec: spec creation holds the task's claim

## Design

- `start_spec_creation` (`services/agent_spec_creation.py`) takes the claim of
  `claim_fixer` before the spawn and keeps it in `_spec_claims[task_id]`. The
  old body becomes `_spawn_spec_creation`. All callers go through this method.
- The exit monitor is spawned in the same step that fills `running_tasks` (the
  first progress event moves after it). A start that fails or is cancelled
  before that releases the claim; after that the monitor does.
- Start already holds the claim (`hold_worktree`). It passes it on with
  `claim=`. `claim.followed` then tells `hold_worktree` not to release it.
- Release, through one `end_spec_claim(task_id)`:
  - `_monitor_process`, in a `finally`, unless a retry took the slot. It
    releases only the claim that was live when the monitor started. It waits for
    the process to end first, because `monitor_process` can give up (#1771) on a
    live process. A cancelled monitor (shutdown) releases nothing; the claim
    expires.
  - `monitor_process`, as soon as the spec process's tracking is cleared,
    because `admit` refuses a claimed task and both the build and the planner
    run of a delegation start from there.
  - `stop_task` and Recover, so a build right after them is not refused.
- The claim is renewed every 30 s and expires 120 s after its server dies. The
  two-hour fixer limit does not apply: spec_runner may chain into a long build,
  and the claim then covers that build too.
- `fixer_works` answers False on the replica that writes the spec once the
  process is in `running_tasks`: that covers it there, and Recover with `force`
  must still work. While the process is being spawned it answers as elsewhere
  (True), so Recover, archive and the other checks still refuse.
- The watchdog (`reap_abandoned_tasks`) skips a claimed task when the durable
  store is on.
- The 409 texts of `refuse_while_fixing`, `hold_worktree`, archive and
  correction name spec writing. The correction text keeps "waits in the build
  queue", which TFactory matches to retry.

## Alternatives rejected

- A job row through `admit`: counts against the cap and reads as a build.
- A new claim kind or column to tell spec from fixer: needs more code for one
  word in a message.
- `FixerClaim.follow` on a waiter task: it cancels after two hours and releases
  too late for the build that follows.

## Risks

- A missed release keeps the task busy until the server restarts. Every
  spawned process has a monitor, which releases when it ends.
- A restart while a spec is written leaves the claim in the store: also with one
  replica, Start, Recover, merge, discard and delete answer 409 for up to 120 s.
- A store that cannot be read now refuses spec creation (create-and-run answers
  500). Start already refused it with 409. Create-and-run has written the spec
  folder by then and leaves it, as for any failed start, so a retry makes a
  second task.
- A spec Job outlives a restarted server; its claim then expires while the Job
  runs, and another replica can start a second spec run or mark the task failed.
  No replica re-attaches to it today either. Not fixed here; the CHANGELOG says
  so.
- Stop on another replica still answers 404 and changes nothing.
- A replica still on the old release takes no claim during a rolling update.

## Verification

- O1, O2: `tests/test_spec_creation_claim.py`, two services on one SQLite store,
  including the real Start route, the spawn window, failed and cancelled
  starts, a monitor that raises or gives up, a cancelled monitor, an old monitor, Recover, the stale spec restart, and the build
  and the delegation after the spec through the real `monitor_process`. Expiry
  after a dead server: `tests/test_one_fixer_per_task.py`.
- O3: same file, `test_the_writing_replica_behaves_as_before`, and the existing
  suite.
- O4: `test_leaves_a_task_another_replica_holds`.
