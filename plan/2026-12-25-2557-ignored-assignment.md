---
status: approved
issue: 2557
spec: spec/2026-12-25-2557-ignored-assignment.md
tiers:
  1: "heavy - decides whether a paid agent counts as started (hub provider)"
  2: "standard - re-vendor at a new hub pin, checked by the drift gate"
  3: "heavy - same money decision in the web server"
  4: "light - guide, changelog, docstring and generated OpenAPI"
reviewers:
  - agy  # plan review; when an answer counts and what a wrong one costs
  - agy  # diff review; provider other than the implementer
files:
  - intent/2026-12-25-2557-ignored-assignment.md
  - spec/2026-12-25-2557-ignored-assignment.md
  - plan/2026-12-25-2557-ignored-assignment.md
  - apps/backend/runners/github/gh_client.py
  - apps/backend/runners/github/providers/_github_json.py
  - apps/backend/runners/github/providers/github_provider.py
  - apps/backend/runners/github/providers/http_github_provider.py
  - apps/backend/runners/github/providers/gitlab_provider.py
  - apps/backend/runners/github/providers/protocol.py
  - .github/workflows/factory-github-drift.yml
  - apps/web-server/server/services/delegation_runner.py
  - apps/web-server/server/services/question_answers.py
  - apps/web-server/server/services/copilot_dispatch_service.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/routes/task_models.py
  - apps/web-server/server/routes/tasks.py
  - apps/web-server/openapi.yaml
  - tests/test_ignored_assignment_2557.py
  - tests/test_delegation_records_hand_over_2545.py
  - guides/pr-endgame.md
  - CHANGELOG.md
dependencies: []
---

# Plan: an ignored assignment is not a hand-over (#2557)

GitHub accepts an assignment and assigns nobody when Copilot is off; GitLab Duo
refusals are swallowed. Both are recorded as handed over. The provider now says
whether the assignment happened, and only a shown one is recorded. Decided by
the manager on the owner's pre-approval of 2026-12-23.

Needs #2545 on the base branch first (#2533 is merged, `5a7e319c`). Move the
task branch to the current origin/dev before implementing. A tried diff of steps
3 and 4 applies to origin/dev (`179b80cc`) plus #2545 as drafted then (patch
sha256 `a773c6bd0c85`); it does not apply without #2545. A tried diff of step 1 applies to Factory `origin/main` (`2c2ca201`).

Steps 2 to 4 are one AIFactory PR. It waits for the hub PR of step 1 and does
not merge without the re-vendor: with today's providers `assign_to_user`
returns None, which counts, so the delegation half would be inert while the
guide says otherwise.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 only a shown hand-over counts | hub answer tests, test_an_ignored_assignment_is_no_hand_over, test_an_unknown_answer_still_counts, test_dispatch_needs_copilot_among_the_assignees | pre-merge |
| O2 the task says why | test_an_ignored_assignment_is_no_hand_over (409 text and task log), test_dispatch_route_says_why, test_a_refusal_after_the_planner_job_is_logged_once | pre-merge |
| O3 it can be handed over again or built here | test_an_ignored_assignment_is_no_hand_over (second try), test_delegation_can_be_turned_off, test_a_refused_resume_is_not_retried | pre-merge |

## Steps

1. Factory repository (Factory#4074), its own branch and PR, under that
   repository's gates.
   `shared/factory-github/providers/`:
   - `_github_json.py` `assign_actors` -> `bool`. False on empty assignees, no
     Copilot bot, no actor ids, no issue id. The mutation asks for
     `assignees(first: 20) { nodes { login } }` and
     `assignedActors(first: 20) { nodes { ... on Bot { login } ... on User { login } } }`
     on the Issue. `assignees` lists Users only by the schema, and Copilot is a
     Bot. With Copilot wanted, return whether `copilot` or `copilot-swe-agent`
     is among the logins of either, ignoring case; else True.
   - `github_provider.py`, `http_github_provider.py` `assign_to_user` -> `bool`,
     returning it.
   - `gitlab_provider.py`: `_trigger_duo_workflow` -> `bool | None` (any 2xx
     True; no token, 3xx, 4xx False; anything else None).
     `assign_to_user` returns it, True for plain users, False for none.
   - `protocol.py`: return type `bool | None` and docstring.
   - Tests: extend `tests/test_github_assign_to_user.py`, add
     `tests/test_gitlab_duo_answer.py`.
     → verify: `pytest tests/test_github_assign_to_user.py tests/test_gitlab_duo_answer.py tests/test_http_github_provider.py`
   Deps: none
   Traps: do not edit the vendored copy by hand.
   Skills: none
2. Copy the hub files at the step 1 merge commit over
   `apps/backend/runners/github/` and set `HUB_SHA` in
   `.github/workflows/factory-github-drift.yml`. This also brings hub changes
   since the pin `2c2ca201` (`gh_client.py`, Factory#4072).
   If another PR has bumped the pin past step 1 already, drop this step.
   → verify: the hub's `scripts/check_factory_github_drift.py`, run as the
   workflow runs it, passes.
   Deps: 1
   Traps: the pinned SHA must be on hub main.
   Skills: none
3. Add `tests/test_ignored_assignment_2557.py` first, then:
   - `services/delegation_runner.py`: add
     `HandOverRefusedError(SpecRoutingError)` and the text "Not handed over: the
     provider did not accept the assignment. Check that Copilot (GitLab: Duo) is
     switched on and that the token may start it, then press Start. To build it
     here instead, set metadata.enableDelegation to false with PUT
     /api/tasks/{task_id}; the portal has no control for this yet." In `_post_and_assign`:
     `assigned = handed_over or (await provider.assign_to_user(...) is not
     False)`; `NotImplementedError` leaves it False. When False, write the text
     with `TaskLogWriter(...).add_entry(spec_id, TaskPhase.PLANNING, "info", ..)`
     and raise, before any record. Record when `not handed_over`;
     `copilotAssigned` is True. In `continue_delegation` add
     `HandOverRefusedError` to the handler of `PlannerFailedError` (the log
     already says why, and "Resume it" is wrong here).
   - `services/copilot_dispatch_service.py`: add
     `AssignmentIgnoredError(RuntimeError)`; `dispatch` passes
     `--jq .assignees[].login` and raises it unless a login, without `[bot]` and
     ignoring case, is `copilot` or `copilot-swe-agent`.
   - `routes/execution.py` `dispatch_task_to_copilot`: for that error the
     `reason` / 502 detail is `str(exc)`, also written to the task log with
     `TaskLogWriter`; others stay `client_error(...)`.
   - `routes/task_models.py` `TaskMetadataUpdate`: `enableDelegation: bool |
     None = None`. `routes/tasks.py` `update_task`: add `"enableDelegation"` to
     `model_fields`, so `task_metadata.json`, which wins on read, agrees.
   - `tests/test_delegation_records_hand_over_2545.py`
     `test_a_failed_assignment_blocks_nothing`: also catch `HTTPException`.
   - `services/question_answers.py` `_admit_delivery`: on
     `delegation_runner.HandOverRefusedError` (local import, cycle) call
     `_finish_delivery`, then `park_and_announce`, and return. Otherwise the
     checker retries the resume with no end and assigns each time. The function
     needs `# noqa: PLR0912 - one branch per start outcome`.
   - CI ratchets strict ruff (`standards/ruff.toml`) per file: the new imports
     in `execution.py` are absolute `server.services...` with `# noqa: PLC0415`,
     and `enableDelegation` has `# noqa: N815`.
   → verify: `pytest tests/test_ignored_assignment_2557.py tests/test_delegation_records_hand_over_2545.py`
   Deps: 2 to merge (the tests mock the provider and can run before)
   Traps: tests need a temporary HOME. A mocked provider returning anything but
   `False` counts as assigned.
   Skills: none
4. `guides/pr-endgame.md`: replace the paragraph "Only an assignment the
   provider reports as failed records nothing ..." with the new rule, the 409 /
   502 answers (409 only for a request that hands over itself), how to build
   here, that a refused resume after answered questions is not retried, that a refusal after a planning Job is only
   in the task log, and that auto-fix does not take the issue up again. `CHANGELOG.md`: a bullet under
   Unreleased, Fixed. `routes/execution.py` `start_task` docstring: 409 when the
   delegation was not accepted. Regenerate the API description:
   `APP_DISABLE_AUTH=true python scripts/generate-openapi-spec.py`.
   → verify: the diff of `openapi.yaml` shows only the docstring and
   `enableDelegation`.
   Deps: 3
   Traps: do not edit `openapi.yaml` by hand.
   Skills: none

## Post-merge

1. After the deploy, delegate one task on a repository with Copilot on and see
   that it is reported delegated (the mutation answer is only tried with fakes).

## Tests

On origin/dev `179b80cc` plus #2545:

- `pytest tests/test_ignored_assignment_2557.py`: without the change 12 fail, 1
  pass; with it 13 pass.
- Hub tests of step 1 (with `test_http_github_provider.py`): 54 pass.
- 49 related files under `tests/`: 788 pass.
- 35 related files under `apps/web-server/tests`, with `-o asyncio_mode=auto` as
  CI runs them: 799 pass.
- With the hub files copied over the vendored ones (run before the
  `question_answers.py` change): 1430 pass, 3 skip; the drift checker reports OK.

## Rollback

Revert the PR. The pin returns with it. No data migration.

## Deviations

- `tests/test_git_providers_assign.py`: two stand-in answers became real `httpx.Response` objects, because the shared code now asks `is_success`; both now check the answer.
- `apps/web-server/openapi-optin.yaml` is generated from the same routes and changed with `openapi.yaml`.

## Evidence

- 1 red: `pytest tests/test_github_assign_to_user.py tests/test_gitlab_duo_answer.py` in the Factory repository (its pull request 4075) on main's code → 34 failed, 13 passed
- 1: `pytest tests/test_github_assign_to_user.py tests/test_gitlab_duo_answer.py tests/test_http_github_provider.py` in the Factory repository → 74 passed
- 2: `python check_factory_github_drift.py --canonical shared/factory-github --service apps/backend/runners/github` → matches the hub at 87ec3d76
- 3 red: `pytest tests/test_ignored_assignment_2557.py` with the new test on dev's code → 12 failed, 1 passed
- 3: `pytest tests/test_ignored_assignment_2557.py` → 13 passed
- 3: `pytest` on the tests/ files that name delegation, Copilot, Auto-Fix, the client or a provider → 1373 passed, 3 skipped, 2 failed on old stand-ins that are fixed since
- 3: `pytest` on apps/web-server/tests → 3025 passed, 1 skipped
- 4: guides/pr-endgame.md
- 4: CHANGELOG.md
- O1: `pytest tests/test_ignored_assignment_2557.py tests/test_git_providers_assign.py` → 21 passed
- O2: `pytest tests/test_ignored_assignment_2557.py` → 13 passed
- O3: `pytest tests/test_ignored_assignment_2557.py` → 13 passed

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] A 2xx other than 200 and 201 read as refused => fixed (apps/backend/runners/github/providers/gitlab_provider.py)
- agy-plan r1 F2 An empty entry in GitHub's answer raised => fixed (apps/backend/runners/github/providers/_github_json.py)
- agy-plan r1 F3 The guide lost an unrelated sentence => fixed (guides/pr-endgame.md)
- agy-plan r1 F4 Return paths without a hub test => fixed (plan/2026-12-25-2557-ignored-assignment.md)
- agy-plan r1 F5 Old pin and handler shape in the plan => fixed (plan/2026-12-25-2557-ignored-assignment.md)
- agy-diff r1: 0 findings
