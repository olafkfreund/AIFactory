---
status: approved
issue: 2585
spec: spec/2026-12-28-2585-follow-delegated.md
tiers:
  1: "heavy - concurrency: two rounds and other writers meet on one queue item"
  2: "light - settings text, guide and changelog"
reviewers:
  - agy (plan) # another provider reads the plan against the code
  - agy (diff) # another provider checks the diff against the plan
files:
  - apps/web-server/server/services/delegation_tracker.py
  - apps/web-server/server/main.py
  - apps/web-server/server/config.py
  - apps/backend/runners/github/providers/github_provider.py
  - apps/backend/runners/github/providers/http_github_provider.py
  - .github/workflows/factory-github-drift.yml
  - tests/test_delegation_v1b.py
  - apps/web-server/tests/test_delegation_follow.py
  - apps/web-server/.env.example
  - docs/docs/environment-reference.md
  - docs/docs/concepts/delegation.md
  - CHANGELOG.md
  - intent/2026-12-28-2585-follow-delegated.md
  - spec/2026-12-28-2585-follow-delegated.md
  - plan/2026-12-28-2585-follow-delegated.md
dependencies: []
---

# Plan: delegated tasks are followed with no page open (#2585)

## Why

`scan_delegated_tasks` runs only inside the Auto-Fix round the web page asks
for. Without the page, or with Auto-Fix off, a delegated task stays
`delegated`.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- `follow_delegated_once` and `follow_loop` in `delegation_tracker.py`, started
  and stopped in the lifespan.
- Only projects with a delegated item, each under `round_lock`; a failure is
  logged and the next project goes on.
- `APP_DELEGATION_FOLLOW_INTERVAL_MINUTES`, default 5, `0` off.
- The provider is built in a thread; the queue is read again after the provider
  call.
- The page's round keeps its call: same lock, so both together are safe.
- Delivered work, the author, the issue number, the hand-over time, the narrowed
  list and errors: as in the spec, "What counts as delivered".
- The two provider files are copies of the hub's (Factory#4077) and are not
  edited here; the drift workflow names the new hub commit.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 | `test_follows_with_auto_fix_off_and_starts_nothing`, `test_the_server_runs_the_follower_and_stops_it`, `test_zero_turns_the_loop_off`, `test_the_loop_survives_a_failed_round_and_stops` | pre-merge |
| O2 | `test_follows_with_auto_fix_off_and_starts_nothing` | pre-merge |
| O3 | `test_two_rounds_send_nothing_twice`, `test_a_project_another_replica_holds_is_left_alone`, `test_an_item_changed_during_the_provider_call_is_kept` | pre-merge |
| O4 | `test_a_failing_project_does_not_stop_the_others` | pre-merge |
| O5 | `test_follows_with_auto_fix_off_and_starts_nothing` | pre-merge |
| O6 | `test_a_delivered_pull_request_is_never_declined`, `test_an_open_pull_request_wins_over_a_closed_one`, `test_another_issues_or_an_earlier_pull_request_does_not_count`, `test_nothing_is_declined_on_a_list_that_was_cut_off`, `test_a_provider_error_keeps_the_items_as_they_are` | pre-merge |

## Steps

1. Tests, then `delegation_tracker.py`, `config.py` and `main.py`.
   Red line: nothing here starts an agent, a build or a paid run, and no status
   another writer set during the provider call, a paused or failed task
   included, is overwritten.
   - Deps: none.
   - Traps: queue writes stay on the event loop, so a read and its write are not
     split by another writer; the lifespan test stubs `main.get_settings`.
   - Skills: none.
2. `.env.example`, the environment reference, the delegation guide, `CHANGELOG.md`.
   - Deps: 1.
   - Traps: the changelog has more than one "### Fixed" heading.
   - Skills: none.

## Tests

- `apps/web-server/tests/test_delegation_follow.py`.
- Every test file that names a changed module.

## Rollback

Set `APP_DELEGATION_FOLLOW_INTERVAL_MINUTES=0`, or revert the commit. No stored
format changes; items already moved to `in_review` or `declined` stay so.

## Risks

As in the spec. The main one: GitLab's provider drops a merge request it cannot
load, and the tracker cannot see that.

## Deviations


## Evidence

- 1 red: `pytest apps/web-server/tests/test_delegation_follow.py` with the new tests on dev's code → 23 failed, 3 passed
- 1: `pytest apps/web-server/tests/test_delegation_follow.py` → 26 passed
- 1: `pytest` on the tests/ files that name delegation, auto_fix, a provider, the client or the settings → 2837 passed, 29 skipped
- 1: `pytest` on apps/web-server/tests → 3051 passed, 1 skipped
- 2: CHANGELOG.md
- 2: docs/docs/concepts/delegation.md
- O1: `pytest apps/web-server/tests/test_delegation_follow.py` → 26 passed
- O2: `pytest apps/web-server/tests/test_delegation_follow.py` → 26 passed
- O3: `pytest apps/web-server/tests/test_delegation_follow.py` → 26 passed
- O4: `pytest apps/web-server/tests/test_delegation_follow.py` → 26 passed
- O5: `pytest apps/web-server/tests/test_delegation_follow.py` → 26 passed
- O6: `pytest apps/web-server/tests/test_delegation_follow.py` → 26 passed

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 An item changed while another one is announced is overwritten => fixed (apps/web-server/server/services/delegation_tracker.py)
- agy-plan r1 F2 The author app/github-copilot is not recognised => fixed (apps/web-server/server/services/delegation_tracker.py)
- agy-plan r1 F3 Queue calls block shortly, and writers without the round lock can race => fixed (spec/2026-12-28-2585-follow-delegated.md)
- agy-plan r1 F4 The loop test ends before a second round => fixed (apps/web-server/tests/test_delegation_follow.py)
- agy-plan r1 F5 The plan names a test that holds no hub commit => fixed (plan/2026-12-28-2585-follow-delegated.md)
- agy-diff r1: 2 findings
- agy-diff r1 F1 The test for the write order passes without the fix => fixed (apps/web-server/tests/test_delegation_follow.py)
- agy-diff r1 F2 The follower is told to stop only after the question checker ended => fixed (apps/web-server/server/main.py)
