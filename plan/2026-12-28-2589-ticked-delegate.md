---
status: approved
issue: 2589
spec: spec/2026-12-28-2589-ticked-delegate.md
tiers:
  1: "heavy - money: a paid local run must not start in place of a hand-over, also from automatic paths"
  2: "light - one changelog entry and one paragraph of documentation"
reviewers:
  - agy (plan) # another provider reads the plan against the code
  - agy (diff) # another provider checks the diff against the plan
files:
  - apps/web-server/server/services/delegation_runner.py
  - apps/web-server/server/services/process_monitor.py
  - apps/web-server/server/services/question_answers.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/routes/from_issue.py
  - apps/web-server/server/services/auto_fix_service.py
  - apps/web-server/tests/test_approve_delegated.py
  - tests/test_ticked_no_issue_2589.py
  - tests/test_backlog_ingestion_e2e.py
  - tests/test_delegation_v1b.py
  - docs/docs/concepts/delegation.md
  - CHANGELOG.md
  - intent/2026-12-28-2589-ticked-delegate.md
  - spec/2026-12-28-2589-ticked-delegate.md
  - plan/2026-12-28-2589-ticked-delegate.md
dependencies: []
---

# Plan: a ticked delegate box does not start a paid local run (#2589)

## Why

The claim is true: the wizard saves `enableDelegation` without an issue,
`delegation_issue()` answers `None`, and Start, Approve and Recover then start a
paid local run.

## Proposed outcome

As O1–O4 of the intent.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23. The spec has
the full design and says what each caller does.

- `delegation_issue()` raises `DelegationImpossibleError` (409) for a ticked
  task with no usable issue or no coding agent.
- `park_impossible()` is the one helper for automatic paths: task log, park.
- The exit monitor works out `stopped` before it asks: a refusal after a
  chained build parks nothing.
- Auto-Fix asks the rule when the box is ticked and it would not delegate (no
  coding agent): queue item `failed` with the text, no `startFailed`. With an
  agent it delegates with its own issue number, as before.
- `from-issue`'s `_start_build` asks the rule before the start: 409.
- Start asks the rule before its first write.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 | `test_start_refuses_before_any_write`, `test_approve_refuses_before_any_write`, `test_recover_refuses_before_any_write` | pre-merge |
| O2 | `test_start_refuses_before_any_write[no-agent]`, `test_auto_fix_refuses_a_ticked_spec_without_an_agent` | pre-merge |
| O3 | `test_spec_creation_end_builds_nothing`, `test_planning_job_end_parks_once`, `test_answer_resume_is_not_retried`, `test_from_issue_refuses_a_ticked_spec`, `test_spawn_refuses_and_releases_the_claim` | pre-merge |
| O4 | `test_unticked_by_put_starts_locally`, `test_declined_delegation_is_built_locally`, `test_chained_build_is_not_parked`, `test_recover_without_restart_is_not_refused`, `test_linked_and_unticked_are_unchanged`, `test_delegation_issue`, `test_after_spec_creation_exactly_one_happens` | pre-merge |

## Steps

1. Tests first, then the error, the texts, `park_impossible` and the callers.
   - Deps: none.
   - Traps: `delegation_closed` must be asked before the refusal; Start has many
     writes before its delegation branch; the exit monitor swallows errors of
     its spec branch; `continue_delegation` never raises; the new error is a
     `HandOverRefusedError`, so catch it first where the log is needed.
   - Skills: none.
2. `CHANGELOG.md` entry and `docs/docs/concepts/delegation.md`.
   - Deps: 1.
   - Traps: the changelog has more than one "### Fixed" heading.
   - Skills: none.

## Tests

- `tests/test_ticked_no_issue_2589.py`.
- `test_delegation_issue` in `apps/web-server/tests/test_approve_delegated.py`
  now expects the refusal where it expected `None`.
- `test_no_delegation_for_non_github` and
  `test_start_auto_fix_delegation_skipped_for_ado_provider` asserted the local
  run of a ticked Azure DevOps task by Auto-Fix; they now expect the 409.
- All test files that name a changed module.

## Rollback

Revert the commit. No data or stored format changes.

## Deviations

- Found after the diff review, while reviewing the PFactory twin: the note on a parked task left its planning phase open, so the board showed the task as in progress. The phase is now closed.

## Evidence

- 1 red: `pytest tests/test_ticked_no_issue_2589.py` with the new tests on dev's code → 14 failed, 4 passed
- 1: `pytest tests/test_ticked_no_issue_2589.py` → 18 passed
- 1: `pytest` on the tests/ files that name delegation, auto_fix, from_issue or the process monitor → 1130 passed
- 1: `pytest` on apps/web-server/tests → 3052 passed, 1 skipped
- 2: CHANGELOG.md
- 2: docs/docs/concepts/delegation.md
- O1: `pytest tests/test_ticked_no_issue_2589.py` → 18 passed
- O2: `pytest tests/test_ticked_no_issue_2589.py` → 18 passed
- O3: `pytest tests/test_ticked_no_issue_2589.py` → 18 passed
- O4: `pytest tests/test_ticked_no_issue_2589.py` → 18 passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 [blocker] Finished chained build parked as not started => fixed (apps/web-server/server/services/process_monitor.py)
- agy-plan r1 F2 Auto-Fix builds ticked reused spec locally without coding agent => fixed (apps/web-server/server/services/auto_fix_service.py)
- agy-plan r1 F3 from-issue starts ticked adopted or retried spec without asking => fixed (apps/web-server/server/routes/from_issue.py)
- agy-plan r1 F4 Recover-without-restart and spawn refusal lacked tests => fixed (tests/test_ticked_no_issue_2589.py)
- agy-diff r1: 0 findings
