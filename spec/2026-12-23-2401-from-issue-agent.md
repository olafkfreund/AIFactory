---
status: draft
issue: 2401
intent: intent/2026-12-23-2401-from-issue-agent.md
---

# Spec: the `agent` field on POST /api/tasks/from-issue (#2401)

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

## Alternatives rejected

- `AIFACTORY_INTAKE_AGENT_MODELS` (the issue's suggestion): a new setting;
  `AIFACTORY_RUNTIMES` is already the deployment's allowlist.
- Setting `execution.model` to the agent: QA would default to the same
  provider and a failure would retry on Sonnet.
- A live credential probe at intake: `core/auth_preflight.py` has no Codex or
  Antigravity CLI probe.

## Risks

- The login check reads the web server's own home and PATH. A deployment that
  gives CLI logins only to build Jobs would refuse `codex` and `antigravity`.
  It fails closed.
- `is_configured` shows that a login exists, not that it is still valid. An
  expired login fails the build.

## Verification

Tests are in `tests/test_from_issue_agent.py`.

- O1: the phase models resolve to the agent; a subtask model of another provider is ignored.
- O2: unknown values fail request validation.
- O3: a disabled or logged-out agent gets 422 and nothing is written.
- O4: no new metadata keys without the field; `tests/test_from_issue_route.py` stays green.
- O5: metadata, the audit row's action and `details`, and `agent` on create and dedup.
