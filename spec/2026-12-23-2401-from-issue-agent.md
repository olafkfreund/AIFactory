---
status: approved
issue: 2401
intent: intent/2026-12-23-2401-from-issue-agent.md
---

# Spec: the `agent` field on POST /api/tasks/from-issue (#2401)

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

## Alternatives rejected

- `AIFACTORY_INTAKE_AGENT_MODELS` (the issue's suggestion): a new setting.
  `AIFACTORY_RUNTIMES` is already the deployment's allowlist.
- Setting `execution.model` to the agent: QA would default to the same provider
  and a failure would retry on Sonnet.
- Forwarding `CODEX_API_KEY` to Jobs: it widens what a build can read.
- A live credential probe at intake: `core/auth_preflight.py` has no Codex or
  Antigravity CLI probe.

## Risks

- For a Job build the web server cannot read the secret. It takes its own copy
  of the seeded file as the sign that the secret has it.
- A login check shows that a login exists, not that it still works. An expired
  login fails the build.
- The QA reviewer may still fail over to another enabled provider (#611). It is
  logged. It moves only the review, not the requested agent's work.

## Verification

Tests are in `tests/test_from_issue_agent.py`.

- O1: the phase models resolve to the agent; a tier model that is not Claude is
  replaced for all three agents; a foreign subtask model is ignored; a requested
  agent gets no fallback model.
- O2: unknown values fail request validation.
- O3: a disabled or logged-out agent gets 422 and nothing is written; local and
  Job builds are checked.
- O4: no new metadata or response keys without the field;
  `tests/test_from_issue_route.py` stays green.
- O5: metadata, the audit row with and without a user, and `agent` on create and
  dedup.
