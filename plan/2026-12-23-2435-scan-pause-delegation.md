---
status: approved
issue: 2435
spec: spec/2026-12-23-2435-scan-pause-delegation.md
tiers:
  1: "heavy - security: the hold on content that may carry a prompt injection"
  2: "light - documentation"
reviewers:
  - agy (plan)   # a second look for a path that still posts, or a task that cannot be released
  - agy (diff)   # the implementer's blind spots
files:
  - apps/web-server/server/services/question_guards.py
  - apps/web-server/server/services/task_control.py
  - apps/web-server/server/services/delegation_runner.py
  - apps/web-server/server/services/merger.py
  - apps/web-server/server/services/agent_kubejob.py
  - apps/web-server/server/routes/pr.py
  - apps/backend/security/content_scan.py
  - apps/web-server/tests/test_scan_pause_delegation.py   # new, 27 tests
  - apps/web-server/tests/test_pause_copilot_guard.py
  - docs/docs/concepts/delegation.md
  - CHANGELOG.md
  - intent/2026-12-23-2435-scan-pause-delegation.md
  - spec/2026-12-23-2435-scan-pause-delegation.md
  - plan/2026-12-23-2435-scan-pause-delegation.md
dependencies: []
---

# Plan: a task held by the content scan is not delegated

Decided by the manager on the owner's pre-approval of 2026-12-23.

A content scan pause does not stop delegation. `paused_reason` lacks
`injection_scan`, and in subprocess mode the reason is only in the plan file,
from which the worktree sync removes it. The hold is read from the scan's own
`injection_scan.json` instead. The scan patterns, the coder's gate, the board
and **Recover** do not change.

An approval covers one spec and one warning: `approve-plan` stores the hash of
`spec.md` and of the verdict file. This is one mechanism for both modes.
Dropping the approval keys on an `injection_scan` pause would miss subprocess
mode, which never writes that reason to the control state.

`approve-plan` still refuses a control state of `injection_scan` (`kubejob`).
There the path is **Recover**, then approve-plan. The same order releases a task
flagged and built before this change.

With a packed `kubejob` Job a flagged verdict stays until a person approves.
Removing the flagged content releases nothing there. The web server does not
scan again to release: its tree can differ from the Job's tree, so a rescan
could clear a real warning. In subprocess mode the task's own next scan writes
the verdict, so a cleaned task is released.

Auto-Fix answers 409 for a held task.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A planning run that ends in a scan pause posts nothing and assigns no agent, also after the worktree sync | `test_a_planner_scan_pause_survives_the_sync_until_approval` | pre-merge |
| O2 A held task refuses delegation, merge, PR and dispatch, with or without a control reason | `test_scan_pause_delegation.py`, `test_pause_copilot_guard.py` | pre-merge |
| O3 After approval the plan is posted; an approval of other content or of an earlier warning is not enough | `test_an_approval_of_other_content_does_not_lift_the_hold`, `test_an_old_approval_does_not_release_a_new_warning`, `test_a_new_warning_outranks_a_valid_review_approval` | pre-merge |
| O4 A cleaned `kubejob` task stays held after its Job ends and is released by Recover then approve-plan; a cleaned subprocess task is released by its next scan | `test_a_cleaned_packed_task_stays_held_until_a_person_approves`, `test_the_next_scan_of_cleaned_content_lifts_the_hold` | pre-merge |

## Steps

1. The fix and its tests.
   - `question_guards.py`: add `REVIEW_PAUSE_REASONS = ("plan_review",
     "injection_scan", "needs_input")`; `paused_reason` accepts
     `(*REVIEW_PAUSE_REASONS, "approval_rejected")`. Add `scan_held`, in this
     order. Not held: `injection_scan.json` is missing, or readable and not
     `flagged` in mode `on`. Held: the digest of `spec.md` or of the verdict is
     `None`. If the control state has `planApprovedScan`: held unless both
     stored hashes match. Else held if `spec.md` is `missing`. Else held unless
     `ReviewState.is_approval_valid`. Add `held_reason`: `paused_reason`, else
     `injection_scan` when `scan_held`. `require_unpaused` uses `held_reason`.
   - `task_control.py`: `approval_digest(path)` returns the SHA-256 of the file
     read as UTF-8, `"missing"` when there is no file, and `None` on `OSError`
     or `UnicodeDecodeError`. `record_plan_approval` stores it for `spec.md`
     (`planApprovedSpec`) and `injection_scan.json` (`planApprovedScan`). Both
     join `_PLAN_APPROVAL_KEYS`.
   - `content_scan.py`: `run_scan_gate` hashes the bytes of each file that
     matched. A flagged verdict carries it as `content`; others are unchanged.
   - `delegation_runner.py`: `_require_not_paused(..., scan=True)` asks
     `paused_reason` and `scan_held` separately, so a resuming answer, which may
     pass `needs_input`, never hides a scan warning. The first call passes
     `scan=planned or _has_subtasks(spec_dir)`.
   - `merger.py`: both `paused_reason` calls become `held_reason`.
   - `routes/pr.py`: create uses `require_unpaused`.
   - `agent_kubejob.py`: delete `_REVIEW_PAUSE_REASONS` and use
     `question_guards.REVIEW_PAUSE_REASONS`. In `_pause_confirmed`, keep the old
     bytes of any existing verdict, unreadable ones included, when the web
     server's scan does not block.
   - Tests: the new `test_scan_pause_delegation.py`; add `injection_scan` to
     `PAUSES` in `test_pause_copilot_guard.py`.
   → verify by the first command under Tests.
   red: `HOME=$(mktemp -d) pytest apps/web-server/tests/test_scan_pause_delegation.py apps/web-server/tests/test_pause_copilot_guard.py -o asyncio_mode=auto -q`
   with the two test files on the old code: 28 failed, 23 passed.
   Deps: none
   Traps: run tests with a temporary HOME and `-o asyncio_mode=auto`
   Skills: none
2. `docs/docs/concepts/delegation.md`: one paragraph before "Provider
   differences" on the scan pause, what an approval covers, and how to release
   it in each mode. `CHANGELOG.md`: one line under `[Unreleased]` / `Fixed`
   → verify by reading the diff.
   Deps: 1
   Traps: none
   Skills: none

## Tests

- `HOME=$(mktemp -d) pytest apps/web-server/tests/test_scan_pause_delegation.py apps/web-server/tests/test_pause_copilot_guard.py -o asyncio_mode=auto -q`: 51 passed.
- `apps/backend/security/test_content_scan.py` and the web server suite in CI: no new failure.
- Mutation checks. Remove one guard, and at least one test of the two files must fail:
  - `question_guards.py`: the hold in `held_reason`; the missing-verdict exit;
    the mode `on` test; holding on an unreadable verdict; the spec `None` hold;
    the verdict `None` hold; the stored-approval-only rule; the spec part and
    the scan part of the match; the `missing` spec rule; `require_unpaused`;
    the reason list in `paused_reason`.
  - `task_control.py`: the `None` digest; `planApprovedScan` in
    `_PLAN_APPROVAL_KEYS`.
  - `content_scan.py`: the `content` hash.
  - `agent_kubejob.py`: keeping the old verdict.
  - `delegation_runner.py`: the scan hold while an answer resumes.
  - `delegation_runner.py`: the scan hold; skipping it before a planning run.
  - `merger.py`: the skip; the status sync. `pr.py`: `require_unpaused`.

## Rollback

Revert the commit. The extra control keys and the `content` field are ignored by
the old code. No data change.

## Deviations

- After the code review an empty verdict file is kept as well, with a test. The
  new test file therefore has 30 tests, not the 27 the frontmatter names.

## Evidence

- 1 red: `pytest tests/test_scan_pause_delegation.py tests/test_pause_copilot_guard.py` with the code of dev → 31 failed, 21 passed
- 1: 6bee619e74
- 1: `pytest tests/test_scan_pause_delegation.py tests/test_pause_copilot_guard.py` → 52 passed
- 1: `pytest` on the related test files of apps/web-server → 1567 passed, 1 skipped
- 1: `pytest` on the five root test files about content scans → 139 passed
- 2: docs/docs/concepts/delegation.md
- O1: `pytest tests/test_scan_pause_delegation.py` → passed, in the 52 above
- O2: `pytest tests/test_scan_pause_delegation.py tests/test_pause_copilot_guard.py` → 52 passed
- O3: `pytest tests/test_scan_pause_delegation.py` → passed, in the 52 above
- O4: `pytest tests/test_scan_pause_delegation.py` → passed, in the 52 above

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 [blocker] HIGH spec/2026-12-23-2435-scan-pause-delegation.md:40-41, apps/web-server/server/services/agent_kubejob.py:114-116, apps/backend/core/workspace_fetch.py:1-1602: => fixed (5aa06a33ca)
- agy-plan r1 F2 [blocker] HIGH plan/2026-12-23-2435-scan-pause-delegation.md:48-50, spec/2026-12-23-2435-scan-pause-delegation.md:20-26: => fixed (5aa06a33ca)
- agy-plan r1 F3 MEDIUM plan/2026-12-23-2435-scan-pause-delegation.md:36-38,55-58, spec/2026-12-23-2435-scan-pause-delegation.md:70-79: => fixed (5aa06a33ca)
- agy-plan r1 F4 LOW spec/2026-12-23-2435-scan-pause-delegation.md:57-58, apps/web-server/server/routes/plan_approval.py:59-65: => fixed (5aa06a33ca)
- agy-plan r2: 4 findings
- agy-plan r2 F1 [blocker] HIGH [spec/2026-12-23-2435-scan-pause-delegation.md:20-33], [plan/2026-12-23-2435-scan-pause-delegation.md:57-71], [apps/backend/review/state.py:22-30], [apps/backend/rev => fixed (89282f56f2)
- agy-plan r2 F2 [blocker] HIGH [spec/2026-12-23-2435-scan-pause-delegation.md:34-41], [plan/2026-12-23-2435-scan-pause-delegation.md:77-85], [apps/web-server/server/services/build_backend.py:1234- => fixed (89282f56f2)
- agy-plan r2 F3 MEDIUM [plan/2026-12-23-2435-scan-pause-delegation.md:65-71], [apps/web-server/server/services/task_control.py:210-212]: `task_control.write_control` only removes `_PLAN_ => fixed (89282f56f2)
- agy-plan r2 F4 LOW [spec/2026-12-23-2435-scan-pause-delegation.md:42-48], [apps/web-server/server/services/auto_fix_service.py:553-554]: `start_auto_fix` calls `require_unpaused(spec_di => fixed (89282f56f2)
- agy-plan r3: 2 findings
- agy-plan r3 F1 [blocker] HIGH [plan/2026-12-23-2435-scan-pause-delegation.md:64-65,73-75], [spec/2026-12-23-2435-scan-pause-delegation.md:20-26], [apps/web-server/server/services/delegation_runne => fixed (1bd3e12e91)
- agy-plan r3 F2 MEDIUM [plan/2026-12-23-2435-scan-pause-delegation.md:77-79], [spec/2026-12-23-2435-scan-pause-delegation.md:52-54], [apps/web-server/server/services/agent_kubejob.py:113 => fixed (1bd3e12e91)
- agy-diff r1: 3 findings
- agy-diff r1 F1 MEDIUM [agent_kubejob.py:112-118]: `_pause_confirmed` reads `old = verdict.read_bytes() if verdict.is_file() else b""` and restores it only when `if not blocks and old:`. => fixed (95a4ee742d)
- agy-diff r1 F2 LOW [test_scan_pause_delegation.py:406-425]: `test_a_task_built_before_the_hold_is_released_by_recover_then_approval` (2 cases) passes without this change because it neve => fixed (95a4ee742d)
- agy-diff r1 F3 LOW [plan/2026-12-23-2435-scan-pause-delegation.md:19,98,112,140]: Minor test-count mismatch in the plan metadata/evidence: line 19 says `27 tests` in `test_scan_pause_de => fixed (95a4ee742d)
