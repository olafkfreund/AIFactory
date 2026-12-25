---
status: approved
issue: 2536
spec: spec/2026-12-25-2536-plan-review-keeps-scan.md
tiers:
  1: "heavy - security: which content-scan result counts as approved"
  2: "light - a comment, one guide sentence and the changelog"
reviewers:
  - agy (plan)   # a second look for a path where the kept record releases too much
  - agy (diff)   # the implementer's blind spots
files:
  - apps/web-server/server/services/task_control.py
  - apps/web-server/server/services/question_guards.py
  - apps/web-server/server/routes/plan_approval.py
  - apps/web-server/server/services/process_monitor.py     # comment only
  - apps/web-server/tests/test_scan_approval_kept.py       # new
  - apps/web-server/tests/test_scan_pause_delegation.py
  - docs/docs/concepts/delegation.md
  - CHANGELOG.md
  - intent/2026-12-25-2536-plan-review-keeps-scan.md
  - spec/2026-12-25-2536-plan-review-keeps-scan.md
  - plan/2026-12-25-2536-plan-review-keeps-scan.md
dependencies: []
---

# Plan: a plan sent back for review keeps which scan result was approved

Decided by the manager on the owner's pre-approval of 2026-12-23. This covers
every decision below.

Today `write_control(review_reason="plan_review")` removes the approved hashes
of `spec.md` and of the scan result. `question_guards.scan_held` then trusts
`review_state.json`, which does not hash the scan. So a changed warning can be
released by an old approval, and an unchanged one is asked about twice.

A tried fix exists: `aif2536.patch` (it includes the new test file). The steps
below describe it in full.

## Decisions

- Only `planApproved`, `planApprovedBy`, `planApprovedAt` are removed on
  `plan_review`. `planApprovedSpec` and `planApprovedScan` stay.
- A sent-back record (no `planApproved`) releases only a plan approval at the
  `plan_review` pause, and only the scan result a person named
  (`planScanNamed`) and whose verdict carries `content` (not a scanner crash). It
  holds on any hash mismatch. Otherwise `scan_held`
  decides as without it, so the monitor, Start and merge are never looser than
  today.
- Reject still removes every key in `_PLAN_APPROVAL_KEYS`, now with
  `planScanNamed`.
- `review_state.json` and the coder's scan gate do not change.
- #2480 stays open. Nothing here decides which approvals may release a warning.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A named warning, unchanged, is not asked about again at the new plan approval | `test_scan_approval_kept.py` | pre-merge |
| O2 A changed spec or scan result needs a new approval | `test_scan_approval_kept.py`, `test_scan_pause_delegation.py` | pre-merge |
| O3 The plan approval is still removed | `test_scan_approval_kept.py` | pre-merge |

## Steps

Run tests from the repo root, with a temporary `HOME`, and pass
`-o asyncio_mode=auto` (as `.github/workflows/ci.yml` does). Without it the
async tests fail. `require_unpaused` also raises while the reason is
`plan_review`, so a test of the scan hold must clear the reason first.

1. Keep the scan record. First add
   `apps/web-server/tests/test_scan_approval_kept.py` (in
   the patch). It uses the helpers of `test_scan_hold_board.py`:
   - after a send-back, `planApproved`, `planApprovedBy`, `planApprovedAt` are
     gone;
   - named approval, send-back, new plan: `scanHold` is null and `approve-plan`
     without a digest answers 200, twice in a row;
   - verdict or `spec.md` changed: held, 409;
   - approval that named nothing over an automatic review approval, send-back,
     new plan: findings shown, 409;
   - named approval, send-back, new plan, build exits 0 (reason cleared, and
     still `plan_review`): parked, not completed, approvable with the digest;
   - named scanner crash, send-back, new plan: asked again, 409;
   - `clear_plan_approval` (reject, a changed plan) also removes `planScanNamed`;
   - send-back through the monitor's review-gate exit: `plan_review`, plan
     approval gone, `scanHold` null, `approve-plan` 200.

   Fixtures that expect a release need `content` in the verdict.

   In `test_scan_pause_delegation.py`,
   `test_a_new_warning_outranks_a_valid_review_approval`: after the
   `plan_review` write and `clear_review_reason`, expect `require_unpaused` to
   raise, then call `_approve` and expect it to pass.

   Then:
   - `services/task_control.py`: `write_control` removes only the three plan
     keys on `plan_review`; `planScanNamed` joins `_PLAN_APPROVAL_KEYS`;
     `record_plan_approval` takes `named: bool = False` and stores it.
   - `services/question_guards.py`: `scan_held` takes
     `at_approval: bool = False` and follows spec design step 3; `scan_warning`
     passes `True`.
   - `routes/plan_approval.py`: `_require_plan_review` passes `at_approval=True`;
     both `record_plan_approval` calls pass
     `named=request.scan_digest is not None`.

   Check: `pytest apps/web-server/tests/test_scan_approval_kept.py
   apps/web-server/tests/test_scan_pause_delegation.py -o asyncio_mode=auto`.

2. Words.
   - `services/process_monitor.py`, the comment above `control = _control_or_none`
     (about line 506): `plan_review` now removes the plan approval, not the
     record that covers the warning. The reason stays `injection_scan`.
   - `docs/docs/concepts/delegation.md`, the content-scan paragraph: after "if
     either changes, approve again." say that a send-back keeps the record, the
     new plan approval does not ask again about an unchanged warning approved
     from its findings, a build still stops until that approval, and a run that ends
     before it, or a scanner crash, asks again.
   - `CHANGELOG.md`, `[Unreleased]`, `### Fixed`, first entry. It says tasks sent back before
     this release behave as before until approved again, and names the same two
     cases that ask again.

   Check: `git diff` shows only these; `ruff check` and `ruff format --check`
   pass on the changed Python files.

## Tests

On a copy of this branch with the patch:

- The four scan files (`test_scan_approval_kept.py`,
  `test_scan_pause_delegation.py`, `test_scan_approval_named.py`,
  `test_scan_hold_board.py`): 84 passed.
- Same, old server code: 4 failed, 80 passed.
- The new file against the first trial fix (record releases everywhere): 3
  failed, 4 passed (run before the last two tests were added).
- `pytest apps/web-server/tests -n 4 -o asyncio_mode=auto`: 2925 passed,
  1 skipped.
- The files in `tests/` that name `task_control`, `plan_review`,
  `question_guards`, `scan_held` and related names (31 files): 718 passed.
- `ruff check`, `ruff format --check` on the changed Python files: clean.

Not verified: a live run, and the docs site build.

## Rollback

Revert the merge commit. No data migration. A task sent back keeps
`planApprovedSpec`, `planApprovedScan` and maybe `planScanNamed` in
`task_control.json`. The old code ignores the last and lets the two hashes
release an unchanged result, so reject the plan of such a task if that matters.
Tasks sent back before this release have no record and behave as before.

## Deviations

- For the lint limit on returns, `scan_held` asks `_held_by_record` what the recorded
  approval says. The rules are the same.

## Evidence

- 1 red: `pytest apps/web-server/tests/test_scan_approval_kept.py apps/web-server/tests/test_scan_pause_delegation.py` with dev's code → 5 failed, 35 passed
- 1: `pytest apps/web-server/tests/test_scan_approval_kept.py apps/web-server/tests/test_scan_pause_delegation.py` → passed
- 1: `pytest apps/web-server/tests` → 2974 passed, 1 skipped
- 1: `pytest` over the 1153 related tests in tests/ → 1153 passed
- 1: `scripts/ratchet_lint.py` → 0 regressed
- 2: 73b72ac0
- O1: `pytest apps/web-server/tests/test_scan_approval_kept.py` → passed
- O2: `pytest apps/web-server/tests/test_scan_approval_kept.py apps/web-server/tests/test_scan_pause_delegation.py` → passed
- O3: `pytest apps/web-server/tests/test_scan_approval_kept.py` → passed

## Review triage

Three draft reviewers, all checked against the code:

- Fixed: an approval recorded unseen could release a later plan after a
  send-back.
- Fixed: a build stopped by its own gate after a replan was recorded as
  completed, and the page could not approve it.
- Fixed: the upgrade case is now stated.
- Fixed: a named scanner crash released a later, different crash after a
  send-back. The new test failed before the fix.
- Fixed: the texts now say when a person is asked again.
- Fixed: the monitor's send-back path now has a test.

- agy-plan r1: 1 finding
- agy-plan r1 F1 no test that a reject also removes planScanNamed => fixed (plan/2026-12-25-2536-plan-review-keeps-scan.md, step 1)
- agy-diff r1: 1 finding
- agy-diff r1 F1 the test of an approval that named nothing passes without the check it is for => fixed (apps/web-server/tests/test_scan_approval_kept.py)
