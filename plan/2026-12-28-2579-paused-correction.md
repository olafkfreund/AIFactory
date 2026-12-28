---
status: approved
issue: 2579
spec: spec/2026-12-28-2579-paused-correction.md
tiers:
  1: "heavy - concurrency and money: a paused task starts no paid fixer and gets no push"
  2: "light - one changelog entry and one guide paragraph"
reviewers:
  - agy (plan) # another provider reads the plan against the code
  - agy (diff) # another provider checks the diff against the plan
files:
  - apps/backend/qa/correction.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/services/agent_job_backend.py
  - apps/web-server/server/services/question_guards.py
  - apps/web-server/tests/test_correction_job_backend.py
  - tests/test_paused_correction.py
  - guides/pr-endgame.md
  - CHANGELOG.md
  - intent/2026-12-28-2579-paused-correction.md
  - spec/2026-12-28-2579-paused-correction.md
  - plan/2026-12-28-2579-paused-correction.md
dependencies: []
---

# Plan: a paused task starts no correction and gets no push (#2579)

## Why

The claim is true, confirmed in the code.

- `_require_correction_target` asks `require_unpaused` only for a person's note.
  A hand-back starts a paid fixer on a paused task.
- `publish_correction` never asks `_paused`, so a pause set while the fixer
  works is ignored. Both the in-pod fixer and the Job push through it.
- `land_correction` leaves a paused person's fix committed on the task branch.

## Proposed outcome

As O1–O4 of the intent.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23. The spec has
the full design.

- Order: duplicate receipt, then pause, then anything that writes or reserves.
  `apply_correction(check_pause=...)`, passed by the route only.
- `require_unpaused(..., retry_rejected=True)` lets only the rejected approval
  through.
- `publish_correction(..., keep_from=None)` asks the pause before any network
  call and again before the push.
- `_hold_paused` is the one helper (`_set_aside`, kept refs of #2515, one log
  line). Also used for a person's correction, in-pod and Job.

Rejected:

- Leave the commit on the task branch: the next push carries it.
- A check in the route before `apply_correction`: a redelivery answers 409 and
  drops a pending report.
- `reviewDetail`: not shown for a pause reason.

Risks:

- A pause set during the push itself is not seen.
- After the pause nothing is published by itself.
- Holding also moves a person's uncommitted edits in the task worktree to the
  kept ref.
- A fix that cannot be kept or taken off the branch: the log says so.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 | `test_correction_of_a_paused_task_is_refused`, `test_rejected_approval_with_a_scan_hold_is_refused` | pre-merge |
| O2 | `test_pause_while_the_fixer_works_pushes_nothing`, `test_pause_takes_a_persons_correction_off_the_branch`, `test_pause_takes_a_persons_job_correction_off_the_branch`, `test_a_pause_set_while_landing_takes_the_fix_off_the_branch`, `test_pause_keeps_a_fix_the_fixer_committed_itself` | pre-merge |
| O3 | `test_pause_keeps_a_jobs_fix_in_the_project`, `test_pause_keeps_a_jobs_fix_when_origin_is_unreachable` | pre-merge |
| O4 | `test_without_a_pause_the_fix_is_published`, `test_preview_and_rejected_approval_are_not_refused`, `test_redelivery_of_an_accepted_hand_back_is_a_duplicate_while_paused` | pre-merge |

## Steps

1. Tests first, then `check_pause`, `_hold_paused`, `keep_from` and the person's
   paths.
   - Deps: none.
   - Traps: `approval_rejected` is itself a pause reason; the Job's clone is
     removed after publishing; decide before the push; `_set_aside` calls
     `land_correction(push=False)`, so that call must not pass `keep_from`.
   - Skills: none.
2. Add the `CHANGELOG.md` entry under "Unreleased / Fixed" and the pause
   paragraph in `guides/pr-endgame.md`.
   - Deps: 1.
   - Traps: the file has more than one "### Fixed" heading.
   - Skills: none.

## Tests

- `tests/test_paused_correction.py`: real git, a bare remote, the real route and
  publish; the agent and the TFactory call are faked.
- `test_human_correction_works_on_the_task_worktree[paused|unreadable]` now
  expects the fix on the kept ref, not on the task branch.
- All test files that name a changed module, in `tests/` and
  `apps/web-server/tests/`.

## Rollback

Revert the commit. No data or stored format changes; kept refs stay.

## Deviations
- `apps/web-server/openapi.yaml` was generated again: the description of the correction route changed.

## Evidence

- 1 red: `pytest tests/test_paused_correction.py` with the new tests on dev's code → 12 failed, 4 passed
- 1: `pytest tests/test_paused_correction.py` → 16 passed
- 1: `pytest` on the tests/ files that name correction, question_guards, agent_job_backend or require_unpaused → 497 passed
- 1: `pytest` on apps/web-server/tests → 3025 passed, 1 skipped
- 2: CHANGELOG.md
- 2: guides/pr-endgame.md
- O1: `pytest tests/test_paused_correction.py` → 16 passed
- O2: `pytest tests/test_paused_correction.py` → 16 passed
- O3: `pytest tests/test_paused_correction.py` → 16 passed
- O4: `pytest tests/test_paused_correction.py` → 16 passed

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 Redelivered accepted hand-back got 409 instead of duplicate while paused => fixed (apps/backend/qa/correction.py)
- agy-plan r1 F2 Rejected-approval retry skipped every hold, also the content scan => fixed (apps/web-server/server/services/question_guards.py)
- agy-plan r1 F3 Paused person's correction stayed committed on the branch, without log => fixed (apps/backend/qa/correction.py)
- agy-plan r1 F4 Missing tests: duplicate, Job log line, rejected approval with scan => fixed (tests/test_paused_correction.py)
- agy-plan r1 F5 Unreachable origin lost a paused Job's fix before the pause check => fixed (apps/backend/qa/correction.py)
- agy-diff r1: 0 findings
