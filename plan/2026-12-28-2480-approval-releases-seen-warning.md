---
status: approved
issue: 2480
spec: spec/2026-12-28-2480-approval-releases-seen-warning.md
tiers:
  1: "heavy - security, paused task: the rule that decides whether a flagged task is built; red line: no approval that named no warning may release one written after it"
  2: "standard - CLI display and approval of the warning, with tests"
  3: "light - one changelog entry and one paragraph of documentation"
reviewers:
  - agy (plan) # another provider reads the plan against the code
  - agy (diff) # another provider checks the diff against the plan
files:
  - apps/backend/review/state.py
  - apps/backend/review/reviewer.py
  - apps/backend/review/main.py
  - apps/backend/cli/qa_commands.py
  - apps/backend/cli/build_commands.py
  - apps/backend/runners/spec_runner.py
  - apps/backend/security/content_scan.py
  - apps/backend/agents/coder.py
  - apps/web-server/server/services/question_guards.py
  - apps/web-server/server/routes/execution.py
  - tests/test_scan_release_2480.py
  - apps/web-server/tests/test_scan_release_2480_web.py
  - apps/web-server/tests/test_scan_pause_delegation.py
  - apps/web-server/tests/test_scan_approval_kept.py
  - apps/web-server/tests/test_scan_pause_job_approve.py
  - docs/docs/concepts/delegation.md
  - CHANGELOG.md
  - intent/2026-12-28-2480-approval-releases-seen-warning.md
  - spec/2026-12-28-2480-approval-releases-seen-warning.md
  - plan/2026-12-28-2480-approval-releases-seen-warning.md
dependencies: []
---

# Plan: an approval releases only the content-scan warning a person saw (#2480)

## Why

`releases_scan` answers yes while `scan_seen` is empty: after every automatic
approval and every approval given before the first scan.

## Proposed outcome

As O1–O6 of the intent.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23. As in the
spec: `ReviewState.approve()` records a named warning, keeps an earlier release,
or records `"none"`; `""` is a record from before and is read as today.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 | `test_an_automatic_approval_leaves_the_warning_held` | pre-merge |
| O2 | `test_an_approval_before_the_scan_releases_nothing`, `test_a_named_warning_stays_released_after_an_automatic_approval`, `test_auto_simple_keeps_a_persons_release` | pre-merge |
| O3 | `test_a_record_from_before_is_read_as_today`, `test_renewing_a_stored_approval_keeps_its_release` | pre-merge |
| O4 | `test_an_unflagged_task_runs_as_before` | pre-merge |
| O5 | `test_the_cli_shows_the_warning_and_releases_it`, `test_the_cli_status_says_held` | pre-merge |
| O6 | `test_a_held_task_is_parked_not_restarted` | pre-merge |

## Steps

1. Tests first, then `approve()` and `auto-simple`.
   - Deps: none.
   - Traps: a later automatic approval must keep a named release; a record from
     before must not change meaning; `auto-simple` built a fresh state.
   - Skills: none.
2. `read_warning`, the CLI review and the coder's message.
   - Deps: 1.
   - Traps: approve the digest that was shown, not the file at approval time;
     "already approved" must not hide a held warning.
   - Skills: none.
3. `CHANGELOG.md` and `docs/docs/concepts/delegation.md`.
   - Deps: 2.
   - Traps: the changelog has more than one "### Fixed" heading.
   - Skills: none.

## Tests

- The two new files and every test file that names a changed module.
- `test_a_valid_review_approval_covers_the_hold` used an `auto-simple`
  approval; it now uses a named one. Two other tests relied on an unnamed
  approval releasing a warning; they now build a record stored before this change.

## Rollback

Revert the commit. Records with `scan_seen: "none"` are read by the old code as
releasing nothing: such a task stays held until approved on the task page.

## Deviations

- `apps/backend/review/__init__.py` also changes: it exports the two functions that `run.py --review-status` uses.

## Evidence

- 1 red: `pytest tests/test_scan_release_2480.py apps/web-server/tests/test_scan_release_2480_web.py` with the code of dev → root 12 failed, 4 passed; web 6 failed, 7 passed
- 1: `pytest apps/web-server/tests/test_scan_release_2480_web.py` → 13 passed
- 2 red: `pytest tests/test_scan_release_2480.py` with the code of dev → 12 failed, 4 passed
- 2: `pytest tests/test_scan_release_2480.py` → 16 passed
- 2: `pytest` over all root test files that name the review state, the status command or the scan → 705 passed, 1 xpassed
- 2: `pytest apps/web-server/tests` → 3065 passed, 1 skipped (before two type-only edits in the new test and the lint clean-up)
- 3: CHANGELOG.md
- 3: docs/docs/concepts/delegation.md
- O1: `pytest apps/web-server/tests/test_scan_release_2480_web.py` → 13 passed
- O2: `pytest apps/web-server/tests/test_scan_release_2480_web.py` → 13 passed
- O3: `pytest tests/test_scan_release_2480.py apps/web-server/tests/test_scan_release_2480_web.py` → 16 and 13 passed
- O4: `pytest apps/web-server/tests/test_scan_release_2480_web.py` → 13 passed
- O5: `pytest tests/test_scan_release_2480.py` → 16 passed
- O6: `pytest apps/web-server/tests/test_scan_release_2480_web.py` → 13 passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 The texts name a `review.py` that does not exist => fixed (apps/backend/agents/coder.py)
- agy-plan r1 F2 A rejected approval leaves its release behind => fixed (apps/backend/review/state.py)
- agy-plan r1 F3 `run.py --review-status` says ready for a held task => fixed (apps/backend/cli/qa_commands.py)
- agy-plan r1 F4 Nothing proves that the shown warning is the released one => fixed (tests/test_scan_release_2480.py)
- agy-diff r1: 0 findings
