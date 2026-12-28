---
status: approved
issue: 2579
intent: intent/2026-12-28-2579-paused-correction.md
---

# Spec: a paused task starts no correction and gets no push (#2579)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

- Order in the route: duplicate receipt, then the pause, then anything that
  writes or reserves. The route passes `check_pause` to `apply_correction`,
  which calls it unless the hand-back's receipt exists, before the reservation.
  An accepted hand-back still answers `duplicate` and replays a pending report.
- The check is `require_unpaused(spec_dir, retry_rejected=True)`: only the
  rejected approval itself is let through (apply-correction is its retry); a
  content-scan hold still refuses. The answer is the existing
  `409 task is paused: <reason>`, without the words TFactory retries on.
- `publish_correction` asks `_paused` before anything that needs the network,
  and again right before the push.
- One helper, `_hold_paused`, keeps a paused task's fix under
  `refs/aifactory/failed-fix/<task>/` and writes one task log line. With the
  commit from before the fixer it uses `_set_aside` (#2515), which also takes
  the fix off the task branch. A Job's clone has no such branch to restore: its
  HEAD is fetched into the project repository.
- A person's correction is held the same way: in-pod after the fixer (also a
  failed or refused one), in `_apply_in_tree` for a Job, and in
  `land_correction(keep_from=...)` for a pause set while landing.
- Returning False already releases the hand-back reservation, and a Job records
  `failed`.

## Alternatives rejected

- Leave the commit on the task branch: the next push of that branch carries it,
  and the manager asked for the handling of a failed fix.
- Check the pause in each caller: two copies, and a pause between the check and
  the push slips through.
- Record the message as `reviewDetail`: the portal does not show it for a pause
  reason, and writing it would touch the pause itself.

## Risks

- A pause set between the last check and the end of the push is not seen.
- After the pause is lifted nothing is published by itself: a person takes the
  kept ref, or the correction is sent again and the fixer is paid again.
- Holding moves everything uncommitted in the task worktree to the kept ref,
  also a person's own edits (staged or not), as for a failed hand-back. A
  person's Job correction used to leave those in the tree.
- If a Job's fix cannot be fetched from the clone, it is lost with the clone;
  the task log says it was not kept. If the fix cannot be taken off the branch,
  the log says the same and it may still be on the branch.
- A push that already happened is still reported to TFactory on a later round.
- The route's in-memory fixer claim is taken before the pause is asked and
  released when the request is refused.
- The PR watcher's own fixer is not changed; it has its own pause handling.

## Verification

All in tests/test_paused_correction.py, with real git and a bare remote:

- O1: the route refuses a hand-back and another correction of a paused task,
  and a rejected approval that also has a scan hold.
- O2: a pause set by the fixer: no push, no report, kept ref, branch as before,
  log line; for a hand-back and for a person's correction, in-pod and Job.
- O3: `publish_correction` on a clone: no push, the ref is in the project, log
  line, also with an unreachable origin.
- O4: without a pause the fix is published; a preview, a rejected approval and a
  redelivered hand-back are not refused.
