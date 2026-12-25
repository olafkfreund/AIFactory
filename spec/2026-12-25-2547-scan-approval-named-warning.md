---
status: draft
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
   `releases_scan` is true. `_pause_confirmed` uses the same rule.
   The gate also puts the verdict in the plan (`injectionScan`), which is what a
   Job sends back. When a claimed `injection_scan` pause carries a flagged
   verdict with mode on, `_pause_confirmed` writes it to `injection_scan.json`
   and decides on its digest. So the page shows, and the person approves, what
   the Job's next gate compares. A claim can add a hold, never clear one.
5. In `_on_kubejob_build_done`, when no claimed pause is confirmed and the
   person did not stop the task, `scan_held` parks it as `injection_scan`.
   This is the rule `process_monitor` applies to in-server builds.

## Alternatives rejected

- Ask again for every approval without a record: that is #2480 option D.
- Only park on `scan_held` after the Job: the Job would still build under a
  finding nobody saw.
- Read the control record in the gate: a Job cannot reach it.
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
- While a Job's warning is shown, the control plane's own findings are not.
- A Job image older than this change sends no verdict and behaves as today.
- A Job that built and is then parked for a warning is rerun by the approval, as
  an in-server build is. It gets no completion event until that run ends.

## Verification

`apps/web-server/tests/test_scan_pause_job_approve.py`, with no live Job.
`test_a_new_warning_outranks_a_valid_review_approval` changes: it asserted that
the gate goes on.
