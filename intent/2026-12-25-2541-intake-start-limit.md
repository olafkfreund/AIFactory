---
status: approved
issue: 2541
author: olafkfreund
---

# Intent: the intake poller starts a limited number of runs, none twice (#2541)

## Problem

Checked on `origin/dev` with #2538 applied. The claim is true.

- One intake pass (every `AIFACTORY_INTAKE_INTERVAL_S`, 30 s) dispatches every
  `factory:<tier>` issue without `factory:queued` that it lists: up to 100 per
  watched repo, newest first. Low and medium go to `from-issue`, which starts a
  build. Hard goes to PFactory planning. Both are paid. A test with ten issues
  dispatches all ten in one pass.
- It takes no lock that Auto-Fix takes.
- Both can start one issue, even without overlapping. `from-issue` finds a
  build only by `provenance.issue_number`, and Auto-Fix's spec records the
  number under `issue.number`. So intake builds it again.
- A hard issue leaves no spec here while PFactory plans it, so Auto-Fix sees it
  as new and builds it too.
- `from-issue` holds a claim per issue; Auto-Fix does not take it.

## Proposed outcome

- **O1.** One intake pass starts at most 3 issues per project by default, oldest
  first; the existing setting changes the number.
- **O2.** The others wait for later passes, and the pass counts say how many.
- **O3.** An intake pass and an Auto-Fix round of one project never run at once.
- **O4.** No issue is started by both, in either order or at once.

## Affected users and systems

AIFactory web server. Projects watched by the intake poller, and Auto-Fix.

## Constraints

Builds on #2538, which merges first. Reuse its setting, lock and order. No new
dependency, setting, table or service.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- One setting for both: `APP_AUTO_FIX_MAX_STARTS_PER_ROUND`. Each side counts
  its own rounds.
- The limit is per pass and per project, not a rate or a concurrency cap.
- While intake watches the repo Auto-Fix lists, the issues there with a tier
  label are intake's.
- An imported card that nothing started, and a failed Auto-Fix start, are not
  builds: intake still builds the issue.
- A manual Start on one issue stays allowed.
