---
status: approved
issue: 2579
author: olafkfreund
---

# Intent: a paused task starts no correction and gets no push (#2579)

## Problem

The claim is true, confirmed in the code.

- `apply-correction` asks for the pause only for a person's note
  (`_require_correction_target`). A TFactory hand-back, or any other correction,
  starts a paid fixer on a paused task.
- `publish_correction` never looks at the pause, so a pause set while the fixer
  works is ignored: the fix is pushed and TFactory is told. Both the in-pod
  fixer and the Kubernetes Job end there.

## Proposed outcome

- **O1.** A confirmed correction of a paused task answers 409 with the pause
  named. No fixer starts and nothing is written.
- **O2.** A task paused while a fixer works, for a hand-back or a person's
  correction, gets no push and TFactory is not told. The fix is kept off the
  task branch, the task log says where, and the correction can be sent again.
- **O3.** The same for a fix from a Job: it is kept in the project repository
  although the Job's clone is removed.
- **O4.** A preview, a task that is not paused, the retry after a rejected
  approval and a redelivery of an accepted hand-back behave as before.

## Affected users and systems

Everyone who uses corrections: TFactory's hand-back, the MCP tool and the
portal, with the in-pod fixer or a Job.

## Constraints

- No fixer work is lost, and no later push carries it by accident.
- The sender gets a refusal with a fixed text of ours.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23.
