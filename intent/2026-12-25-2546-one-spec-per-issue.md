---
status: approved
issue: 2546
author: olafkfreund
---

# Intent: one issue gets one task (#2546)

## Problem

Checked with #2538 and #2542 applied. The claim is true. The new test file
fails on that code in 22 of 33 cases.

- Import looks only at the folder name (`NNN-gh<N>-`). It does not see a spec
  that from-issue, intake or `POST /api/tasks` wrote.
- From-issue and the intake poller read only `provenance.issue_number`. They do
  not see an imported card, an Auto-Fix spec or a `POST /api/tasks` spec.
- A manual Auto-Fix start looks only at the folder name.
- Auto-Fix's round reads more records but ignores the repository.

So one issue can get two tasks, and can be built and paid for twice.

## Proposed outcome

- **O1.** An issue that has a spec gets no second one, however each was made:
  import, from-issue, intake label, Auto-Fix round or manual start.
- **O2.** An imported card that nothing built is built in place by from-issue or
  the intake label.
- **O3.** Older specs are still found. A bad value or file hides no issue.
- **O4.** The same number in another repository or on another provider is not a
  match.
- **O5.** Building a card in place starts no second build and skips no plan
  review.

## Affected users and systems

AIFactory web server: GitHub import, from-issue, the intake poller, Auto-Fix.

## Constraints

Builds on #2538 and #2542, which merge first. No new dependency, setting, table
or service. #2541 changes the same from-issue lookup; keep the shared code small.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- One function reads every spec's records. All callers use it.
- An unbuilt imported card is built in place, with the request's tier. It keeps
  its title, description and extra markers. The tier sets the model and
  planning; a card that asks for plan review still waits for it.
- A card with a live or ended job row is not taken over or rewritten.
- An unbuilt `POST /api/tasks` spec is answered as existing and is not started.
- A spec with no recorded repository matches any repository.
