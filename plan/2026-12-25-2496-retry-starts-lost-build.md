---
status: approved
issue: 2496
spec: spec/2026-12-25-2496-retry-starts-lost-build.md
tiers:
  1: "heavy — concurrency and money: one paid build per issue"
  2: "light — changelog and environment reference"
reviewers:
  - agy   # plan review: heavy concurrency change
  - agy   # diff review: a provider other than the implementer
files:
  - intent/2026-12-25-2496-retry-starts-lost-build.md
  - spec/2026-12-25-2496-retry-starts-lost-build.md
  - plan/2026-12-25-2496-retry-starts-lost-build.md
  - apps/web-server/server/routes/from_issue.py
  - apps/web-server/server/services/agent_queue.py
  - apps/web-server/server/services/build_backend.py
  - apps/web-server/server/services/intake_poller.py
  - tests/test_from_issue_retry.py
  - tests/test_from_issue_route.py
  - tests/test_build_backend_503.py
  - tests/test_from_issue_repo_binding.py
  - tests/test_from_issue_project_access.py
  - tests/test_originator_intake.py
  - apps/web-server/tests/test_unreadable_control.py
  - CHANGELOG.md
  - docs/docs/environment-reference.md
dependencies: []
---

# Plan: a retried from-issue starts a build that never started (#2496)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

When the first start fails, a retry answers `deduplicated: true` and starts
nothing. The poller labels the issue `factory:queued` and never re-queues it,
because it counts the spec folder as a build.

## Design

- Proof of a start: `task_logs.json` or `implementation_plan.json` in the spec
  dir or the task worktree's copy, a control record `status`, the running set
  or queue, or a `queued`/`running` job row. A bare worktree is not proof.
- An ended row with no record, other than `failed` / `spawn failed during
  admission`, is a 409 on retry: no second build, no false success.
- The first start of a new spec ignores old rows and worktrees (ids can be
  reused after `specs/` is wiped).
- `create_from_issue` holds `claim_fixer(f"{project_id}#issue-{number}")`
  from the duplicate lookup to the end of the start. Not granted is 503. The
  repo is not in the key, because a request may omit it.
- `_start_build` checks the records, the control `status` among them, on the
  first start and on a retry.
- The dedup branch calls `_start_build(retry=True)` for an `rfc0011-intake`
  spec with no file or status record, using the stored agent, `skipPlanning`
  and `base_branch`.
- A Job create that raises anything but a 4xx other than 409 writes
  `human_review` on the card. So does a rollback delete that fails with anything
  but 404. A failed card write is logged and does not mask the dispatch error.
- `_find_existing_spec` compares the repo ignoring case. Of several matching
  specs, one that is not a lost start wins over the first by name.
- With no spec for this repo, `_build_exists` answers True if any spec has the
  issue number, as before: a renamed repo's spec carries the old name.
- A start refused for good is retried on every poll, without label or comment.
  Accepted and documented; no card is parked for it.
- `_build_exists` looks up this repo's spec with `_declared_ref(cfg)` and
  answers False for a lost start. On any error it logs and answers True. It does
  not ask the job store (limit under Risks in the spec).
- No response shape, docstring or OpenAPI change. `from-plan` has no dedup and
  needs no change.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A retry starts a never-started build once | test_retry_starts_the_lost_build_once (stored tier and base branch), test_retry_checks_the_stored_agent (422), test_retry_after_a_refused_kubejob_dispatch, test_a_failed_job_create, test_a_failed_rollback, test_a_new_spec_ignores_an_old_row | pre-merge |
| O2 No second build for one that ran, runs, waits or was stopped | test_retry_leaves_a_started_build_alone, test_retry_leaves_a_stopped_job_alone, test_another_paths_spec_is_not_started, test_a_respelled_or_renamed_repo_keeps_its_build, test_a_started_duplicate_spec_wins, test_a_failed_job_create, test_a_failed_rollback, test_a_record_written_before_the_claim_wins | pre-merge |
| O3 Two deliveries start one build | test_two_retries_start_one_build, test_two_first_deliveries_start_one_build, test_no_claim_means_503 | pre-merge |
| O4 An unreadable store starts nothing | test_an_unreadable_store_starts_nothing, test_retry_with_unreadable_control_starts_nothing | pre-merge |
| O5 The poller sees a lost start as no build | test_retry_starts_the_lost_build_once, test_build_exists_asks_for_this_repo, test_build_exists_spells_the_repo_as_the_route | pre-merge |

Several O2 cases pass on the old code too, because it never starts anything on a
retry. They guard the new retry path.

## Steps

1. Code and tests.
   - `services/agent_queue.py`, `QueueMixin`: add
     `async def prior_build(task_id) -> str | None`. `"live"` for
     `running_tasks`, `is_queued`, or a `queued`/`running` row; None without a
     store, without a row, or for `failed` with
     `spawn failed during admission`; else `"ended"`. A read error propagates.
   - `routes/from_issue.py`: import `task_control`. Add
     `_has_build_records(spec_dir, worktree=True)` and
     `_start_was_lost(project_path, spec_id)`, and the context manager
     `_one_delivery(project_id, issue_number)` (503 when the claim is None,
     released in `finally`, no claim without an integer number). Move the rest
     of `create_from_issue`, from the duplicate lookup on, into `_ingest_issue`
     and call it under that claim. `_start_build(retry=False)` returns when
     `"live"` or records exist (worktree copy only on a retry) and raises 409 on
     a retry of an `"ended"` row. In the dedup branch, when `_start_was_lost`,
     call `_require_agent_available(stored)` and `_start_build(retry=True)`
     with the stored profile and branch.
   - `services/build_backend.py`, `KubeJobBuildBackend.dispatch`: around
     `create_namespaced_job`, on an error that is not a 4xx other than 409, call
     a new `_park_unsure_job` (`task_control.write_control`,
     `status="human_review"`, `review_reason="errors"`; a failed write is
     logged), then re-raise. Call it too when the rollback
     `delete_namespaced_job` fails with anything but 404.
   - `routes/from_issue.py`, `_find_existing_spec`: compare `provenance.repo`
     with `.lower()`; collect the matches and, when there are several, return
     the first that is not `_start_was_lost`, else the first.
   - `services/intake_poller.py`, `_build_exists`: pass
     `_check_declared_repo(..., _declared_ref(cfg))` to `_find_existing_spec`;
     when that finds nothing, True if `_find_existing_spec` without a repo finds
     one, else False; False when `_start_was_lost`; True, with a warning, on
     any exception.
   - New `tests/test_from_issue_retry.py`.
   - `tests/test_from_issue_route.py`: the fake start writes
     `task_logs.json`, as a real start does.
   - `tests/test_from_issue_route.py`, `test_from_issue_repo_binding.py`,
     `test_from_issue_project_access.py`, `test_originator_intake.py`: where the
     start is faked, `_one_delivery` is faked too (no job store there).
   - `tests/test_build_backend_503.py`: the fake agent service gets
     `prior_build`.
   - `apps/web-server/tests/test_unreadable_control.py`:
     `_dispatch_service` gets `claim_fixer` and `prior_build`.
   Verify by the commands under Tests.
   Deps: none
   Traps: run queue tests also with a dead `DATABASE_URL`; CI has an empty
   Postgres. #2494 and #2495 work in `agent_service.py`: do not edit it.
   Skills: none
2. `CHANGELOG.md` under Unreleased / Fixed, and one paragraph on redelivery in
   `docs/docs/environment-reference.md`, after the from-issue `agent` text.
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

1. Before the release, list open `factory:queued` issues with no build. Close
   them, or remove the tier label, for those that must not start.
2. Normal release. On the first poll, the low and medium ones the poller routed
   are re-queued and start one build each (their claim is older than the
   grace). Webhook-routed and hard-tier issues are not healed.

## Tests

```
pytest tests/test_from_issue_retry.py tests/test_from_issue_route.py \
  tests/test_from_issue_agent.py tests/test_from_issue_project_access.py \
  tests/test_from_issue_repo_binding.py tests/test_originator_intake.py \
  tests/test_intake_poller_service.py tests/test_intake_poller.py \
  tests/test_build_backend_503.py tests/test_one_fixer_per_task.py \
  tests/test_stop_queued_task.py tests/test_settings_parallel_execution.py \
  tests/test_tfactory_auto_handoff.py tests/test_build_backend_kubejob.py \
  tests/test_marker_nonce.py tests/test_spec_job_backend.py \
  tests/test_trusted_contract_isolation_stamp.py \
  tests/test_needs_input_confirm.py tests/test_reap_unclaimed_slots.py
pytest apps/web-server/tests/test_unreadable_control.py \
  apps/web-server/tests/test_tenancy.py \
  apps/web-server/tests/test_from_plan_route.py \
  apps/web-server/tests/test_question_guards.py \
  apps/web-server/tests/test_scoped_service_tokens.py
```

All pass in the first command, also with
`DATABASE_URL=postgresql+asyncpg://nobody@127.0.0.1:1/none`. The second, run
from the repo root, has 4 failures and 40 errors on unchanged `origin/dev`;
the change adds none.

## Rollback

Revert the merge commit. No data or schema to undo.

## Deviations

- `docs/docs/compliance/autonomy-matrix.md`, `docs/static/compliance/autonomy-matrix.json`:
  regenerated, because the script records line numbers of the changed files.
- Lint: `_create_job` was split out of the Kubernetes start in `build_backend.py`.
  The behaviour is the same.
- Step 1: the two spec-path joins in `from_issue.py` go through `safe_spec_component`,
  as `tests/test_spec_id_path_traversal.py` requires of every route. CI found it.

## Evidence

- 1 red: `pytest` on the from-issue tests on dev → 20 failed, 13 passed
- 1: `pytest` on the six changed root files → 135 passed
- 1: `pytest --asyncio-mode=auto tests/test_unreadable_control.py` → 121 passed
- 1: `pytest` on the related root tests → 724 passed, 1 failed (test_blank_agent_token_warns_once, order-dependent, not in a file this change touches)
- 1: `pytest --asyncio-mode=auto` on the related web-server tests → 678 passed
- 1: `DATABASE_URL=<unreachable> pytest` on the affected files → 152 passed
- 2: CHANGELOG.md
- O1: `pytest tests/test_from_issue_retry.py` → passed within the 135
- O2: `pytest tests/test_from_issue_retry.py` → passed within the 135
- O3: `pytest tests/test_from_issue_retry.py` → passed within the 135
- O4: `pytest tests/test_from_issue_retry.py` → passed within the 135
- O5: `pytest tests/test_from_issue_retry.py` → passed within the 135

## Review triage

- agy-plan r1: 6 findings
- agy-plan r1 F1 [blocker] failed rollback delete can allow a second Job => fixed (apps/web-server/server/services/build_backend.py `_park_unsure_job` on a delete that fails with anything but 404; tests/test_from_issue_retry.py test_a_failed_rollback)
- agy-plan r1 F2 [blocker] _build_exists passes the raw repo and can raise a 400 into the poll loop => fixed (apps/web-server/server/services/intake_poller.py uses _declared_ref(cfg), and on any error logs and answers True; test_build_exists_spells_the_repo_as_the_route. The repo filter this relies on now ignores case and keeps a renamed repo's spec: test_a_respelled_or_renamed_repo_keeps_its_build)
- agy-plan r1 F3 two first deliveries of a new issue start two builds => fixed (apps/web-server/server/routes/from_issue.py `_one_delivery` claim before the duplicate lookup replaces the per-task `#start` claim; test_two_first_deliveries_start_one_build. Duplicate specs left from before now prefer the started one: test_a_started_duplicate_spec_wins)
- agy-plan r1 F4 _start_build does not check the control status => rejected: `_has_build_records` in from_issue.py already ends with `task_control.read_control(spec_dir).get("status")` for retry=False and retry=True, and an unreadable record raises (test_retry_leaves_a_started_build_alone stopped/queued/failed, test_retry_with_unreadable_control_starts_nothing). The plan and spec say so
- agy-plan r1 F5 _build_exists ignores prior_build for a kubejob with no log or plan => fixed (spec/2026-12-25-2496-retry-starts-lost-build.md Risks documents it: a live build only gets label churn, a stopped one gets 409 and a failed label, and neither starts a second build)
- agy-plan r1 F6 O1/O2 verification is loose => fixed (tests/test_from_issue_retry.py test_retry_checks_the_stored_agent asserts the stored agent and 422; the plan's Done when names it and says several O2 cases also pass on the old code)
- agy-diff r1: 3 findings
- agy-diff r1 F1 the broken-store case replaced the code it should test => fixed (tests/test_from_issue_retry.py)
- agy-diff r1 F2 unused helper in the test => fixed (tests/test_from_issue_retry.py)
- agy-diff r1 F3 the stored-agent test does not check for 422 => fixed (tests/test_from_issue_retry.py)
