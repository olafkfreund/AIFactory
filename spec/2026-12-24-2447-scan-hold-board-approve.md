---
status: approved
issue: 2447
intent: intent/2026-12-24-2447-scan-hold-board-approve.md
---

# Spec: approve a content-scan hold on the task page

Decided by the manager on the owner's pre-approval of 2026-12-23. This covers
every point below.

The first rule: nothing in this change lifts a scan hold. Only an approval of
the shown warning does, or a later clean scan, as today.

## Design

Read side:

- `question_guards.scan_warning(spec_dir, control)` returns `None` when
  `scan_held` is false. Else `{"findings": [{"pattern", "file"}], "digest"}`.
  The verdict file is read once, so the list and the digest are of the same
  bytes. The digest is the one `task_control.approval_digest` computes.
- An unreadable or wrongly shaped verdict gives `findings: []` and
  `digest: null`, so Approve stays off. Wrongly shaped: not JSON, no `matched`,
  `matched` empty or not a list of objects, or a `pattern` or `file` that is
  not a string. The scanner writes none of these; a crashed scan writes a
  `scanner_error` finding.
- `GET /api/tasks/{task_id}` adds `scanHold` with that value. It is `null`
  also when the control state is unreadable. The task list does not change.

Approve side:

- `ApprovePlanRequest` gets an optional `scan_digest`.
- When it is sent, it must equal the digest of the verdict file on disk and
  must not be the `missing` marker, else 409. Only then is the control reason
  `injection_scan` accepted, beside none and `plan_review`.
- When it is not sent, nothing changes: `injection_scan` still answers 409
  (the #2262 test stays). `needs_input` and the other reasons still answer 409.
- The check runs again right before the approval is written, as today.

Subprocess mode:

- A build the gate stops exits 0 and may leave no `review_state.json` and no
  plan with phases. `process_monitor` recorded that as `completed`, which
  `approve-plan` refuses and the board has no button for.
- The monitor now handles a task with `scan_held` in the same branch as
  `needs_input`. It writes `task_control.json` itself, `human_review` /
  `injection_scan`, with or without a plan file. It announces no completed
  phase, starts no continuation, and the durable row ends as `review`.
- The reason is `injection_scan`, not `plan_review`. A `plan_review` write drops
  the approval record (`planApprovedScan`). An older valid `review_state.json`
  would then cover a warning nobody saw. This is what `kubejob` writes too.
- So approve-plan without `scan_digest` answers 409 for such a task. Over the
  MCP tool, which cannot send it, use **Recover** first.
- A task a person stopped is not parked.

Frontend:

- `PlanReviewSection.tsx` is the one approval section. It reads
  `GET /tasks/{id}` itself and decides whether to show. `TaskDetailModal.tsx`
  and `MissionControl.tsx` render it for every task, so no page can forget to
  pass the hold.
- A held task shows the section in any status, with the findings as React text
  nodes. The approve call sends `scan_digest`.
- With no hold shown, the press reads the task again first. A warning written
  since is shown and nothing is posted. A refused approval also reads again.
- Approve is off while the result is unread, when the read failed (with a
  **Retry** button), when the verdict is unreadable, and for a reason the server
  refuses (for example `completed`). For the last the text says to recover
  through the API or MCP: the board has no Recover button there.

The hook reads the task itself because the task list in the browser can be older
than a pause that a status event just announced.

## Alternatives rejected

- Park as `plan_review`: the write drops the approval record and can lift the
  hold.
- Park through `_update_plan_status`: it writes no control state when the plan
  file is missing or has no phases.
- UI calls **Recover**, then approve-plan: two state changes for one press,
  **Recover** resets the status, and nothing binds the approval to the shown
  warning.
- Let `approve-plan` accept `injection_scan` without a digest: an approval of a
  warning nobody saw.
- Require the digest on every approval of a held task: breaks the API and MCP
  approval that #2435 documents.
- Put `scanHold` on the task list payload: reads the verdict of every task on
  each list, and is stale after a status event.
- Show the matched text: the verdict does not store it.

## Risks

- A member can now approve a `kubejob` scan pause in one call. It needs the
  digest of the current warning, which proves it was read from the server.
  The same member can already do it with **Recover** and approve-plan.
- The findings are pattern and file names only. The person must open the files.
- The digest binds the warning. `spec.md` is bound at the moment of approval, as
  today.
- An approval over the API without `scan_digest` in `plan_review` stays
  unbound to what the caller saw, as today.
- A verdict written between the read before the press and the server's check is
  approved unseen when the page showed no hold and the pause is `plan_review`.
  Closing that needs the server to require the digest, rejected above.
- A task parked as `completed` or `errors` before this change still needs the
  recover API or MCP tool.

- Not changed here: any other `plan_review` write still drops the approval
  record, so an older valid `review_state.json` can cover a new warning there.
  Found while checking the review; it needs its own issue.

## Verification

- O1: `test_scan_hold_board.py` and `PlanReviewSection.scan.test.tsx`
  (findings shown as text, also without a pause reason).
- O2: both files: approve with the shown digest releases the hold.
- O3: both files: a changed or absent digest answers 409, no approval is
  recorded, the button is off while unread; a warning written or changed
  since the read is shown, not approved.
- Subprocess exit: `test_scan_hold_board.py` drives the monitor with a full,
  a missing and an empty plan, then approves.
- Older approval: after parking, the task is still held, `scanHold` is there,
  delegation and merge refuse, and only the new digest approves.
