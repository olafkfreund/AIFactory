---
status: approved
issue: 2447
author: olafkfreund
---

# Intent: approve a content-scan hold on the task page

## Problem

A task that the content scan holds has no approve button in the web UI. The
approval section is shown only for `reviewReason: plan_review`
(`TaskDetailModal.tsx`, `MissionControl.tsx`). The page does not say what the
scan found.

The issue says the approve-plan route works. That is only partly true. With the
`kubejob` backend the control state says `injection_scan`, and `approve-plan`
answers 409 `task is not awaiting plan review`. A person must press **Recover**
first. In subprocess mode the control state does not name the scan, so the task
page can show a plain "Plan Review Required" and approve a warning nobody read.
A subprocess build the scan stops can also be recorded as `completed`, which
cannot be approved at all.

## Proposed outcome

- **O1.** The task page of a held task lists what the scan found, as plain text,
  before the approve button, whatever the pause reason says.
- **O2.** A held task in plan review or paused for the scan is approved with one
  press on that page.
- **O3.** The press approves only the warning that was shown. A changed warning
  is refused, and the button stays off until the scan result has been read.

## Affected users and systems

People who review tasks on the AIFactory board. The web server and the frontend.

## Constraints

- The hold from #2435 must not get weaker. A board move, **Recover** or an API
  call that works today with 409 keeps answering 409.
- Nothing in this change lifts a scan hold. Only an approval of the shown
  warning does, or a later clean scan, as today. Decided by the manager on the
  owner's pre-approval of 2026-12-23.
- Scan text is untrusted. It is never rendered as HTML or Markdown.
- No new dependency, setting, table or service.
- The Stop button (#2448) and the merge panel (#2449) are not touched.

## Open questions

None. Settled by the manager, see the spec.
