---
status: draft
issue: 2547
spec: spec/2026-12-25-2547-scan-approval-named-warning.md
tiers:
  1: "heavy - security: which approval lets the build's scan gate pass"
  2: "heavy - security: which warning is recorded as seen"
  3: "heavy - security and deployment: Kubernetes Job verdict, pause and completion"
  4: "light - tests and changelog"
reviewers:
  - agy (plan)   # a second look for a release path left open
  - agy (diff)   # the implementer's blind spots
files:
  - apps/backend/review/state.py
  - apps/backend/security/content_scan.py
  - apps/backend/agents/coder.py
  - apps/web-server/server/routes/plan_approval.py
  - apps/web-server/server/services/agent_kubejob.py
  - apps/web-server/tests/test_scan_pause_job_approve.py
  - apps/web-server/tests/test_scan_pause_delegation.py
  - CHANGELOG.md
---

# Plan

Start after #2536 is merged: both change `plan_approval.py`.

## Steps

1. `ReviewState`: add `scan_seen` (load, save), `releases_scan(digest)`, and
   `approve(..., scan_seen=None)`. `ScanResult`: add `to_json()` and `digest`;
   use `to_json()` at both writes. Coder gate: also require
   `releases_scan(result.digest)`. Check: new finding after approval pauses.
2. `approve-plan`: pass `scan_seen=request.scan_digest` at both `approve` calls.
   Check: the new digest approves, the old one answers 409.
3. `agent_kubejob.py`: `_pause_confirmed` uses `releases_scan`. Add
   `_kubejob_scan_hold` and call it when no pause is confirmed and the task was
   not stopped. Check: held Job is parked, approvable, no completion.
   The coder gate writes `plan["injectionScan"]`; `_pause_confirmed` takes it as
   `claimed` and, when it blocks, writes and decides on it. Check: with differing
   or clean control-plane trees, the approval reaches the next Job's gate.
4. Add the test file, change the one assertion in
   `test_scan_pause_delegation.py`, add the CHANGELOG line.

## Tests

    pytest apps/web-server/tests/test_scan_pause_job_approve.py \
      apps/web-server/tests/test_scan_pause_delegation.py -o asyncio_mode=auto

In `apps/frontend-web` (no page change, proves the control exists):

    npx vitest run PlanReviewSection

No live Kubernetes Job is run.

## Risks

- #2480 stays open: an approval that named nothing releases any warning, and the
  auto-simple approval starts a new record that drops `scan_seen`.
- A command-line approval cannot name a warning; a new one is approved on the page.
- An in-pod agent can hold its own task with a false verdict, and can already
  write `review_state.json` (#1932).
- While a Job's warning is shown, the control plane's own findings are not.
- A Job parked after building is rerun by the approval; no completion until then.
- An older Job image sends no verdict and behaves as today.

## Rollback

Revert the commit. An extra `scan_seen` key in `review_state.json` is ignored.
