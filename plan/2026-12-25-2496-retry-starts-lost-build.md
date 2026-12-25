---
status: draft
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
- `_start_build` holds the claim `claim_fixer(f"{task_id}#start")` around
  check and start. Not granted is 503.
- The dedup branch calls `_start_build(retry=True)` for an `rfc0011-intake`
  spec with no file or status record, using the stored agent, `skipPlanning`
  and `base_branch`.
- A Job create that raises anything but a 4xx other than 409 writes
  `human_review` on the card.
- `_build_exists` looks up this repo's spec and answers False for a lost start.
- No response shape, docstring or OpenAPI change. `from-plan` has no dedup and
  needs no change.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A retry starts a never-started build once | test_retry_starts_the_lost_build_once, test_retry_after_a_refused_kubejob_dispatch, test_a_failed_job_create, test_a_new_spec_ignores_an_old_row | pre-merge |
| O2 No second build for one that ran, runs, waits or was stopped | test_retry_leaves_a_started_build_alone, test_retry_leaves_a_stopped_job_alone, test_another_paths_spec_is_not_started, test_a_failed_job_create, test_a_record_written_before_the_claim_wins | pre-merge |
| O3 Two retries start one build | test_two_retries_start_one_build, test_no_claim_means_503 | pre-merge |
| O4 An unreadable store starts nothing | test_an_unreadable_store_starts_nothing, test_retry_with_unreadable_control_starts_nothing | pre-merge |
| O5 The poller sees a lost start as no build | test_retry_starts_the_lost_build_once, test_build_exists_asks_for_this_repo | pre-merge |

## Steps

1. Code and tests.
   - `services/agent_queue.py`, `QueueMixin`: add
     `async def prior_build(task_id) -> str | None`. `"live"` for
     `running_tasks`, `is_queued`, or a `queued`/`running` row; None without a
     store, without a row, or for `failed` with
     `spawn failed during admission`; else `"ended"`. A read error propagates.
   - `routes/from_issue.py`: import `task_control`. Add
     `_has_build_records(spec_dir, worktree=True)` and
     `_start_was_lost(project_path, spec_id)`. `_start_build(retry=False)`
     takes the claim (503 when None), returns when `"live"` or records exist
     (worktree copy only on a retry), raises 409 on a retry of an `"ended"`
     row, releases in `finally`. In the dedup branch, when `_start_was_lost`,
     call `_require_agent_available(stored)` and `_start_build(retry=True)`
     with the stored profile and branch.
   - `services/build_backend.py`, `KubeJobBuildBackend.dispatch`: around
     `create_namespaced_job`, on an error that is not a 4xx other than 409,
     `task_control.write_control(status="human_review",
     review_reason="errors")`, then re-raise.
   - `services/intake_poller.py`, `_build_exists`: pass
     `_check_declared_repo(...)` to `_find_existing_spec`; False when the spec
     is missing or `_start_was_lost`.
   - New `tests/test_from_issue_retry.py`.
   - `tests/test_from_issue_route.py`: the fake start writes
     `task_logs.json`, as a real start does.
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

None yet.

## Evidence

## Review triage
