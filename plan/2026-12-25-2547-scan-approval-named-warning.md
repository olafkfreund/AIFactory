---
status: approved
issue: 2547
spec: spec/2026-12-25-2547-scan-approval-named-warning.md
tiers:
  1: "heavy - security: which approval lets the build's scan gate pass"
  2: "heavy - security: which warning is recorded as seen"
  3: "heavy - security: which Job claim is accepted"
  4: "heavy - security: a claim may add a hold, never clear one"
  5: "heavy - security and deployment: Kubernetes Job pause and completion"
  6: "light - tests and changelog"
reviewers:
  - agy (plan)   # a second look for a release path left open
  - agy (diff)   # the implementer's blind spots
files:
  - apps/backend/review/state.py
  - apps/backend/security/content_scan.py
  - apps/backend/agents/coder.py
  - apps/web-server/server/routes/plan_approval.py
  - apps/web-server/server/services/agent_kubejob.py
  - apps/web-server/server/services/question_guards.py
  - apps/web-server/tests/test_scan_pause_job_approve.py
  - apps/web-server/tests/test_scan_pause_delegation.py
  - CHANGELOG.md
---

# Plan

Start after #2536 is merged: both change `plan_approval.py`. Build on `dev` with
it; #2536's `named=` argument stays on both `record_plan_approval` calls.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a named approval releases that warning only | `test_scan_pause_job_approve.py`: `test_a_new_finding_after_the_approval_asks_again`, `test_an_approval_that_named_another_warning_does_not_hide_this_one` | pre-merge |
| O2 a Job that ends under a warning is parked and approvable | `test_scan_pause_job_approve.py`: `test_a_job_that_built_under_a_warning_is_parked`, `test_a_held_planning_only_job_is_parked` | pre-merge |
| O3 a Job's warning is shown and approved, and never clears one the control plane holds | `test_scan_pause_job_approve.py`: `test_a_job_scan_pause_is_shown_and_approved`, `test_the_approval_is_of_what_the_job_saw`, `test_a_new_finding_on_the_control_plane_is_not_cleared_by_a_replay` | pre-merge |

## Steps

1. `ReviewState`: add `scan_seen` (load, save), `releases_scan(digest)`, and
   `approve(..., scan_seen=None)`. `ScanResult`: add `to_json()` and `digest`;
   use `to_json()` at both writes. Coder gate: also require
   `releases_scan(result.digest)`. Check: new finding after approval pauses.
2. `approve-plan`: pass `scan_seen=request.scan_digest` at both `approve` calls.
   Check: the new digest approves, the old one answers 409.
3. `content_scan.py`: add `ScanResult.from_claim(data)`. It returns a result
   only for a flagged verdict, mode on, with a non-empty list of string pattern
   and file names and a string `content`, rebuilt in the scanner's key order.
4. Coder gate: put the verdict in the plan (`injectionScan`).
   `_pause_confirmed` takes it as `claimed`. It scans its own tree and restores
   an older verdict when clean. It writes the claim, and confirms the pause, only
   when all hold: the claim is well formed; it is not already released (valid
   review approval and `releases_scan`); `scan_held` is false; a fresh finding,
   if any, is not other than the named one. Otherwise it returns today's answer
   for its own scan, now with `releases_scan`. Before confirming, if
   `scan_held` is false (a recorded approval of this warning, stale review
   approval), call `clear_plan_approval`, so the page can show and approve it.
   An older approved warning replayed after a newer one is asked about again.
   In `question_guards.scan_held`, the review approval releases a warning only
   when `releases_scan` is also true.
5. `agent_kubejob.py`: add `_kubejob_scan_hold` (`scan_held` on the task's
   spec dir). In `_on_kubejob_build_done` call it when no pause is confirmed,
   before `if planned is not None`. No stop check: a stopped Job's row is
   `failed` and this handler does not run.
6. Add the test file, change the one assertion in
   `test_scan_pause_delegation.py`, add the CHANGELOG line.

Checks, all in `test_scan_pause_job_approve.py`:

- After a named approval a new finding stops the gate and the Job pause check;
  the old digest answers 409, the new one 200.
- A replayed or altered claim does not clear or replace a control-plane warning.
  The claim tests write the claim into `implementation_plan.json`, as a fetched
  plan does.
- A recorded warning with a stale review approval, or an approval that named
  another warning, is shown and approve-plan answers 200.
- A malformed claim changes nothing; a reordered one hashes as the gate does.
- Different trees: the control plane's warning, then the Job's; the next Job
  builds.
- A held Job, also a planning-only one, is parked and approvable, with no
  completion.
- A queued task's approval records `scan_seen`.

## Tests

    pytest apps/web-server/tests/test_scan_pause_job_approve.py \
      apps/web-server/tests/test_scan_pause_delegation.py -o asyncio_mode=auto

In `apps/frontend-web` (no page change, proves the control exists):

    npx vitest run PlanReviewSection

No live Kubernetes Job is run.

## Risks

- #2480 stays open and marks the border: an approval that named nothing (before
  the first scan, automatic ones) releases any warning at the gate, so the model
  can run on it; a finished Job is then parked only when the web holds it. The
  auto-simple approval starts a new record that drops `scan_seen`.
- A command-line approval cannot name a warning; a new one is approved on the page.
- An in-pod agent can hold its own task with a false verdict, and can already
  write `review_state.json` (#1932).
- Trees with different findings cost two approvals. So does a `spec.md` changed
  after an approval: the older warning is asked about before the Job's.
- A verdict the control plane cannot read is kept; that task can be refused, not
  approved, until a readable scan replaces it (as today).
- A Job parked after building is rerun by the approval; no completion until then.
- An older Job image sends no verdict and behaves as today.

## Rollback

Revert the commit. An extra `scan_seen` key in `review_state.json` is ignored.

## Deviations

None.

## Evidence

- 1 red: `pytest apps/web-server/tests/test_scan_pause_job_approve.py` with dev's code → 15 failed, 3 passed
- 2 red: `pytest apps/web-server/tests/test_scan_pause_job_approve.py` with dev's code → 15 failed, 3 passed
- 3 red: `pytest apps/web-server/tests/test_scan_pause_job_approve.py` with dev's code → 15 failed, 3 passed
- 4 red: `pytest apps/web-server/tests/test_scan_pause_job_approve.py` with dev's code → 15 failed, 3 passed
- 5 red: `pytest apps/web-server/tests/test_scan_pause_job_approve.py` with dev's code → 15 failed, 3 passed
- 1: `pytest apps/web-server/tests/test_scan_pause_job_approve.py apps/web-server/tests/test_scan_pause_delegation.py` → 48 passed
- 2: `pytest apps/web-server/tests/test_scan_pause_job_approve.py` → 18 passed
- 3: `pytest apps/web-server/tests/test_scan_pause_job_approve.py` → 18 passed
- 4: `pytest` over 2279 tests of scan, Jobs and approval in tests → passed
- 5: `pytest` over the scan, Job and approval tests in apps/web-server → 1462 passed, 1 skipped
- 6: `aifg (ruff and mypy ratchets)` → 0 regressed
- O1: `pytest apps/web-server/tests/test_scan_pause_job_approve.py` → passed
- O2: `pytest apps/web-server/tests/test_scan_pause_job_approve.py` → passed
- O3: `pytest apps/web-server/tests/test_scan_pause_job_approve.py` → passed

## Review triage

- agy-plan r1: 6 findings
- agy-plan r1 F1 [blocker] a Job claim can clear a newer control-plane warning by replaying an approved one => fixed (apps/web-server/server/services/agent_kubejob.py `_pause_confirmed`: the claim is written only when not already approved and the control plane holds no warning; apps/web-server/tests/test_scan_pause_job_approve.py::test_a_new_finding_on_the_control_plane_is_not_cleared_by_a_replay)
- agy-plan r1 F2 [blocker] a malformed or non-canonical claim makes a build unapprovable or looping => fixed (apps/backend/security/content_scan.py `ScanResult.from_claim`; tests test_a_malformed_claim_neither_clears_nor_wedges and test_a_claim_is_rewritten_as_the_gate_writes_it. An extra key in the claim also raised after the rescan and could clear the old warning; this is closed too)
- agy-plan r1 F3 the `_task_stopped` guard does nothing for Kubernetes Jobs => fixed (apps/web-server/server/services/agent_kubejob.py `_on_kubejob_build_done`: guard removed; a stopped Job's row is failed, so the handler does not run)
- agy-plan r1 F4 hold check placement against the planning-only finish is unspecified => fixed (plan/2026-12-25-2547-scan-approval-named-warning.md step 5; the code was already ordered correctly; test_a_held_planning_only_job_is_parked added)
- agy-plan r1 F5 missing tests for a later finding, replayed or malformed claims and the queued approve path => fixed (apps/web-server/tests/test_scan_pause_job_approve.py, including test_a_queued_tasks_approval_records_the_warning)
- agy-plan r1 F6 a pre-scan or auto approval still releases a new finding at the coder gate => deferred: #2480 (already open, owner's decision) must say whether an approval that named no warning may release a finding at the coder gate, because today the model can run on text nobody saw and a finished Job is only parked afterwards. The plan and spec state this border
- agy-diff r1: 2 findings
- agy-diff r1 F1 two cases of the first test pass on the old code => rejected: they guard behaviour that must stay; the claim path has its own tests that fail there, as the review says
- agy-diff r1 F2 a malformed claim beside a finding of the control plane is not covered => fixed (apps/web-server/tests/test_scan_pause_job_approve.py::test_a_malformed_claim_neither_clears_nor_wedges)
