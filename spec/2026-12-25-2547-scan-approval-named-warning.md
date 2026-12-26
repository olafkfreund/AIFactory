---
status: approved
issue: 2547
intent: intent/2026-12-25-2547-scan-approval-named-warning.md
---

# Design

1. `ReviewState.scan_seen`: the `scan_digest` a person sent to approve-plan.
   An approval that sends none keeps the recorded value. It travels to a Job in
   `review_state.json` with the spec folder.
2. `releases_scan(digest)` is true when `scan_seen` is empty or equal.
3. `ScanResult.digest` hashes the verdict file's text, so it is the same value
   the task page sends back.
4. The coder's gate goes on only if the review approval is valid and
   `releases_scan` is true. `_pause_confirmed` uses the same rule, and so does
   `scan_held` where no recorded approval decides, so a warning the gate blocks
   is always shown.
   The gate also puts the verdict in the plan (`injectionScan`), which is what a
   Job sends back. `ScanResult.from_claim` accepts it only when it is flagged,
   mode on, with a non-empty list of pattern and file names, and rebuilds it in
   the scanner's key order. So the digest shown is the one the next gate
   computes, and a claim that nobody could approve is ignored.
5. `_pause_confirmed` scans the control plane's tree first and restores an older
   verdict when the scan is clean. It writes the claim to `injection_scan.json`
   only when the claim is not already approved and the control plane holds no
   warning: `scan_held` is false for the file, and a fresh finding is not other
   than the one a person named. So a claim can add a hold. It never clears or
   replaces one. Only the last named warning counts as released: replaying it
   changes nothing, while an older approved one is asked about again.
   A confirmed pause must be approvable. The review approval can be stale (the
   pushed plan changed) while the control record still approves this warning, so
   `scan_held` is false and the page would show no control. The record is then
   dropped. This only adds a hold.
6. When the two trees have different findings, the control plane's is approved
   first. The Job's gate then pauses once more and its own is approved.
7. In `_on_kubejob_build_done`, when no claimed pause is confirmed, `scan_held`
   parks the task as `injection_scan`, before the planning-only finish. This is
   the rule `process_monitor` applies to in-server builds. A stopped Job needs no
   check: its row is `failed`, so this handler does not run for it.

## Alternatives rejected

- Ask again for every approval without a record: that is #2480 option D.
- Only park on `scan_held` after the Job: the Job would still build under a
  finding nobody saw.
- Read the control record in the gate: a Job cannot reach it.
- Write the claim over the control plane's finding: a Job could clear a warning
  nobody saw by replaying an approved one.
- Confirm on the control plane's own digest only: when the trees differ the
  approval never reaches the Job's gate, and the unbuilt Job is completed.
- Fail or park that case without an approvable warning: a dead end.
- Push `injection_scan.json` as its own artifact: more code than one plan key.

## Risks and limits

- `review_state.json` can be written by an in-pod agent. The review approval it
  holds already could be (#1932).
- `ReviewState().approve` for a simple task starts a new record, so it drops
  `scan_seen`. That approval is #2480 case 1.
- A command-line approval cannot name a warning. After a web approval of one
  warning, a new one is approved on the task page.
- An in-pod agent can write a false `injectionScan` and hold its own task. It
  releases nothing: the approval is bound to the digest shown, and the next gate
  compares its own.
- Trees with different findings cost two approvals.
- Where the border with #2480 is: an approval that named no warning (before the
  first scan, `auto-simple`, automatic ones) still releases any warning at the
  coder's gate, so the model can run on text nobody saw. This change only parks
  the finished Job when the web holds it. Changing the gate is the owner's
  decision.
- A Job image older than this change sends no verdict and behaves as today.
- A Job that built and is then parked for a warning is rerun by the approval, as
  an in-server build is. It gets no completion event until that run ends.

## Verification

`apps/web-server/tests/test_scan_pause_job_approve.py`, with no live Job.
`test_a_new_warning_outranks_a_valid_review_approval` changes: it asserted that
the gate goes on.
