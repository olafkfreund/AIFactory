---
status: approved
issue: 2480
intent: intent/2026-12-28-2480-approval-releases-seen-warning.md
---

# Spec: an approval releases only the content-scan warning a person saw (#2480)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

- The one shared rule stays `ReviewState.releases_scan(digest)`; the web hold,
  the coder's gate and the Job pause check already call it. What changes is what
  `ReviewState.approve()` records in the existing field `scan_seen`:
  1. the warning the caller named (a person);
  2. else what the record already named;
  3. else, when a still valid approval stored before this change is renewed, the
     verdict on disk (it was released, and stays so);
  4. else `"none"`, which matches no digest.
- `scan_seen == ""` (or no field) now only occurs in records written before this
  change, and is read as today. No new field, no upgrade step.
- No approval needs to be classed as automatic or human: only a person names a
  warning.
- The web's `planApprovedScan` record is written by approve-plan only, after it
  refused an unnamed uncovered warning (#2471). Unchanged.
- `auto-simple` loads the review state before approving, so it does not wipe a
  person's named release (the web would then show no hold while the gate holds).
- CLI: `run_review_checkpoint` shows a warning that is not released, does not
  answer "already approved" for it, and its Approve names it. `--auto-approve`
  names nothing. `python -m review.main`, also with `--status`, exits 1 while it is held.
- The reading of the findings moves from `scan_warning` to
  `content_scan.read_warning`, used by the web and the CLI.
- Portal (task page, findings and Approve) and MCP (the approve-plan 409 text)
  already say why and how. The coder's message now names the command too, and the other texts that named a file `review.py`,
  which does not exist, name it as well. `run.py --review-status` says held too.
- Rejecting or invalidating an approval ends its release of a warning.

## Alternatives rejected

- Classing `approved_by` as automatic: does not cover approvals given before the
  first scan, and a machine approval after a person's would lose the release.
- A new field beside `scan_seen`: it would carry the same value.
- D (revoke stored approvals): decided against on the issue.

## Risks

- Every flagged unattended run now waits, also on a false positive.
- A built task held this way needs Recover, then approval.
- A CLI approval does not lift a web hold that a portal approval of another scan
  result caused (as today).

## Verification

`tests/test_scan_release_2480.py` and
`apps/web-server/tests/test_scan_release_2480_web.py`.
