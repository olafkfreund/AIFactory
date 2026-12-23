---
status: draft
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

- `agent: Literal["claude", "codex", "antigravity"] | None = None`. The caller
  never sends a model, provider, flag or endpoint string.
- Fixed server-side map: `codex` -> model `codex`, `antigravity` -> model
  `antigravity`, `claude` -> the tier's Claude model (a hard build stays on
  `opus`), or `sonnet` when the tier's model is not a Claude one (Ollama low
  tier).
- The agent is written as `execution.phase_models` for `planning`, `coding`
  and `qa_fixer`; `apply_execution_profile` turns that into `phaseModels`.
- `execution.model` is left a Claude model. QA therefore reviews on Claude, so
  a Codex build keeps a reviewer from another provider. It also keeps
  `process_monitor`'s "non-Claude failed, retry on Sonnet" from replacing the
  requested agent: a failed Codex build fails.
- The tier still sets skip_planning, review_tier, complexity and autonomy.
- Availability, only for `codex` and `antigravity`, using what the code already
  does: enabled means `core.runtime_gating.is_runtime_enabled`
  (`AIFACTORY_RUNTIMES`; `providers.factory` enforces it at build time), logged
  in means `qa.independence.is_configured` (CLI on PATH plus key or
  credential file). `claude` is always enabled; its login comes from the
  profile pool and is checked by the build's own auth pre-flight
  (`AIFACTORY_AUTH_PREFLIGHT`), so intake does not check it.
- The check runs after the redelivery dedup: an existing task is returned
  unchanged, whatever `agent` the redelivery carries.
- A subtask-level `model` written by the planner, approved plan or not, is
  ignored when its provider is not `requestedAgent`. Fixed once, in
  `RunGates.subtask_model` (`apps/backend/run_gates.py`), which both the serial
  and the parallel coder use. Without it `"model": "haiku"` would move a codex
  build's subtask to Claude silently. Tasks without `requestedAgent` are
  unchanged.
- Both responses carry `agent`: the requested one on create, the existing
  task's stored `requestedAgent` (or null) on dedup, so CFactory#676 can
  compare. An older server drops the unknown field and returns no `agent` key.
- When `agent` is given: `requestedAgent` in `task_metadata.json`, and one
  `task.create` audit row with `details.agent`. No new audit row otherwise.

Risks:

- The login check reads the web server's own home and PATH. A deployment that
  gives CLI logins only to build Jobs would refuse `codex` and `antigravity`.
  It fails closed.
- `is_configured` shows that a login exists, not that it is still valid. An
  expired login fails the build.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 agent drives planning, coding, QA fix | `test_agent_drives_planning_coding_and_fixer`, `test_non_claude_tier_model_is_replaced`, `test_subtask_model_cannot_leave_the_agent` | pre-merge |
| O2 other values refused | `test_unknown_agent_is_refused` | pre-merge |
| O3 unavailable agent refused, nothing created | `test_unavailable_agent_creates_nothing` | pre-merge |
| O4 no field, no change | `test_absent_agent_changes_nothing` and `tests/test_from_issue_route.py` | pre-merge |
| O5 recorded and reported | `test_agent_drives_planning_coding_and_fixer`, `test_audit_entry_names_the_agent`, `test_redelivery_returns_the_existing_task_and_its_agent` | pre-merge |

## Steps

1. `apps/web-server/server/routes/from_issue.py`: add the `agent` field,
   `_AGENT_MODELS`, `_require_agent_available` (call it after the dedup),
   `_apply_agent` (call it after `build_execution_block`), the
   `requestedAgent` flag and `audit_task_action` before `_start_build`, the
   agent name in the response message, and `agent` in both responses (stored one
   on dedup). `apps/backend/run_gates.py` `subtask_model`: drop a model whose
   provider is not `requestedAgent`. `apps/backend/phase_config.py`: declare
   `requestedAgent` on `TaskMetadataConfig`. Add `tests/test_from_issue_agent.py`
   -> verify by the Tests command.
   Deps: none
   Traps: import `qa.independence` and `phase_config` lazily, like the other heavy imports in this module
   Skills: none
2. Regenerate both OpenAPI files:
   `APP_DISABLE_AUTH=true python scripts/generate-openapi-spec.py` and again
   with `--opt-in` -> each diff is only the `agent` property.
   Deps: 1
   Traps: run with a temporary HOME; never edit the YAML by hand
   Skills: none
3. `docs/docs/environment-reference.md`, "Intake poller": one paragraph on the
   field, its values, the refusals, the `claude` model rule, the ignored subtask
   model and the `agent` response key -> read it.
   `CHANGELOG.md` is not edited: it is written by the release commits.
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

1. Before CFactory#676 sends `codex` or `antigravity`, check that the
   deployment lists them in `AIFACTORY_RUNTIMES` and that the web server pod
   has their logins.

## Tests

`pytest tests/test_from_issue_agent.py tests/test_from_issue_route.py --asyncio-mode=auto`
with a temporary HOME. Expected: 50 passed. On the old code 16 of the new tests
fail.

## Rollback

Revert the commit. No migration and no setting. Tasks already created keep
their `phaseModels` and still run.

## Deviations

None yet.

## Evidence

## Review triage
