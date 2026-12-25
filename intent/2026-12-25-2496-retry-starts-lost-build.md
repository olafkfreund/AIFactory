---
status: approved
issue: 2496
author: olafkfreund
---

# Intent: a retried from-issue starts a build that never started

## Problem

`POST /api/tasks/from-issue` writes the spec and then starts the build. When the
start fails (for example 503, build backend unavailable), the spec stays. A
retry for the same issue answers `success` with `deduplicated: true` and starts
nothing. The intake poller treats the 503 as transient, retries, gets that
success and labels the issue `factory:queued`. Its self-heal counts the spec
folder as a build, so it never re-queues the issue.

Confirmed by test on `origin/dev` (d0d1580c): the new tests fail on that code.

## Proposed outcome

- **O1.** A retry for an issue whose build never started starts it, once, with
  the stored agent, tier and base branch.
- **O2.** A retry never starts a second build for one that ran, runs, waits in
  the queue, was stopped, or waits for plan approval.
- **O3.** Two deliveries of one issue at the same time (first or retried), on one
  or two replicas, start one build.
- **O4.** When the job store or the card's control record cannot be read,
  nothing starts and the caller gets an error.
- **O5.** The poller does not treat a spec whose build never started as a build.

## Affected users and systems

AIFactory web server: the from-issue route and the intake poller. People who
label GitHub issues for the Factory.

## Constraints

No new table, setting, service or dependency. Proof of a start comes from
records that exist today. Keep clear of `stop_task` (#2494) and
`start_spec_creation` (#2495).

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- Issues already stuck as `factory:queued` are started by the existing poller
  self-heal on the first poll after the release (their claim is older than the
  grace). This spends one build per stuck open issue that the poller routed
  (low or medium tier, with a processed row). To stop one, close it or remove
  its tier label before the release.
- A start that failed and left a record on the card (a queued build whose start
  failed shows `human_review`) is not retried. A person presses Start.
- Out of scope: the poller still labels such a card `factory:queued`, because
  the retry answers `deduplicated`. The same holds for a stopped or failed
  build. A follow-up issue should let the dedup answer say that nothing runs.
