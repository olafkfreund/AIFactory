---
status: approved
issue: 2401
spec: spec/2026-12-23-2401-from-issue-agent.md
tiers:
  1: "heavy — the field sits at a trust boundary and decides which provider is billed (security, money), whatever its size"
  2: "light — generated OpenAPI files, made by the repo's generator"
  3: "light — one documentation paragraph"
reviewers:
  - agy  # plan review, before approval: the field sits at a trust boundary and picks which provider is billed
  - agy  # diff review; a provider other than the implementer
files:
  - plan/2026-12-23-2401-from-issue-agent.md
  - apps/web-server/server/routes/from_issue.py
  - apps/backend/run_gates.py
  - apps/backend/phase_config.py
  - apps/web-server/server/services/agent_credential.py
  - apps/web-server/server/services/build_backend.py
  - tests/test_from_issue_agent.py
  - apps/web-server/openapi.yaml
  - apps/web-server/openapi-optin.yaml
  - docs/docs/environment-reference.md
dependencies: []
---

# Plan: an optional `agent` field on POST /api/tasks/from-issue (#2401)

The design below is copied from `spec/2026-12-23-2401-from-issue-agent.md`.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

**The field**

- `agent: Literal["claude", "codex", "antigravity"] | None = None`. The caller
  never sends a model, provider, flag or endpoint string.
- Without the field nothing changes: same metadata, same response keys.
- The server maps the agent to a model. `codex` is model `codex`.
  `antigravity` is model `antigravity`. `claude` is the tier's Claude model, so
  a hard build stays on `opus`.
- The agent is written as `execution.phase_models` for `planning`, `coding` and
  `qa_fixer`. `apply_execution_profile` turns that into `phaseModels`.
- The tier still sets skip_planning, review_tier, complexity and autonomy.

**No silent move to another provider**

- For every requested agent, a tier model that is not a Claude model (an Ollama
  low tier) becomes `sonnet` in `execution.model`. QA reviews on this model, so
  a Codex build keeps a reviewer from another provider.
- A task with `requestedAgent` gets no fallback model.
  `_retry_task_with_fallback_model` (`services/agent_credential.py`) returns
  `None`, logs the reason and sends it to the task log. The task then fails.
  This holds even if `model` in the metadata was changed later.
- A subtask `model` written by the planner is ignored when its provider is not
  `requestedAgent`. It is fixed in `RunGates.subtask_model`, which the serial
  and the parallel coder both use.

**Availability**

- Only `codex` and `antigravity` are checked. `claude` is always enabled. Its
  login comes from the profile pool and is checked by the build's own auth
  pre-flight (`AIFACTORY_AUTH_PREFLIGHT`).
- Enabled means `core.runtime_gating.is_runtime_enabled`
  (`AIFACTORY_RUNTIMES`). A bad value in that setting is a refusal, not a 500.
- Logged in means both of these. The web server passes
  `qa.independence.is_configured` (CLI on PATH, plus key or credential file).
  And the build receives a login
  (`build_backend.build_receives_login`, the stricter side wins).
- A local build inherits the web server's env and HOME, so the first test is
  enough.
- A Job build (`AIFACTORY_BUILD_BACKEND=kubejob`) gets only forwarded env names
  and files seeded from the `AIFACTORY_CLI_CREDS_SECRET` secret. `codex` needs
  `OPENAI_API_KEY` or `.codex/auth.json` with the secret set. `antigravity`
  needs `GEMINI_API_KEY`, `GOOGLE_API_KEY` or `.gemini/oauth_creds.json` with
  the secret set. `CODEX_API_KEY` is not forwarded, so it does not count. No new
  secret is forwarded.
- The check runs after the redelivery dedup. An existing task is returned
  unchanged, whatever `agent` the redelivery carries.

**Record and response**

- When `agent` is given: `requestedAgent` goes into `task_metadata.json`, and
  one `task.create` audit row is written with `details.agent`. As in
  `routes/tasks.py`, the row is written without a signed-in user too.
- When `agent` is given, the response has `agent`: the requested one on create,
  the stored `requestedAgent` (or null) on dedup, so CFactory#676 can compare.
  An older server returns no `agent` key.

Risks:

- For a Job build the web server cannot read the secret. It takes its own copy
  of the seeded file as the sign that the secret has it.
- A login check shows that a login exists, not that it still works. An expired
  login fails the build.
- The QA reviewer may still fail over to another enabled provider (#611). It is
  logged. It moves only the review, not the requested agent's work.

## Done when

Test names are in `tests/test_from_issue_agent.py`.

| Outcome | Proven by | When |
|---|---|---|
| O1 agent drives planning, coding, QA fix | `test_agent_drives_planning_coding_and_fixer`, `test_non_claude_tier_model_is_replaced`, `test_subtask_model_cannot_leave_the_agent`, `test_no_fallback_model_for_a_requested_agent` | pre-merge |
| O2 other values refused | `test_unknown_agent_is_refused` | pre-merge |
| O3 unavailable agent refused, nothing created | `test_unavailable_agent_creates_nothing`, `test_bad_runtimes_setting_is_a_refusal`, `test_login_must_reach_the_build`, `test_counted_login_names_are_forwarded_to_the_job` | pre-merge |
| O4 no field, no change | `test_absent_agent_changes_nothing` and `tests/test_from_issue_route.py` | pre-merge |
| O5 recorded and reported | `test_audit_entry_names_the_agent`, `test_audit_row_is_written_with_or_without_a_user`, `test_redelivery_returns_the_existing_task_and_its_agent` | pre-merge |

## Steps

1. Code and tests -> verify by the Tests command.
   - `server/routes/from_issue.py` (under `apps/web-server`): add the `agent`
     field, `_AGENT_MODELS`, `_require_agent_available` (call it after the
     dedup), `_apply_agent` (call it after `build_execution_block`), the
     `requestedAgent` flag and `audit_task_action` before `_start_build`, the
     agent name in the message, and the `agent` response key only when `agent`
     was sent.
   - `server/services/build_backend.py`: add `_LOGIN_ENV` and
     `build_receives_login`.
   - `server/services/agent_credential.py`: in
     `_retry_task_with_fallback_model`, stop for a task with `requestedAgent`.
   - `apps/backend/run_gates.py` `subtask_model`: drop a model whose provider is
     not `requestedAgent`.
   - `apps/backend/phase_config.py`: declare `requestedAgent` on
     `TaskMetadataConfig`.
   - Add `tests/test_from_issue_agent.py`.

   red: `pytest tests/test_from_issue_agent.py tests/test_from_issue_route.py --asyncio-mode=auto`
   before the code change -> 33 failed, 35 passed.
   Deps: none
   Traps: import `qa.independence`, `build_backend` and `phase_config` lazily in the route, like its other heavy imports
   Skills: none
2. Regenerate both OpenAPI files:
   `APP_DISABLE_AUTH=true python scripts/generate-openapi-spec.py` and again
   with `--opt-in` -> each diff is only the `agent` property.
   Deps: 1
   Traps: run with a temporary HOME; never edit the YAML by hand
   Skills: none
3. `docs/docs/environment-reference.md`, "Intake poller": one paragraph on the
   field, its values, the refusals, the Job login names, the `claude` model
   rule, the ignored subtask model, no fallback model, and the `agent` response
   key -> read it.
   `CHANGELOG.md` is not edited: it is written by the release commits.
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

1. Before CFactory#676 sends `codex` or `antigravity`, check that the
   deployment lists them in `AIFACTORY_RUNTIMES`, that the web server pod has
   their CLIs and logins, and, for Job builds, that the Jobs get them too.

## Tests

`pytest tests/test_from_issue_agent.py tests/test_from_issue_route.py --asyncio-mode=auto`
with a temporary HOME. Expected: 68 passed (37 new, 31 existing). On the old code
33 of the new tests fail.

Also run `tests/test_model_fallback_visible.py`,
`tests/test_build_backend_kubejob.py`,
`tests/test_env_passthrough_credentials.py` and
`tests/test_run_gates_snapshot.py` -> all pass.

## Rollback

Revert the commit. No migration and no setting. Tasks already created keep
their `phaseModels` and still run.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_from_issue_agent.py tests/test_from_issue_route.py` on the old code → 33 failed, 35 passed
- 1: `pytest tests/test_from_issue_agent.py tests/test_from_issue_route.py` → 68 passed
- 1: 64 root and 16 web test files that touch these modules → 1165 and 333 passed
- 1: `scripts/cq_ratchet.py`, ruff and mypy → 0 regressed
- 2: apps/web-server/openapi.yaml
- 2: apps/web-server/openapi-optin.yaml
- 3: docs/docs/environment-reference.md
- O1: `pytest tests/test_from_issue_agent.py -k "drives or replaced or subtask or fallback"` → passed
- O2: `pytest -k test_unknown_agent_is_refused` → passed
- O3: `pytest tests/test_from_issue_agent.py -k "unavailable or runtimes or login"` → passed
- O4: `pytest -k test_absent_agent_changes_nothing` → passed
- O5: `pytest tests/test_from_issue_agent.py -k "audit or redelivery"` → passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 [blocker] a requested agent can move to another provider after a failure => fixed (f84efb6403)
- agy-plan r1 F2 the audit row is lost without a signed-in user => rejected: the draft already wrote it, a test now proves it
- agy-plan r1 F3 a login counts at intake that a cluster build never receives => fixed (f84efb6403)
- agy-plan r1 F4 a bad AIFACTORY_RUNTIMES value could answer 500 => rejected: the draft already refused it, a test now proves it
- agy-plan r2: 0 findings
- agy-diff r1: 1 finding
- agy-diff r1 F1 intent and spec are not in files: => rejected: the check excepts the own workflow files of a task
