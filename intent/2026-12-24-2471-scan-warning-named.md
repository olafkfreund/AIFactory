---
status: approved
issue: 2471
author: olafkfreund
---

# Intent: approve-plan does not count a content-scan warning nobody was shown

Decided by the manager on the owner's pre-approval of 2026-12-23. This covers
every point below.

## Problem

A task can wait for plan review and also hold a content-scan warning.
`approve-plan` checks `scan_digest` only when the caller sends it. Without it
the request answers 200 and stores the current warning as approved
(`planApprovedScan`). Reproduced.

## Proposed outcome

Only the "done when" of #2471.

- **O1.** `approve-plan` without `scan_digest` answers 409 while an unapproved warning exists, and records nothing.
- **O2.** The stored digest is the one that was checked, on the queued path and on the restart path.
- **O3.** The task page sends the digest of the warning it shows. It does today; a test proves it.
- **O4.** A task without a warning is approved as before.
- **O5.** An MCP approve tool gets a 409 text that says a person must approve on the task page.

## Affected users and systems

Portal users, API callers, MCP callers (stdio and remote).

## Constraints

- Use the rule `scan_held` of #2435 and #2447. No second rule.
- No new dependency, setting, table or service.
- Unattended runs behave as before.

## Not covered

These reverse or extend decisions of #2435 and change unattended runs, so the
owner decides them. Each was reproduced on the fixed code.

- Automatic approvals (`auto`, `auto-simple`, `trusted-plan:*`) release a
  warning. The task is not held, the Job pause check says so too, the coder's
  gate passes, and `approve-plan` without a digest answers 200. Web tasks are
  auto-approved unless "require review before coding" is set.
- An approval given before the first scan releases a later warning in the
  coder's gate. The web still holds merge, pull request and dispatch.
- An earlier approval that named no warning stays valid. No hold on the web, and
  the coder's gate passes.

## Open questions

None for this scope.
