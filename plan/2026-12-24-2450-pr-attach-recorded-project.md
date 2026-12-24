---
status: draft
issue: 2450
tiers:
  1: "standard - local logic in one backend file, with a regression test"
  2: "light - one changelog entry and one row of the environment reference"
reviewers:
  - agy (plan) # another provider reads the plan against the code
  - agy (diff) # another provider checks the diff against the plan
files:
  - apps/backend/pfactory/tfactory_client.py
  - apps/backend/pfactory/test_tfactory_pr_attach.py
  - docs/docs/environment-reference.md
  - CHANGELOG.md
  - plan/2026-12-24-2450-pr-attach-recorded-project.md
dependencies: []
---

# Plan: attach the pull request to the recorded TFactory project

## Why

TFactory answers a hand-over with the project it filed the build under
(`workspace_project_id`). AIFactory keeps it in the task's
`tfactory_handoff.json`. `_task_request` reads it first. `send_pr_attach` does
not: it uses `TFACTORY_PROJECT_ID`, else the project's name. When the two
differ, `POST /api/specs/{project}/{spec}/pr` goes to the wrong project and the
verdict does not reach the pull request. Reproduced with a fake poster.

## Proposed outcome

- **O1.** With a recorded project (`sent: true`), the pull request is attached
  to that project, also when `TFACTORY_PROJECT_ID` names another.
- **O2.** Without a recorded project (no marker, `sent: false`, or an unusable
  id), nothing changes: `TFACTORY_PROJECT_ID`, else the project's name. `.`
  and `..` are unusable ids.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

One helper, `_tfactory_project(spec_dir, recorded=None)`, returns `recorded`,
else `TFACTORY_PROJECT_ID`, else the project's name. It replaces the three
places in `tfactory_client.py` that spell this out:

- `send_pr_attach` passes `_recorded_tfactory_project(...)` (the fix);
- `_task_request` passes its `recorded` value (same behaviour);
- `build_ingest_payload` passes nothing (same behaviour). The hand-over is where
  the record comes from, so it does not read it.

The recorded id now also goes into a URL path, so
`_recorded_tfactory_project` rejects `.` and `..` besides the characters it
already refused.

Out of scope, for a follow-up issue: a later failed hand-over (`sent: false`)
is written over `tfactory_handoff.json` and drops the earlier recorded project,
both in `maybe_auto_handoff_tfactory` and in the Send to TFactory route
(`routes/execution.py`). The task then behaves as it does today. `PushFailed`
and `RemoteBranchMoved` leave the marker alone.

The signature of `send_pr_attach` does not change, so its callers in
`completion_orchestration.py` and `pr_endgame.py` do not change.

Rejected: reading the marker inline in `send_pr_attach`. It would be a second
copy of the order, and the copies drifting apart is this bug.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 recorded project wins | pytest `test_pr_attach_prefers_the_recorded_project[marker0-2b2e]` | pre-merge |
| O2 no record, no change | the same test, the `sent: false` and no-marker cases (they pass before the change too), and `.` / `..` | pre-merge |
| Hand-over keeps the override | the same test's `build_ingest_payload` assert | pre-merge |

## Steps

1. `apps/backend/pfactory/tfactory_client.py`: add
   `test_pr_attach_prefers_the_recorded_project` to
   `test_tfactory_pr_attach.py` (marker recorded, `sent: false`, no marker,
   `.`, `..`; `TFACTORY_PROJECT_ID=demo`; assert that `build_ingest_payload`
   still returns `demo`) and see the first case fail. Then add the helper
   beside `_project_dir` (about line 232) and use it in `build_ingest_payload`
   (about line 937), `send_pr_attach` (about line 1272) and `_task_request`
   (about line 1600). Verify by the test commands below.
   Deps: none
   Traps: `_task_request` still needs `recorded` on its own for the
   `?project_id=` query. Run the tests from `apps/backend`; from the repo root
   `pfactory` does not import.
   Skills: none
2. `docs/docs/environment-reference.md`, row `TFACTORY_PROJECT_ID`: say that the
   pull-request back-fill and task calls use the recorded project first.
   `CHANGELOG.md`, `## [Unreleased]` / `### Fixed`: one entry naming #2450.
   Verify by reading both.
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

None.

## Tests

- In `apps/backend`: `pytest pfactory/`.
- At the repo root: `pytest tests/test_pfactory_tfactory_client.py
  tests/test_tfactory_handoff_gitinfo.py tests/test_tfactory_auto_handoff.py
  tests/test_handoff_push_lease.py tests/test_handback_contract.py
  tests/test_handback_refused.py tests/test_pfactory_routing.py
  tests/test_lfs_push_sites.py tests/test_subtask_queue_agreement.py`.
- In `apps/web-server` (the callers of `send_pr_attach` and the hand-over):
  `pytest --asyncio-mode=auto tests/test_tenancy.py
  tests/test_w2_approved_branch_handoff.py tests/test_handoff_tfactory_route.py
  tests/test_pr_endgame.py tests/test_gitlab_pr_endgame.py
  tests/test_pr_endgame_merge_gate.py`. Without the flag the async tests fail to
  run.
- `ruff format --check` and `ruff check` on the two Python files.

## Rollback

Revert the commit. No stored data changes.

## Deviations

None yet.

## Evidence

## Review triage
