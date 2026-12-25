---
status: approved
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
  - apps/backend/pfactory/test_tfactory_verdict.py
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

The recorded id now also goes into a URL path. One shared regex,
`_PROJECT_ID = re.compile(r"(?!\.\.?\Z)[A-Za-z0-9._-]{1,128}")`, says what a
usable id is. `send_handoff` uses it before it writes the record.
`_recorded_tfactory_project` uses it when it reads it. It is the old rule plus
"not `.` and not `..`". It is shorter than two inline checks.

### A wrong or stale record

The record is `tfactory_handoff.json` in the spec folder. It can be stale. An
agent on an unisolated build may also be able to write it. The kubejob
fetch-back does not copy it (`core/workspace_fetch.py` fetches named files
only). `_task_request` already trusts it.

TFactory's handler was read at `origin/dev` `b90f6b7e`
(`routes/specs.py`, `attach_pr`). Nothing was run. A wrong project id meets
these checks:

- the token needs the `member` role on that project, else it is refused;
- the project must hold a spec with the same spec id, else 404;
- the project must be registered to the same repository as `repo_slug`, else
  404 (or 409 from the identity check). AIFactory's callers always send
  `repo_slug`.

So a wrong record can reach only a same-named spec of a project on the same
repository. There it stores the PR number and may post that spec's stored
report on that PR. It cannot reach another repository. The id cannot change the
host or the path shape, so the token goes nowhere else.

One new failure remains. A stale record that names a project TFactory no longer
has, or that does not hold the spec, gets a 404. Before, the override or the
name might have been right. There is no retry with the old order: the record is
what TFactory last answered, and the attach is best-effort.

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

| Outcome | Proven by (in `apps/backend/pfactory/`) | When |
|---|---|---|
| O1 recorded project wins | `test_pr_attach_prefers_the_recorded_project[marker0-demo-2b2e]` | pre-merge |
| O2 no record, override | the same test, `marker1` (`sent: false`) and `marker2` (no marker) | pre-merge |
| O2 no record, no override | the same test, `[None-None-myproj]`: the project's name | pre-merge |
| O2 `.` and `..` are not read | `test_task_calls_ignore_a_dot_project_record` | pre-merge |
| `.` and `..` are not written | `test_send_handoff_records_valid_project_only` (two new rows) | pre-merge |
| Hand-over keeps the override | the `build_ingest_payload` assert in the attach test | pre-merge |

The `sent: false`, no-marker and no-override cases pass before the change too.
They guard the fallback. The `.` and `..` cases of the attach test also pass
before it, because the old attach never read the record.

## Steps

1. `apps/backend/pfactory/`: add the tests first. In
   `test_tfactory_pr_attach.py` add
   `test_pr_attach_prefers_the_recorded_project` (marker recorded,
   `sent: false`, no marker, no marker with `TFACTORY_PROJECT_ID` unset, `.`,
   `..`; assert what `build_ingest_payload` returns) and
   `test_task_calls_ignore_a_dot_project_record` (calls `_task_request`). In
   `test_tfactory_verdict.py` add the rows `.` and `..` to
   `test_send_handoff_records_valid_project_only`. Then, in
   `tfactory_client.py`: add `_PROJECT_ID` and `_tfactory_project` beside
   `_aifactory_project_name`; use the regex in `send_handoff` and
   `_recorded_tfactory_project`; use the helper in `build_ingest_payload`,
   `send_pr_attach` and `_task_request`.
   red: `cd apps/backend && pytest pfactory/test_tfactory_pr_attach.py
   pfactory/test_tfactory_verdict.py` with the tests added and the code
   unchanged: 5 fail, 68 pass.
   Verify by the test commands below.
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
- `ruff format --check` and `ruff check` on the three Python files.

## Rollback

Revert the commit. No stored data changes.

## Deviations

None yet.

## Evidence

- 1 red: `pytest pfactory/test_tfactory_pr_attach.py pfactory/test_tfactory_verdict.py` with the code of dev → 5 failed, 68 passed
- 1: 36f6259256
- 1: `pytest pfactory/` in apps/backend → 101 passed
- 1: `pytest` on the nine root test files → 156 passed
- 1: `pytest --asyncio-mode=auto` on the six web-server test files → 286 passed
- 1: `ruff check` and `ruff format --check` on apps/backend, apps/web-server, scripts and tests → clean
- 2: docs/docs/environment-reference.md
- 2: CHANGELOG.md
- O1: `pytest pfactory/` in apps/backend → 101 passed
- O2: `pytest pfactory/` in apps/backend → 101 passed

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 medium plan/2026-12-24-2450-pr-attach-recorded-project.md:27-30,61-74: Outcome O2 requires that without a recorded project nothing changes ("`TFACTORY_PROJECT_ID`, else t => fixed (d4ab37ef55)
- agy-plan r1 F2 low plan/2026-12-24-2450-pr-attach-recorded-project.md:45-47 (vs apps/backend/pfactory/tfactory_client.py:1244-1246,1581-1591): The plan rejects `.` and `..` on read in ` => fixed (d4ab37ef55)
- agy-plan r1 F3 low plan/2026-12-24-2450-pr-attach-recorded-project.md:37-53 (vs apps/backend/pfactory/tfactory_client.py:1272-1275,1581-1591 and apps/web-server/server/routes/execution. => fixed (d4ab37ef55)
- agy-diff r1: 1 finding
- agy-diff r1 F1 low [plan/2026-12-24-2450-pr-attach-recorded-project.md]: The plan's `## Tests` section requires `ruff format --check` and `ruff check` on the three Python files, and Ste => fixed (e9efdaf36a)
