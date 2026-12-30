---
title: Environment Variable Reference
sidebar_position: 5
---

# Environment Variable Reference

The complete, exhaustive list of every environment variable AIFactory reads —
required vars, config, feature flags, tuning knobs, and credentials. If a fresh
install "works here but breaks there", the cause is almost always a variable
set in one environment and missing in the other. This page is the single source
of truth for finding them.

For a shorter, opinionated tour of the feature flags that matter most, see the
[Configuration Reference](./configuration-reference). This page is the full
enumeration; that page is the highlights.

## How variables are read

AIFactory reads configuration from four distinct surfaces:

| Surface | Naming | Where it lives | Read by |
|---------|--------|----------------|---------|
| **Pydantic `Settings`** | `APP_`-prefixed | `apps/web-server/.env` or pod/Helm env | `apps/web-server/server/config.py` |
| **Direct `os.environ`** | unprefixed (e.g. `AIFACTORY_*`, provider keys) | process env, `apps/backend/.env`, `apps/web-server/.env` (loaded into `os.environ` at startup by `server/env_bootstrap.py`), or Helm env | modules across `apps/backend/` and `apps/web-server/server/` |
| **Per-project `.aifactory/.env`** | `AIFACTORY_*` / `DELEGATE_*` | the target repo being built | PR-endgame + deploy flags; override the host per project |
| **Frontend build env** | `VITE_`-prefixed | `apps/frontend-web` build (Vite) | baked into the static bundle at build time |

A field named `FOO` on the pydantic `Settings` class is set with `APP_FOO`.
Some variables (e.g. `DATABASE_URL`, `DEBUG`) are read **both** as an `APP_`
pydantic field and directly from `os.environ` elsewhere — set the unprefixed
form and, for the pydantic field, the `APP_`-prefixed form; both are noted below.

Booleans are truthy on `1` / `true` / `yes` / `on` (case-insensitive) unless
noted. Empty / unset means off / default.

:::note Authoritative source
Defaults and behaviour are verified against the code at time of writing. The
code is always the final authority — file paths are given for every variable so
you can confirm.
:::

## Control plane (web server)

Set via `APP_`-prefixed env (pydantic `Settings`). All read in
`apps/web-server/server/config.py` unless noted.

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `APP_HOST` | `0.0.0.0` | no | Bind address for the web server. |
| `APP_PORT` | `3101` | no | Listen port. |
| `APP_DEBUG` | `false` | no (on=debug) | Debug mode. It does not relax the `APP_DISABLE_AUTH` or wildcard-CORS boot guards; those have their own opt-ins (`APP_ALLOW_INSECURE_AUTH`, `APP_ALLOW_WILDCARD_CORS`). |
| `APP_API_TOKEN` | auto-generated | no | Admin bearer token. Auto-generated to `~/.aifactory/.token` (0600) on first run if unset. Also read directly as `APP_API_TOKEN` by intake/handoff clients. |
| `APP_LEGACY_SHARED_TOKEN_FULL_ACCESS` | `true` | no | Whether the shared `APP_API_TOKEN` has full access. When `false` it is not a deployment administrator and cannot register users. |
| `APP_DISABLE_AUTH` | `false` | no (on=bypass) | Bypass auth — every request treated as admin. Local dev only; the server refuses to bind a non-loopback host with this on unless `APP_ALLOW_INSECURE_AUTH`. |
| `APP_ALLOW_INSECURE_AUTH` | `false` | no (on=insecure) | Explicit opt-in to run `APP_DISABLE_AUTH` on a non-loopback host. Never set in production. Same name as PFactory/TFactory. |
| `APP_JWT_SECRET` | auto-generated | no | HMAC secret for JWTs. Persisted to `~/.aifactory/.jwt_secret` if unset so tokens survive restarts. |
| `APP_JWT_ACCESS_TOKEN_EXPIRE_MINUTES` | `15` | no | Access-token lifetime. |
| `APP_JWT_REFRESH_TOKEN_EXPIRE_DAYS` | `7` | no | Refresh-token lifetime. |
| `APP_JWT_ALGORITHM` | `HS256` | no | JWT signing algorithm. |
| `APP_SSL_ENABLED` | `false` | no | Serve HTTPS; generates a self-signed cert if no paths given. |
| `APP_SSL_CERTFILE` | `""` | no | Path to SSL certificate (with `APP_SSL_ENABLED`). |
| `APP_SSL_KEYFILE` | `""` | no | Path to SSL private key (with `APP_SSL_ENABLED`). |
| `DATABASE_URL` / `APP_DATABASE_URL` | `sqlite+aiosqlite:///<data>/data.db` | no | Primary database URL. Set Postgres here for multi-replica. Read directly in `server/database/engine.py`, `database/alembic/env.py`, `services/tenant_teardown.py`, `services/job_state_store.py`, `crypto/__main__.py`. |
| `DB_POOL_SIZE` | `2` | no | Main Postgres engine pool size; ignored for SQLite. |
| `DB_MAX_OVERFLOW` | `2` | no | Main Postgres engine connections above the pool size; ignored for SQLite. |
| `TEARDOWN_DB_POOL_SIZE` | `1` | no | Tenant teardown Postgres engine pool size; ignored for SQLite. |
| `TEARDOWN_DB_MAX_OVERFLOW` | `0` | no | Tenant teardown Postgres engine connections above the pool size; ignored for SQLite. |
| `DB_POOL_TIMEOUT` | `10` | no | Seconds both Postgres engines wait for a pooled connection; ignored for SQLite. |
| `APP_MIGRATIONS_AUTO_APPLY` | `true` | no | On boot run `alembic upgrade head`. Set false in K8s where a Helm Job migrates out-of-band. |
| `APP_PROJECTS_DATA_DIR` / `APP_PROJECTS_DATA_DIR` | data dir | no | Directory for project metadata + SQLite. Also read directly by `routes/copilot_mcp.py`. |
| `APP_BACKEND_PATH` | `../backend` | no | Path to `apps/backend`. Also the build-Job backend path (`build_backend.py`). |
| `APP_CORS_ORIGINS` | localhost:3000/3100/3101 | no | Allowed CORS origins; comma-separated lists and JSON arrays both parse; an empty value means no origins (unset keeps the defaults). `*` or `null` disables credentialed CORS (refuses boot unless `APP_ALLOW_WILDCARD_CORS`). |
| `APP_ALLOW_WILDCARD_CORS` | `false` | no | Explicitly permit a `*` or `null` CORS origin; credentialed CORS stays disabled. |
| `APP_DEFAULT_SHELL` | `/bin/bash` | no | Shell for the built-in terminal. |
| `APP_MAX_TERMINALS` | `20` | no | Max concurrent terminal sessions. |
| `APP_MAX_CONCURRENT_TASKS` | `5` | no | Global cap on concurrently running builds (RFC-0016 admission control); `<= 0` = unlimited. |
| `APP_AUTO_FIX_MAX_STARTS_PER_ROUND` | `3` | no | Most new issues one Auto-Fix poll, or one intake pass, starts per project; `0` starts none, a negative value stops startup. |
| `APP_DELEGATION_FOLLOW_INTERVAL_MINUTES` | `5` | no | Minutes between the server's checks on tasks handed to Copilot or Duo; `0` turns them off (an Auto-Fix poll still checks), a negative value stops startup. |
| `APP_AGENT_MONITOR_SYNC_INTERVAL` | `3.0` | no | Seconds between agent-monitor poll/sync ticks. |
| `APP_AGENT_MAX_CONTINUATION_ROUNDS` | `10` | no | Max auto-continue rounds for a finished-but-incomplete build. |
| `APP_REDIS_URL` | `""` | no | Redis for cross-replica WebSocket fan-out. Empty = in-process only (single replica). |
| `APP_REDIS_CHANNEL` | `aifactory:events` | no | Redis pub/sub channel (override for shared Redis). |
| `APP_CFACTORY_SEARCH_URL` | `http://cfactory.factory.svc.cluster.local:3111` | no | Cockpit base for federated command-palette (Cmd-K) search proxy (#149). |
| `APP_CFACTORY_READ_KEY` | `""` | no | Read-scoped cockpit key for federated search. Empty = feature off. |
| `APP_SKILLS_PATH` | (built-in) | no | Override path to the agent skills directory. Read in `services/skills_service.py`. |
| `APP_FILE_BROWSE_ROOTS` | `""` | no | Extra `os.pathsep`-separated roots the file browser may serve. Read in `routes/files.py`. |
| `APP_PROJECTS_DATA_DIR` | (data dir) | no | Copilot-MCP project data root fallback (`routes/copilot_mcp.py`). |

### Deployment administrators

These need a deployment administrator: deployment secrets and settings, host
installs and logins, server logs, cross-project search, terminals, typing into a
live agent console, opening a worktree in an IDE or terminal on the host, using
the host's GitHub account, and any host folder outside a registered project.

A deployment administrator is the shared `APP_API_TOKEN` (while it has full
access), or an active account whose own role is `admin` or `owner`.
Organization roles do not count. An API key counts only when its owner is such
an account and the key has the `admin` scope (REST calls also need `api`).
`api` or `task:merge` alone is not enough, and only a deployment administrator
can mint a key with `admin`. For SSO users the role
comes from `APP_OIDC_GROUP_TO_ROLE` or `APP_OIDC_DEFAULT_ROLE` (default
`member`, so map an admin group).

`POST /api/auth/register` is closed: it needs
`Authorization: Bearer <APP_API_TOKEN>`.

Secret-named settings (`...key`, `...token`, `...secret`, `...password`) show
administrators only their last four characters; saving that mask back keeps the
stored value. Other users get the declared, non-secret settings only.

Repositories are cloned with `core.symlinks=false`. A request also refuses a
symbolic link that leads out of a registered project or into its `.git`, in
older clones too.

**What this does not close.** A project member who may start agent runs, clone a
project or set its MCP commands can still have code run as the server user, and
that code can read the server's files and secrets. Only give accounts to people
you trust with the host. Closing this needs a separate sandbox.

**API keys and accounts.** A personal `acw_` key without the `admin` scope
cannot create or change organisations, members, roles, API keys, git
credentials or LLM endpoints, and cannot erase its owner. A key bound to an
organisation sees only that organisation in `GET /api/orgs` and
`GET /api/keys`. No key creates an organisation.

**Before you upgrade.** No existing API key has the administrator routes any
more. List the automation that needs them; its new `api` plus `admin` keys are
made after the restart below. Map an SSO admin group, or set `users.role` for
local administrators. Read the KMS note below and have a new
`KMS_FERNET_KEY` ready.

**After you upgrade**, in this order:

1. Stop the old pods and every running agent job, and suspend the audit anchor
   and teardown cron jobs. Registration stays open until the old pods are gone.
2. While nothing runs, with SQL: deactivate unknown accounts and check the known
   ones (role, email).
3. While nothing runs, on the volume: look through projects, settings, profiles,
   base URLs, env files, terminal sessions, the host account, and the `.git`
   config, hooks, attributes and symbolic links of existing clones for changes,
   and undo them. The loops that start with the server act on these files.
4. Still stopped: delete every API key
   (`DELETE FROM api_keys;`, which includes ownerless service keys), set a new
   `APP_API_TOKEN`, a new `APP_JWT_SECRET` and a new `KMS_FERNET_KEY`, run the
   KMS statements below.
5. Start the new version.
6. Only then enter all other secrets again, newly issued: provider keys, Claude
   and CLI logins, the GitHub token, git credentials, mail client secrets and
   service tokens. Create the new API keys.

**KMS note.** A new `KMS_FERNET_KEY` makes every stored secret unreadable.
There is no command that rewraps them: `python -m server.crypto rotate-root`
only rewraps the `kms_data_keys` table, which holds none of these. So, in
step 4:

```sql
DELETE FROM git_credentials;
DELETE FROM email_accounts;
DELETE FROM oidc_refresh_sessions;
UPDATE llm_endpoints SET api_key = NULL;
DELETE FROM project_settings;
UPDATE audit_signing_keys SET retired_at = CURRENT_TIMESTAMP
  WHERE retired_at IS NULL;
```

Sealed values in `settings.json` and the profile files then read as empty;
enter them again. Audit anchors signed before the change can no longer be
verified, so verify them before step 1. You may keep the old KMS key, and skip
these statements, only if `SELECT email, role, created_at FROM users;` shows no
account you do not know. That does not show what a known account read.

## Authentication & provider credentials

AIFactory is **OAuth-only by default** for Claude: any `ANTHROPIC_API_KEY` in
the environment is scrubbed from agents to prevent silent API billing. Read in
`apps/backend/core/auth.py`, `core/client.py`, `services/claude_token_pool.py`.

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `CLAUDE_CODE_OAUTH_TOKEN` | (none) | **yes** (Claude) | Claude Code OAuth token — the primary credential. Set via `claude setup-token`, the portal OAuth flow, or explicitly. Without it a build dies `No OAuth token found`. |
| `CLAUDE_CODE_OAUTH_TOKEN_POOL` | (none) | no | Newline/comma list of OAuth tokens for rotation/failover across replicas (`claude_token_pool.py`). |
| `ANTHROPIC_AUTH_TOKEN` | (none) | conditional | CCR/proxy bearer token for enterprise gateway setups. |
| `ANTHROPIC_BASE_URL` | Anthropic API | no | Override the Anthropic endpoint (local proxy / gateway / self-hosted). Read in `cli/utils.py`, `core/auth.py`. |
| `AIFACTORY_ALLOW_API_KEY` | off | no | Opt into direct `ANTHROPIC_API_KEY` auth (accepts the direct-billing path). Default OAuth-only. |
| `AIFACTORY_HEADLESS_PREFER_API_KEY` | off | no | In headless mode prefer an API key over OAuth when both present. |
| `ANTHROPIC_API_KEY` | (none) | conditional | Direct Anthropic key. Only honoured with `AIFACTORY_ALLOW_API_KEY`; also used by the Batch API helper (`core/batch.py`) and Graphiti. Otherwise scrubbed from agents. |
| `ANTHROPIC_MODEL` | (SDK default) | no | Model-name override passed through to the agent SDK. |
| `ANTHROPIC_DEFAULT_HAIKU_MODEL` | (SDK default) | no | Override the concrete model the `haiku` alias resolves to (`phase_config.py`). |
| `ANTHROPIC_DEFAULT_SONNET_MODEL` | (SDK default) | no | Override the `sonnet` alias model ID. |
| `ANTHROPIC_DEFAULT_OPUS_MODEL` | (SDK default) | no | Override the `opus` / `opus-1m` alias model ID. |
| `NO_PROXY` | (none) | no | Standard no-proxy list; SDK passthrough (usually with `ANTHROPIC_BASE_URL`). |
| `DISABLE_TELEMETRY` | (none) | no | Disable Claude SDK telemetry; SDK passthrough. |
| `DISABLE_COST_WARNINGS` | (none) | no | Suppress SDK cost warnings; SDK passthrough. |
| `API_TIMEOUT_MS` | (SDK default) | no | Agent SDK request timeout (ms); SDK passthrough. |

### Non-Claude provider credentials

Resolved by phase routing / `byo_llm` and forwarded to build Jobs only when
present. Read mainly in `apps/backend/phase_config.py`, `providers/*`,
`integrations/graphiti/config.py`.

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `OPENAI_API_KEY` | (none) | conditional | OpenAI key (QA/planner routing, Graphiti, changelog fallback). |
| `OPENAI_MODEL` | `gpt-5-mini` (Graphiti) | no | OpenAI model name (Graphiti LLM / OpenAI-compatible). |
| `OPENAI_EMBEDDING_MODEL` | `text-embedding-3-small` | no | OpenAI embedding model (Graphiti). |
| `OPENAI_COMPATIBLE_API_KEY` | (none) | conditional | Key for a generic OpenAI-compatible endpoint. |
| `OPENAI_COMPATIBLE_BASE_URL` | (none) | conditional | Base URL for the OpenAI-compatible endpoint. |
| `OPENAI_COMPATIBLE_MAX_TOKENS` | (provider default) | no | Max-tokens override for the OpenAI-compatible agent (`providers/openai_compatible_agentic.py`). |
| `OPENAI_COMPATIBLE_REASONING_EFFORT` | (provider default) | no | Reasoning-effort override for the OpenAI-compatible agent. |
| `AZURE_OPENAI_API_KEY` | (none) | conditional | Azure OpenAI key (Graphiti). |
| `AZURE_OPENAI_BASE_URL` | (none) | conditional | Azure OpenAI endpoint. |
| `AZURE_OPENAI_LLM_DEPLOYMENT` | `""` | no | Azure OpenAI LLM deployment name. |
| `AZURE_OPENAI_EMBEDDING_DEPLOYMENT` | `""` | no | Azure OpenAI embedding deployment name. |
| `GEMINI_API_KEY` | (none) | conditional | Google Gemini key (phase routing, CLI accounts). |
| `GEMINI_CLI_TRUST_WORKSPACE` | (none) | no | Gemini CLI workspace-trust passthrough for build Jobs. |
| `GOOGLE_API_KEY` | (none) | conditional | Google AI key (Graphiti, phase routing). |
| `GOOGLE_LLM_MODEL` | `gemini-2.0-flash` | no | Google LLM model (Graphiti). |
| `GOOGLE_EMBEDDING_MODEL` | `text-embedding-004` | no | Google embedding model (Graphiti). |
| `OPENROUTER_API_KEY` | (none) | conditional | OpenRouter aggregator key (Graphiti). |
| `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | no | OpenRouter base URL. |
| `OPENROUTER_LLM_MODEL` | `anthropic/claude-3.5-sonnet` | no | OpenRouter LLM model. |
| `OPENROUTER_EMBEDDING_MODEL` | `openai/text-embedding-3-small` | no | OpenRouter embedding model. |
| `VOYAGE_API_KEY` | (none) | conditional | Voyage AI embeddings key (Graphiti). |
| `VOYAGE_EMBEDDING_MODEL` | `voyage-3` | no | Voyage embedding model. |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | no | Ollama server URL (local/offline models). |
| `OLLAMA_API_URL` | (fallback of `OLLAMA_BASE_URL`) | no | Alternate Ollama URL var (`pfactory/tiers.py`). |
| `OLLAMA_API_KEY` | (none) | no | Ollama Cloud key; build-Job passthrough. |
| `OLLAMA_CLOUD_BASE_URL` | (none) | no | Ollama Cloud base URL; build-Job passthrough. |
| `OLLAMA_LLM_MODEL` | `""` | conditional | Ollama LLM model (required for Ollama LLM). |
| `OLLAMA_EMBEDDING_MODEL` | `""` | conditional | Ollama embedding model (required for Ollama embeddings). |
| `OLLAMA_EMBEDDING_DIM` | `0` | conditional | Ollama embedding dimension; must match the model. |
| `OPENCODE_DEFAULT_MODEL` | `""` | conditional | Model for the OpenCode agentic provider (`providers/opencode_agentic.py`). |
| `GH_TOKEN` / `GITHUB_TOKEN` | (none) | conditional | GitHub token for PR endgame, workspace fetch, testing (`providers/factory.py`, `runners/github/runner.py`). Required to open/merge PRs. With the GitHub App on, the server sets both itself and refuses to start if a PAT is present at boot. |
| `AIFACTORY_GITHUB_APP_ID` | (none) | no | GitHub App ID (#1671). All three `AIFACTORY_GITHUB_APP_*` vars or none. |
| `AIFACTORY_GITHUB_APP_INSTALLATION_ID` | (none) | no | Installation ID of the App on the target repos. |
| `AIFACTORY_GITHUB_APP_PRIVATE_KEY` | (none) | no | App PEM private key. Secret only; popped from the environment at boot. |
| `GITHUB_BOT_TOKEN` | (none) | no | Separate bot identity for GitHub actions (`runners/github/runner.py`). |
| `GITHUB_REPO` | (none) | conditional | Target repo for the GitHub runner CLI. |

### Recognized / scrubbed credentials

These are recognized as secrets and **blanked from the agent environment**
(`core/auth.py::_AGENT_ENV_DENY_EXACT`) so a prompt-injected build can't
exfiltrate them. Set them on the control plane only if a component genuinely
needs them (cloud/KMS SDKs); they never reach agents.

| Variable | Purpose |
|----------|---------|
| `GROQ_API_KEY`, `TOGETHER_API_KEY`, `MISTRAL_API_KEY`, `DEEPSEEK_API_KEY`, `LINEAR_API_KEY` | Additional provider/integration keys; recognized and scrubbed. |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN` | AWS credentials (boto3 / deploy); scrubbed from agents. |
| `GOOGLE_APPLICATION_CREDENTIALS` | GCP service-account path; scrubbed from agents. |
| `AZURE_CLIENT_SECRET` | Azure app secret; scrubbed from agents. |
| `APP_CFACTORY_READ_KEY`, `CONTEXT7_KEY`, `RAPIDAPI_KEY`, `LANGCHAIN_API_KEY`, `OPENAI_COMPATIBLE_API_KEY`, `S3_ACCESS_KEY` | Host keys scrubbed from agents (#1674). `OPENAI_COMPATIBLE_API_KEY` is restored for the runner via `RUNNER_KEEP`; `S3_ACCESS_KEY` is denied to agents and the in-pod runner (kubejob Jobs still receive both for `run.py`). |

Any host var whose name matches `SECRET|PASSWORD|PRIVATE_KEY|CREDENTIAL|_KMS|PASSPHRASE`
is also blanked generically.

## LiteLLM gateway & audit

Read in `providers/_gateway.py`, `phase_config.py`, `core/enforcement.py`,
`services/litellm_admin_client.py`, `services/llm_audit_hook.py`,
`providers/openai_compatible.py`.

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `LITELLM_GATEWAY_URL` | `""` | conditional | Route model calls through a LiteLLM gateway. Empty = direct providers. |
| `LITELLM_API_KEY` | `""` | conditional | Auth key for the LiteLLM gateway. |
| `LITELLM_MASTER_KEY` | `""` | conditional | Master key for LiteLLM admin operations. |
| `LITELLM_MASTER_KEY_WRAPPED` | `""` | no | KMS-wrapped master key (base64) unwrapped at runtime. |
| `LITELLM_AUDIT_SCRUB_OUTBOUND` | on | no | Scrub high-precision PII (SSN, email, phone, Luhn-checked CC) from the prompt BEFORE it is sent to the LLM provider (#320). On by default; kill-switch — set `false`/`0`/`no`/`off` to disable and restore audit-row-only redaction. |
| `LITELLM_AUDIT_EXTRA_PATTERNS` | `""` | no | Extra comma-separated regex patterns for the audit scrubber. |

### Model gateway (Factory#1959)

Read in `services/build_backend.py` (`build_job_env`). Chart: `modelGateway.*` (default off).

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `AIFACTORY_MODEL_GATEWAY_URL` | `""` | no | Base URL of the in-house model gateway. When set, build Jobs send the OpenAI-compatible plane through it: `OPENAI_COMPATIBLE_BASE_URL` becomes this URL and the direct `OPENAI_COMPATIBLE_*` and `OLLAMA_API_KEY` values are not forwarded. Empty = direct providers. |
| `AIFACTORY_MODEL_GATEWAY_TOKEN` | `""` | conditional | Bearer the gateway checks, forwarded as `OPENAI_COMPATIBLE_API_KEY`. Keep it in a Secret. If unset while the URL is set, a placeholder the gateway rejects is used, never a direct key. |
| `AIFACTORY_PHASE_ROUTES` | `off` | no | `on` makes a phase use the contract's `execution.phase_routes` class (`local`, `cheap`, `balanced`, `frontier`) as `openai-compatible:<class>`, which the model gateway resolves. Outranks `phaseModels`; `pinnedModel` and a control-plane fallback still win; the RFC-0011 difficulty floor raises the class (low `cheap`, medium `balanced`, hard `frontier`). Needs `AIFACTORY_MODEL_GATEWAY_URL`, a gateway `GATEWAY_ROUTES_PATH` covering the classes, `AIFACTORY_RUNTIMES=openai-compatible`, and `LITELLM_GATEWAY_URL` unset (otherwise it stays off). A class the gateway cannot resolve is rejected upstream. Under `AIFACTORY_MODEL_REGISTRY_ENFORCE=deny` the route model must be registered. The run-level `execution.route` is not consumed. |
| `GATEWAY_ROUTES_PATH` | `""` | no | Model gateway side (`apps/model-gateway`): path to a JSON object mapping a class to a model, e.g. `{"cheap": "qwen3:8b", "frontier": "gpt-oss:120b"}` (a mounted ConfigMap; re-read on every request). A request whose `model` is exactly a class name with an entry is rewritten to that model and the response carries `X-Model-Route: <class>`. Any other request, a missing or invalid file, or no path forwards the body unchanged with no header. |

### Auth-failure SIEM push (#2079)

Read in `services/audit_siem.py`, called from `auth.py` and `routes/auth_routes.py`. Chart: `auditSiem.*` (default off). Sends `{action: "auth.failure", reason, ip, source: "aifactory"}` to the OpenObserve stream that factory-gitops `security-alerts` counts; no token, password, email or request path. Delivery is background and best effort.

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `AIFACTORY_AUDIT_SIEM_URL` | `""` | no | OpenObserve base URL. Empty = off. |
| `AIFACTORY_AUDIT_SIEM_USER` | `""` | conditional | Ingest user. Off unless URL, user and password are all set. |
| `AIFACTORY_AUDIT_SIEM_PASSWORD` | `""` | conditional | Its password. Keep it in a Secret. |
| `AIFACTORY_AUDIT_SIEM_ORG` | `default` | no | OpenObserve organization. |
| `AIFACTORY_AUDIT_SIEM_STREAM` | `audit_chain` | no | Target stream. |

### Run transcripts and replicas (#2059)

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `AIFACTORY_TRANSCRIPT_SIGTERM_SECONDS` | `20` | no | Longest a Job spends uploading its transcript after SIGTERM before exiting 143. Keep it under the pod's termination grace. |
| `AIFACTORY_REPLICAS` | unset | no | Set by the chart to the control-plane replica count it can reach (autoscaling `maxReplicas`, else 1 with rmux, else `replicaCount`). Above 1 the server logs a warning: revert-PR idempotency is per process, so two replicas can open two reverts for one merge. |

## Model, agent & routing tuning

Read across `apps/backend/` (`routing_policy.py`, `core/model_config.py`,
`agents/*`, `prompts_pkg/prompts.py`, `spec/pipeline/agent_runner.py`,
`solo_mode.py`, `integrations/bmad/session_config.py`, `core/enforcement.py`).

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `AIFACTORY_ROUTING_POLICY` | `""` | no | Named per-phase model routing policy (`routing_policy.py`). |
| `AIFACTORY_ROUTE_RESOLUTION` | `off` | no | `off`, `shadow` or `on`. Resolves a contract route tier (`small`/`mid`/`frontier`) to a model from the catalog at `AIFACTORY_MODEL_CATALOG_PATH`, instead of the built-in tier map (Factory#1959). `shadow` logs the catalog pick and keeps the default. An unknown value counts as `off`. An explicit policy `tiers` map still wins. |
| `AIFACTORY_MODEL_CATALOG_PATH` | `""` | no | Path to an RFC-0014 `model-catalog.json` (for example a mounted ConfigMap). It is re-read on each resolution, so edits apply without a restart. If it is unset, unreadable or invalid, route resolution is inert. |
| `AIFACTORY_RUNTIMES` | `""` (only `claude`) | no (spend) | RFC-0014 operator allowlist of non-default runtimes — comma-separated (`codex`, `antigravity`, `ollama`, `ollama-cloud`), or `all`. `claude` is always on; the fan-out runtimes `claude-subagents` / `dynamic-workflow` multiply spend and must be named explicitly (never implied by `all`). A runtime also needs the contract's `execution.runtime` opt-in (`core/runtime_gating.py`). |
| `AIFACTORY_PROVIDER_FAILOVER` | (built-in chain) | no | Comma-separated provider failover order tried when the primary provider errors (`core/provider_failover.py`). Empty = default chain. |
| `AIFACTORY_PROVIDER_DEADLINE_S` | `900` | no | Total wall-clock budget (seconds) for a phase across all failover attempts (`core/provider_failover.py`). |
| `AUTO_BUILD_MODEL` | (built-in) | no | Default model for CLI auto-builds (`cli/main.py`). |
| `UTILITY_MODEL_ID` | (built-in) | no | Model for small utility completions (`core/model_config.py`). |
| `UTILITY_THINKING_BUDGET` | `""` | no | Thinking-token budget for the utility model. |
| `QA_LLM_PROVIDER` | `""` | no | Force the QA phase to a specific provider (`phase_config.py`). |
| `INSIGHT_EXTRACTION_ENABLED` | `true` | no (off disables) | Enable session-insight extraction (`analysis/insight_extractor.py`). |
| `INSIGHT_EXTRACTOR_MODEL` | (built-in) | no | Model used for insight extraction. |
| `AIFACTORY_SOLO_MODE` | off | no | Single self-directed agent for small jobs (token-saving). |
| `QUICK_MODE` | off | no | Shorter prompts / quick path (`prompts_pkg/prompts.py`, `spec/pipeline/agent_runner.py`). |
| `BMAD_SESSION_SEGMENTATION` | off | no | Per-story session segmentation for large tasks. |
| `USE_CLAUDE_MD` | off | no | Inject the repo `CLAUDE.md` into the agent context (`core/client.py`). |
| `AIFACTORY_ORG_CONTEXT` | off | no | Inject the repository's org context pack (CONTRIBUTING, CODEOWNERS, AGENTS.md, CLAUDE.md, PR and issue templates, ADRs) into the agent context as reference material. Claude sessions get it in the system prompt (`core/client.py`); every other provider gets it in front of the prompt (`providers/__init__.py`), Ollama and OpenAI-compatible endpoints (hosted ones too) with 16,000 bytes of file text instead of 64,000 (header and ADR titles come on top; OpenCode pointed at a local model still gets the full 64,000), and Copilot and OpenCode, which take the prompt on the command line, not at all when the two together are over 128,000 bytes (a warning is logged). While on it replaces the `USE_CLAUDE_MD` injection: `CLAUDE.md` is included even when `USE_CLAUDE_MD` is unset, is cut at 16,000 bytes, is redacted and tag-escaped, and appears under `# Project Context` instead of `# Project Instructions`. Build, spec, correction and PR review Jobs get the setting too. |
| `DELEGATE_BY_DEFAULT` | off | no | Delegate the coder phase by default (per-project `.aifactory/.env`). |
| `AIFACTORY_AGENT_STALL_TIMEOUT` | `600` | no | Seconds before an agent with no output is considered stalled. |
| `AIFACTORY_FIRST_TOKEN_TIMEOUT` | `120` | no | Seconds to wait for the agent's first token (`agents/session.py`). |
| `AIFACTORY_MAX_RATE_LIMIT_WAIT_SECONDS` | `3300` | no | Cap on backoff waiting out a provider rate limit (`agents/base.py`). |
| `AIFACTORY_GUARDRAIL_REPEAT_FAIL` | `5` | no | Repeated-failure count that trips the guardrail (`agents/guardrails.py`). |
| `AIFACTORY_GUARDRAIL_TOOL_FAIL_HALT` | `8` | no | Tool-failure count that halts the agent. |
| `AIFACTORY_GUARDRAIL_NOPROGRESS` | `5` | no | No-progress count that trips the guardrail. |
| `AIFACTORY_ACT_GUARDRAIL` | on | no | Anti-loop guardrail hook (`agents/act_loop_hooks.py`). On by default; set `off` (or `0`/`false`/`no`) to disable. |
| `AIFACTORY_RUN_TOKEN_CEILING` | `10000000` | no | Per-run token ceiling (input + output + cache writes, counted per build session). Passing it halts the build; the completion event carries `halt_reason: token_ceiling: ...`. `0` disables. |
| `AIFACTORY_MAX_TURNS` | `1000` | no | SDK `max_turns` for each agent session. |
| `AIFACTORY_CONTEXT_SUMMARY` | off | no | Enable rolling context summarization (`agents/context_summary.py`). |
| `AIFACTORY_MUTATION_LEDGER` | off | no | Record agent file mutations to a ledger (`agents/mutation_ledger.py`). |
| `AIFACTORY_TEST_EVIDENCE_GATE` | on (set to `off`/`0`/`false`/`no` to disable) | no | Honesty gate (`agents/test_evidence.py`). Two checks, both at `update_subtask_status(... "completed")`: (1) #851 — a test/verification subtask needs a real, non-failing test command recorded this build; (2) #1111 — a subtask naming an HTTP path needs at least one Python test mentioning that path which reaches the shipped app (imports an application entrypoint without building its own, or calls a live server), so a suite asserting against a `FastAPI()` built inside the test file no longer counts. Inert when the subtask names no HTTP path or no Python test mentions it. (3) #1123 — one post-merge gate (`agents/route_wiring.py`), run once at the trailing-gate step when every wave has merged, that imports the application entrypoint the repo's own tests name and asserts every HTTP path the plan promised resolves on the real app. No gate at all when the plan promises no HTTP path or no test names an entrypoint; reported `skipped` (never `passed`) when the app cannot be imported. |
| `AIFACTORY_SELF_HEAL` | off | no | **Off in all deployments today — merges are not security-scanned.** When on, the pre-merge gate blocks a merge with a high-severity finding **or** one that could not be scanned (scanner failure, unreadable diff), and the flag also enables review-tier gating and plan-artifact emission (`agents/self_heal_integration.py`, `core/worktree.py`, #1454). |
| `AIFACTORY_CLAUDE_ENFORCEMENT_ENABLED` | off | no | Enable per-org Claude enforcement (`core/enforcement.py`). |
| `AIFACTORY_CLAUDE_ENFORCEMENT_FAILURE_MODE` | `open` | no | `open` (fail-open) or `closed` (fail-closed) when enforcement can't decide. |
| `AIFACTORY_GRAPHIFY_ENABLED` | off | no | Opt into the Graphify code-graph MCP tool for the coder (`core/client.py`); forwarded to build Jobs. |
| `AIFACTORY_TEST_AGENT_CMD` | `""` | no | Override the agent command (test hook, `services/agent_service.py`). |
| `AIFACTORY_GIT_LOCK_TIMEOUT` | `120` | no | Seconds to wait for the per-repo git lock (`core/worktree.py`). |
| `DEFAULT_BRANCH` | auto-detect | no | Base branch for worktree creation (`core/worktree.py`, `cli/workspace_commands.py`). |
| `PROJECT_WORKSPACE_ROOT` | (data dir) | no | Root for project workspaces (`services/project_workspace_service.py`). |
| `CI` | runtime-detected | no | `true` selects non-interactive / CI reviewer behaviour (`cli/spec_commands.py`, `review/reviewer.py`). Also set in the fixed build-Job env. |
| `ENABLE_FANCY_UI` | `true` | no | Rich terminal UI vs plain text (`ui/capabilities.py`). |
| `FACTORY_SERVICE_NAME` | `the Factory` | no | Service name string in GitLab-provider messages. |
| `EMAIL_OAUTH_REDIRECT_URI` | (derived) | no | Override the email-integration OAuth redirect (`routes/email.py`). |

## Build backend & job-native scheduling

How `run.py` executes and what lets a build schedule on any node. Read in
`apps/web-server/server/services/build_backend.py`, `core/nix_env.py`,
`core/workspace_fetch.py`, `agents/gate_runner.py`.

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `AIFACTORY_BUILD_BACKEND` | `subprocess` | no | `subprocess` (in-pod asyncio) or `kubejob` (each build as its own k8s Job). Unknown values, and `kubejob` without `DATABASE_URL`, refuse agent launches (the server logs an error at startup). Unset in-cluster (`KUBERNETES_SERVICE_HOST` set) logs a warning that agents run unisolated. Auto-merge is held for every task unless this is `kubejob` and `DATABASE_URL` is set. |
| `AIFACTORY_SPEC_BACKEND` | `subprocess` | no | `subprocess` (spec creation runs in the web-server pod) or `kubejob` (spec creation runs as its own k8s Job, #1932). Any other value refuses spec creation; it never falls back to in-pod. `kubejob` needs `S3_*` object storage (the workspace is packed, no PVC is mounted). The Job gets no GitHub token, database URL, JWT secret or API token; it does get the model credentials a build Job gets (CLI logins, provider keys, and the GCP credential mount when `FACTORY_GCP_CREDS_SECRET` is set). Only an allowlist of spec files is fetched back. Set it in factory-gitops after a soak. |
| `AIFACTORY_REVIEW_BACKEND` | `subprocess` | no | `subprocess` (PR review and task clarification run in the web-server pod) or `kubejob` (each runs as its own k8s Job, 1800 s deadline, #1932 slice A4). Any other value refuses the session; it never falls back to in-pod. Needs `DATABASE_URL` and `S3_*` object storage. A PR review Job gets the project packed as its workspace and returns only `review_{N}.json` (8 MiB cap, JSON object); a clarification Job has no workspace, no GitHub token and no object-store key, and its answer is the Job log (64 KiB cap). Set it in factory-gitops after the spec Job soak. |
| `AIFACTORY_CORRECTION_BACKEND` | `subprocess` | no | `subprocess` (apply-correction runs the QA fixer in the web-server pod, refused with 409 under `AIFACTORY_FORBID_INPOD_AGENTS`) or `kubejob` (the fixer runs as its own k8s Job, 1800 s deadline, #2116). Any other value, or a failed dispatch, is a 503; it never falls back to in-pod. Needs `DATABASE_URL`, `S3_*` object storage and scoped Job S3 credentials (`AIFACTORY_SCOPED_JOB_S3`). The Job gets a clone of the project's committed state plus the spec's top-level files and no GitHub token; its changes return as a file set (500 entries, 8 MiB, no `.git`/`.aifactory` paths, no symlinks) that is applied all-or-nothing, and rejected when a local file changed since dispatch. The outcome is in `handback_job_result.json` in the spec dir. |
| `AIFACTORY_FORBID_INPOD_AGENTS` | unset (off) | no | When truthy, in-pod agent spawns (spec creation, builds, PR review, clarification) are refused; only Jobs may run agents (#1932). Also refused (#2095 slice D): insights chat and generate-task, changelog generation, AI merge-conflict resolution, and `POST /tasks/{id}/apply-correction` (also what the portal's Request Changes calls; it shows the 409). See [Refused in production](#refused-in-production-slice-d). The settings probe runs `--version` and `pgrep`, not an agent, so it is not covered. `AIFACTORY_LOCAL_DEV=1` re-allows them for local development. Turn it on in factory-gitops only after the spec, build, PR-review and clarification Jobs have soaked. |
| `AIFACTORY_IMAGE` | (built-in) | no | Running image; fallback build-Job image when `AIFACTORY_BUILD_IMAGE` unset. |
| `AIFACTORY_BUILD_IMAGE` | (unset) | no | Override the image for the `kubejob` build Job only. Point at a `:sha-<short>-nix` tag for in-image Nix. |
| `AIFACTORY_PACK_WORKSPACE` | off | no | Pack `/work` to object storage and unpack in the Job (removes the workspace node-pin). |
| `AIFACTORY_SCOPED_JOB_S3` | off | no | Give each build/spec Job short-lived MinIO STS credentials limited to its own task's object prefixes instead of the bucket-wide `S3_ACCESS_KEY`/`S3_SECRET_KEY` (#2023). Needs `S3_STS_ACCESS_KEY` and `S3_STS_SECRET_KEY` (a non-root MinIO user, control plane only); STS failure refuses the dispatch. The shared graphify cache is not reachable from a scoped Job. |
| `AIFACTORY_PACKED_NIX_IN_IMAGE` | off | no | Gate Jobs resolve `/nix` from the image instead of the Nix-store PVC (removes the last node-pin). Forwarded into the build Job (#1736). |
| `WORKSPACE_URI` | `""` | conditional | Object-storage URI the Job unpacks `/work` from (set by the pack path; `core/workspace_fetch.py`). |
| `AIFACTORY_DATA_ROOT` | `/home/nonroot/.aifactory` | no | Data PVC mount root; used to compute worktree subPaths and sandbox mounts. |
| `AIFACTORY_SANDBOX_NAMESPACE` | `factory` | no | K8s namespace the build Job runs in. |
| `AIFACTORY_BUILD_SA` | `aifactory-sandbox` | no | ServiceAccount for the build Job. |
| `AIFACTORY_JOB_SA` | `AIFACTORY_BUILD_SA` | no | ServiceAccount for spec, apply-correction, PR-review and clarification Jobs; falls back to `AIFACTORY_BUILD_SA`. |
| `AIFACTORY_BUILD_DEADLINE_SECONDS` | `21600` (6h) | no | Active-deadline for the build Job. |
| `AIFACTORY_JOB_TTL_SECONDS` | `300` | no | `ttlSecondsAfterFinished` for build, spec, review and apply-correction Jobs (failed ones too), so a finished pod stays inspectable. Recommended `600`; above `3600` is clamped, invalid values fall back to `300`. |
| `AIFACTORY_JOB_RETAIN_MAX` | `20` | no | Orphan sweep keeps at most this many finished Jobs and deletes the longest-finished above it (overrides the TTL; honours `AIFACTORY_JOB_SWEEP_DRY_RUN`). Finished Jobs are no longer age-swept. |
| `AIFACTORY_SANDBOX_REPO_PVC` | `aifactory-data` | no | PVC holding the repo/worktree (co-mounted into the Job). |
| `AIFACTORY_NIX_STORE_PVC` | `""` | no | Warm Nix-store PVC that gate Jobs mount (seeded from the image). Forwarded into the build Job; the build Job itself never mounts it (#1736). |
| `AIFACTORY_CLI_CREDS_SECRET` | `""` | no | K8s Secret name holding CLI credentials mounted into the build Job. |
| `APP_BACKEND_PATH` | `/home/projects/MagesticAI/apps/backend` | no | Backend path inside the build Job. |
| `AIFACTORY_AGENT_COMMIT_TRAILERS` | off | no | Add `Agent-Identity`, `Autonomy-Tier` and `Originator` git trailers to factory commits and squash-merge bodies, and the `Authored by agent` / `Originator` lines to the auto-PR body (#2062), from the spec's `requirements.json` (Factory#1960). Forwarded into the build Job, where the safety-net and wave commits run. |

### Build-Job env allowlist (`_PASSTHROUGH_BUILD_ENV`)

A `kubejob` build runs in a fresh pod. `build_job_env()` seeds it with a
**fixed** non-interactive env plus a **passthrough allowlist** — control-plane
vars are forwarded **only when present**, in env (never argv). Anything not on
the allowlist (notably `ANTHROPIC_API_KEY` and control-plane secrets) never
reaches the Job.

Fixed env always set: `PYTHONUNBUFFERED=1`, `PYTHONIOENCODING=utf-8`,
`CLAUDE_CODE_ENTRYPOINT=cli`, `CI=true`, plus `CLAUDE_CODE_OAUTH_TOKEN` (the
pooled token).

Forwarded when present: `ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`,
`ANTHROPIC_MODEL`, `ANTHROPIC_DEFAULT_HAIKU_MODEL`,
`ANTHROPIC_DEFAULT_SONNET_MODEL`, `ANTHROPIC_DEFAULT_OPUS_MODEL`, `NO_PROXY`,
`DISABLE_TELEMETRY`, `DISABLE_COST_WARNINGS`, `API_TIMEOUT_MS`, `GITHUB_TOKEN`,
`GH_TOKEN`, `OPENAI_API_KEY`, `OPENAI_COMPATIBLE_API_KEY`,
`OPENAI_COMPATIBLE_BASE_URL`, `GEMINI_API_KEY`, `GEMINI_CLI_TRUST_WORKSPACE`,
`GOOGLE_API_KEY`, `OLLAMA_API_KEY`, `OLLAMA_CLOUD_BASE_URL`, `S3_ENDPOINT`,
`S3_BUCKET`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_REGION`,
`AIFACTORY_GRAPHIFY_ENABLED`, `AIFACTORY_AGENT_COMMIT_TRAILERS`.

The `S3_*` namespace is what the Job-side `core/artifact_store` reads to
reconstitute a packed workspace (not `AWS_*`). All
forwarded only when non-empty.

## Execution mode & parallelism

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `AIFACTORY_INTAKE_PARALLEL` | off | no | Fleet default: unlabelled issue-intake builds run parallel waves. Per-issue labels win. |
| `AIFACTORY_INTAKE_WORKERS` | (unset) | no | Worker cap for parallel intake builds; unset uses the coder default (3). |

`run.py --parallel` / `--workers N` are CLI flags, not env vars. Per-issue
labels (`factory:parallel`, `factory:serial`, `factory:workers=N`) are covered
in the [Configuration Reference](./configuration-reference#parallel-execution-for-intake-builds).

## Intake poller

Read in `apps/web-server/server/services/intake_poller.py`,
`apps/backend/intake/*`, `routes/from_issue.py`.

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `AIFACTORY_INTAKE_POLLER` | off | no | Enable the background issue-intake poller. |
| `AIFACTORY_INTAKE_REPOS` | `""` | conditional | JSON list of watched repos that have no `.factory.yml` (see Repo onboarding below): `[{"provider": "github", "repo": "owner/name", "project_id": "<AIFactory project id>"}]`. `base_branch` and `change_mode` are optional per entry. |
| `AIFACTORY_INTAKE_WEBHOOK_SECRET` | (unset) | no | HMAC secret for the GitHub webhook `POST /api/intake/webhook/github`, which answers 404 while it is unset. A signed `installation` or `installation_repositories` event, or a push to the default branch that changes `.factory.yml`, starts discovery early. |
| `AIFACTORY_INTAKE_INTERVAL_S` | `30` | no | Poll interval (min 5s). |
| `AIFACTORY_INTAKE_REQUEUE_AFTER_S` | `600` | no | Requeue a stuck in-flight issue after N seconds (min 60). |
| `AIFACTORY_INTAKE_DB` | (data dir) | no | Override the processed-issue store path (`intake/processed_store.py`). |
| `AIFACTORY_INTAKE_AUTO_HANDOFF` | off | no | Auto-hand off to the next stage after an intake build (`routes/from_issue.py`). |
| `AIFACTORY_TOKEN` | (none) | conditional | AIFactory API token for the poller's own calls (falls back to `APP_API_TOKEN`). |
| `AIFACTORY_URL` | `""` | conditional | AIFactory base URL for poller callbacks. |
| `PFACTORY_TOKEN` | (none) | no | PFactory token for ingest (falls back to `APP_API_TOKEN`). |
| `PFACTORY_INGEST_URL` | `""` | no | PFactory ingest endpoint the poller posts to. |

**Repo onboarding.** With the poller on, a GitHub repository is watched as soon
as its default branch has a valid `.factory.yml` in the root. No restart is
needed: it is picked up within about 5 minutes. The file on any other branch is
ignored.

```yaml
version: 1                          # required
project: <AIFactory project id>     # required: gets this repository's issues
base_branch: dev                    # optional: builds start from it and PRs target it
change_mode: migration              # optional
```

`tiers`, `approvers`, `verify_lane`, `secret_refs` and `docs` are also accepted
and checked, but have no effect yet. Any other key makes the file invalid. The
project must be bound to the repository and its credential needs read access to
the contents. A file that is invalid, or names another project, onboards
nothing; the log says why, once. For a repository that is also in
`AIFACTORY_INTAKE_REPOS`, a valid file wins. GitLab, Azure DevOps and GitHub
Enterprise repositories need the variable.

One pass starts at most `APP_AUTO_FIX_MAX_STARTS_PER_ROUND` issues per project
(default 3, `0` starts none), oldest first; the rest wait for the next pass,
`AIFACTORY_INTAKE_INTERVAL_S` later. A pass is skipped for a project while an
Auto-Fix round holds its lock. While the repo Auto-Fix lists is watched,
Auto-Fix polls leave its `factory:<tier>` issues to the poller; one the poller
marked `factory:failed` needs a manual Start, or removal of its tier label. The
limit is per pass in each replica. Each pass reads up to 1000 open issues per
watched GitHub repo (about 10 API requests), so watch the token's rate limit
when a repo has many open issues or the interval is short. On GitLab and Azure
DevOps a pass sees only the newest 100 open issues, so older ones are not
started. If the oldest issues, up to the limit, keep failing transiently, nothing
newer starts: the log shows `intake transient failure on <repo>#<number>`. Fix
the failure or remove their tier label.

`POST /api/tasks/from-issue` takes an optional `agent`: `claude`, `codex` or
`antigravity` (any other value is a 422). It runs that build's planning, coding
and QA-fix phases on the agent; the tier still sets planning, review and
autonomy, and QA stays on the Claude model. `codex` and `antigravity` must be in
`AIFACTORY_RUNTIMES` and logged in, or the request is refused with 422
`agent_unavailable`; no other provider is substituted. A build that runs as a
Kubernetes Job needs `OPENAI_API_KEY` or the seeded `codex-auth.json` for
`codex` (`CODEX_API_KEY` is not forwarded), and `GEMINI_API_KEY`,
`GOOGLE_API_KEY` or the seeded `gemini-oauth_creds.json` for `antigravity`.
`claude` uses the tier's Claude model (`sonnet` when the tier's model is not a
Claude one). A subtask `model` in the plan that belongs to another agent is
ignored, and a task with a requested agent gets no fallback model: it fails with
the reason in its log. A redelivered issue returns the existing task unchanged.
When the request carries `agent`, the response does too: the one the task was
created with, or null. Compare it with what you sent.

An issue has one task. From-issue, the intake label, GitHub import and Auto-Fix
find the specs made by any of them or by `POST /api/tasks` with
`githubIssueNumber`. A spec of another repository or provider does not count,
except that a manual Auto-Fix start and the Auto-Fix round take a spec folder
named for the issue unless its repository is one intake watches (it may be a
renamed one). A spec whose Auto-Fix start failed before any build does not count
for from-issue or the intake label.
`POST /api/tasks` itself does not check and always creates a task, and so do the
create-and-run and from-plan routes and a project's create-task route.

An imported card that was never built is built in place. The request's tier sets
the model and planning; a card that asks for plan review still waits for it. The
build uses the card's title and description as saved at import (or edited
since), not the issue's current text. A card with a saved status or a build
record is returned as it is.

A task that Auto-Fix or `POST /api/tasks` created but never built also counts:
the intake label does not build it. Press Start on the task.

A redelivery also starts the build when the first start failed and left no
record of it (no job row past admission, log, plan or card status). It uses the
stored agent, tier and base branch. It answers 503 while another request is
starting the same build, and 409 when an earlier start ended without a record.
A build that ran, runs, waits, was stopped or waits for plan approval is never
started again; use Start. When a kubejob Job create gets no clear answer, the
card waits in human review: check the cluster for the Job, then press Start.

`GET /api/health` reports the poller as `intake`: `enabled`, `watched` (repos in
the list) and `missing_projects` (watched repos whose project no longer exists).
Issues in those repos are not picked up. The server log names them once, when it
first notices.

## PR endgame, deploy & Copilot

Read in `apps/web-server/server/services/pr_endgame.py`,
`services/merger.py`, `server/main.py` (merger sweep startup),
`services/copilot_dispatch_service.py`, `routes/github.py`. These are commonly
set per-project in `.aifactory/.env`.

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `AIFACTORY_AUTO_PR` | off | no | Auto-open a PR on a clean build. |
| `AIFACTORY_AUTO_MERGE` | off | no | Auto-merge after the reviewer approves (requires `AIFACTORY_AUTO_PR`). |
| `AIFACTORY_PR_REVIEWER` | `aifactory` | no | Which review gates merge: `aifactory`, `copilot`, or `any`. |
| `AIFACTORY_AUTO_DEPLOY` | off | no | Deploy-then-verify to AWS App Runner on a clean build, then tear down. |
| `AIFACTORY_COPILOT_DISPATCH_ENABLED` | off | no | Enable GitHub Copilot dispatch for reviews. |
| `AIFACTORY_MERGER_SWEEP` | off | no | Periodic merger sweep: sync task status to PR state and, where `AIFACTORY_AUTO_PR` is on for the project, push and open PRs for finished work with no PR. See `guides/pr-endgame.md`. |
| `AIFACTORY_MERGER_SWEEP_DRY_RUN` | `true` | no | Report-only unless exactly `false`. |
| `AIFACTORY_MERGER_SWEEP_INTERVAL_S` | `900` | no | Seconds between sweep ticks. |

## Completion events & outbox

RFC-0001 PARR spine. Read in `apps/web-server/server/services/completion.py`,
`services/outbox.py`. Best-effort — a missing target never breaks a build.

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `AIFACTORY_COMPLETION_WEBHOOK` | (none) | no | URL to POST normalized completion events (cockpit ingress `:3111/api/events`). |
| `AIFACTORY_COMPLETION_WEBHOOK_TIMEOUT` | `5` | no | Timeout (seconds) for the completion webhook. |
| `AIFACTORY_COMPLETION_SENTINEL` | off | no | Also write `<spec_dir>/COMPLETED.json` on completion. |
| `AIFACTORY_COMPLETION_OUTBOX` | off | no | Enable the durable completion outbox (retry queue). |
| `AIFACTORY_COMPLETION_OUTBOX_DB` | (data dir) | no | Override the outbox DB path. |
| `AIFACTORY_EVENT_SOURCE` | `/aifactory` | no | CloudEvents `source` for emitted events. |
| `AIFACTORY_WORKER_PROGRESS_INTERVAL_S` | (built-in) | no | Interval for worker progress heartbeat events. |

## MCP control plane

Read in `apps/web-server/server/mcp_remote/*`, `routes/copilot_mcp.py`,
`apps/backend/mcp_server/*`, `agents/tools_pkg/http_client.py`,
`core/mcp_credentials.py`, `agents/tools_pkg/mcp_catalog.py`.

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `AIFACTORY_MCP_REMOTE_ENABLED` | off | no | Expose the HTTP+SSE MCP server at `/api/mcp-remote/sse`. |
| `AIFACTORY_MCP_LOOPBACK_URL` | `http://localhost:3101` | no | Loopback URL MCP tools call back into. |
| `AIFACTORY_MCP_SECRET` | `""` | conditional | Shared secret for the Copilot MCP endpoint. |
| `AIFACTORY_MCP_KEY` | `""` | no | Scoped MCP key (`acw_`) the agent HTTP client presents. |
| `AIFACTORY_TENANT` | _(unset)_ | no | Tenant the agent HTTP client (stdio MCP) sends as `X-Tenant-Id`. Set it when the server runs with `AIFACTORY_MULTI_TENANT` and your projects are not in the default tenant; unset means the default tenant. |
| `AIFACTORY_API_URL` | `http://localhost:3101` | no | Base URL the agent tools call the web server on. |
| `AIFACTORY_API_TOKEN_FILE` | `~/.aifactory/.token` | no | File the agent tools read the API token from. |
| `AIFACTORY_SPEC_DIR` | (none) | no | Spec directory the MCP server serves (`mcp_server/aifactory_server.py`). |
| `AIFACTORY_PROJECT_DIR` | (cwd) | no | Project directory for the MCP server (falls back to `CLAUDE_PROJECT_DIR`). |
| `GCP_MCP_ENDPOINT` | (built-in default) | no | Endpoint for the GCP MCP catalog tool. |
| `GRAPHITI_MCP_URL` | (none) | conditional | Enables the Graphiti MCP memory tool when set (`agents/tools_pkg/models.py`, `core/client.py`). |

## Live Console (rmux)

Read in `apps/web-server/server/rmux/*`.

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `AIFACTORY_RMUX_ENABLED` / `APP_RMUX_ENABLED` | off | no | Enable the streaming rmux Live Agent Console. |
| `AIFACTORY_RMUX_PANES_DIR` | (data dir) | no | Writable directory for rmux FIFO panes. |

## Security & sandbox

Read in `apps/web-server/server/services/sandbox.py`,
`apps/backend/agents/gate_runner.py`, `agents/coder.py`, `core/client.py`,
`runners/ai_analyzer/claude_client.py`, `project/models.py`, `security/egress.py`.

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `AIFACTORY_BASH_SANDBOX` | on | no | Gate the bubblewrap syscall sandbox; set off where bwrap can't mount `/proc`. |
| `AIFACTORY_AGENT_SANDBOX` | `off` | no | OS-level agent sandbox mode (`services/sandbox.py`). |
| `AIFACTORY_AGENT_SANDBOX_PIDNS` | off | no | Opt into a private PID namespace for the sandbox. It does not make a host count as isolated for auto-merge while `run.py` in the sandbox carries the server's environment (#1680). |
| `AIFACTORY_SANDBOX_BACKEND` | `docker` | no | Gate-runner sandbox backend (`docker` / `nixjob`). |
| `AIFACTORY_SANDBOX_GATES` | off | no | Run agent gates inside the sandbox. |
| `AIFACTORY_SANDBOX_IMAGE` | `""` | no | Image for sandboxed gate runs. |
| `AIFACTORY_SANDBOX_NETWORK` | `none` | no | Network mode for the sandbox. |
| `AIFACTORY_SANDBOX_REPO_PVC` | `aifactory-data` | no | Repo PVC for sandboxed gate runs. |
| `AIFACTORY_REPO_LINT_GATE` | off | no | Run the target repo's CI linters (ruff, flake8, ktlint) as blocking trailing gates and name them in the planner prompt (#1742). |
| `AIFACTORY_EXTRA_ALLOWED_COMMANDS` | `""` | no | Extend the dynamic command allowlist (`project/models.py`). |
| `AIFACTORY_EGRESS_POLICY` | `off` | no | Agent egress policy mode (`security/egress.py`). |
| `AIFACTORY_EGRESS_ALLOWED_HOSTS` | `""` | no | Allowed egress hosts when the egress policy is on. |
| `AIFACTORY_INJECTION_SCAN` | `on` | no (fail-closed) | Prompt-injection content-scan gate mode: `on` / `warn` / `off`. Unrecognised values resolve to `on` so a typo can't silently disable it (`security/content_scan.py`). |
| `AIFACTORY_AUTH_PREFLIGHT` | `warn` | no | Provider-credential pre-flight check before a run: `off` / `warn` / `enforce` (`core/auth_preflight.py`). |
| `METRICS_SCRAPE_TOKEN` | `""` | no | Bearer token gating the `/metrics` scrape endpoint (`observability/metrics.py`). |

## Identity providers (OIDC / SAML / SCIM / email OAuth)

Read in `apps/web-server/server/oidc/*`, `saml/*`, `scim/*`,
`identity_providers.py`, `routes/oidc_routes.py`, `_get_email_oauth_credentials.py`.

### OIDC

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `APP_OIDC_ENABLED` | off | no | Enable OIDC login. |
| `APP_OIDC_ISSUER_URL` | (none) | conditional | OIDC issuer URL (required when enabled). |
| `APP_OIDC_CLIENT_ID` | (none) | conditional | OIDC client ID. |
| `APP_OIDC_CLIENT_SECRET` | (none) | conditional | OIDC client secret. |
| `APP_OIDC_PROVIDER` | `keycloak` | no | Provider preset (`oidc/presets.py`). |
| `APP_OIDC_SCOPE` | preset default | no | OIDC scopes. |
| `APP_OIDC_REDIRECT_URI` | (derived) | no | Override the OIDC redirect URI. |
| `APP_OIDC_POST_LOGIN_REDIRECT` | `/` | no | Post-login redirect path. |
| `APP_OIDC_POST_LOGOUT_REDIRECT` | `/` | no | Post-logout redirect path. |
| `APP_OIDC_DEFAULT_ROLE` | `member` | no | Role assigned to new OIDC users. |
| `APP_OIDC_GROUP_TO_ROLE` | `""` | no | JSON map of IdP groups to roles. |
| `APP_OIDC_REALM_OMITS_EMAIL_VERIFIED` | off | no | Create new users when the IdP sends no `email_verified` claim (Microsoft Entra ID). |
| `APP_OIDC_DEFAULT_ORG_SLUG` | `default` | no | Default org slug for provisioned users. |
| `APP_OIDC_DEFAULT_ORG_NAME` | `Default Organization` | no | Default org display name. |
| `APP_OIDC_USERINFO_CACHE_TTL_S` | (built-in) | no | TTL for cached OIDC userinfo. |
| `OIDC_DISPLAY_NAME` | `OIDC (default)` | no | Login-button label (`identity_providers.py`). |

### SAML

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `SAML_ENABLED` | off | no | Enable SAML SSO. |
| `SAML_IDP_NAME` | `saml` | no | Internal IdP identifier. |
| `SAML_IDP_DISPLAY_NAME` | (= name) | no | Login-button label. |
| `SAML_SP_ENTITY_ID` | `""` | conditional | Service-provider entity ID. |
| `SAML_ACS_URL` | `""` | conditional | Assertion Consumer Service URL. |
| `SAML_IDP_METADATA_URL` | (none) | conditional | IdP metadata URL (or use the file form). |
| `SAML_IDP_METADATA_FILE` | (none) | conditional | Path to IdP metadata XML. |
| `SAML_SP_CERT_FILE` | (none) | no | SP certificate file path. |
| `SAML_SP_KEY_FILE` | (none) | no | SP private-key file path. |
| `SAML_SP_CERT_PREVIOUS_FILE` | (none) | no | Previous SP cert (rotation). |
| `SAML_REQUIRE_ENCRYPTED_ASSERTION` | off | no | Require encrypted assertions. |
| `SAML_IDP_INIT_DEFAULT_RETURN_TO` | `""` | no | Default return-to for IdP-initiated login. |
| `SAML_SLO_ENABLED` | off | no | Enable Single Logout. |
| `SAML_SLO_URL` | (none) | no | SP SLO endpoint. |
| `SAML_IDP_SLO_URL` | (none) | no | IdP SLO endpoint. |

### SCIM & email OAuth

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `SCIM_ENABLED` | off | no | Enable the SCIM provisioning endpoint (`main.py`). |
| `SCIM_BEARER_TOKEN` | `""` | conditional | Bearer token gating SCIM (`scim/auth.py`). |
| `APP_EMAIL_GOOGLE_CLIENT_ID` | (none) | conditional | Google email-integration OAuth client ID. |
| `APP_EMAIL_GOOGLE_CLIENT_SECRET` | (none) | conditional | Google email-integration OAuth secret. |
| `APP_EMAIL_MICROSOFT_CLIENT_ID` | (none) | conditional | Microsoft email-integration OAuth client ID. |
| `APP_EMAIL_MICROSOFT_CLIENT_SECRET` | (none) | conditional | Microsoft email-integration OAuth secret. |

## Multi-tenant, crypto (KMS) & audit anchor

Read in `apps/web-server/server/tenancy.py`, `services/tenant_reconciler.py`,
`services/tenant_teardown.py`, `crypto/kms/*`, `services/audit_anchor.py`,
`jobs/audit_anchor_cron.py`, `services/vault_client.py`, `crypto/kms/vault.py`.

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `AIFACTORY_MULTI_TENANT` | off | no | Enable multi-tenant isolation (`tenancy.py`). Precondition: the ingress must overwrite any client-sent `X-Tenant-Id` header. Every tenant check trusts it, including the tenant stamped on a new service key. Service keys minted while it was off have no tenant: once it is on they can neither read nor be listed or revoked through the API, so revoke them before turning it on. Every project route, task route, MCP tool and WebSocket answers `404 Project not found` for a project of another tenant (AIFactory#2314). |
| `TENANT_ISOLATION_ENABLED` | off | no | Gate tenant-teardown isolation logic. |
| `TENANT_NAMESPACE_PREFIX` | `aifactory-tenant` | no | Namespace prefix for per-tenant namespaces. |
| `TENANT_DELETION_GRACE_DAYS` | `30` | no | Grace period before tenant deletion. |
| `TENANT_TEARDOWN_DRY_RUN_HOURS` | `24` | no | Dry-run window before teardown executes. |
| `TENANT_CLOUD_BACKEND` | `aws` | no | Cloud backend for tenant reconciliation. |
| `TENANT_CNI_BACKEND` | `auto` | no | CNI backend for tenant network policy. |
| `TENANT_S3_BUCKET` | `""` | no | S3 bucket for per-tenant prefixes (empty = skip). |
| `TENANT_OIDC_PROVIDER_ARN` | `""` | no | IRSA OIDC provider ARN (empty = skip IAM role). |
| `TENANT_ALLOWED_FQDNS` | `api.anthropic.com` | no | Allowed-FQDN egress list for tenants. |
| `TENANT_QUOTA_PODS` | `50` | no | Per-tenant pod quota. |
| `TENANT_QUOTA_PVCS` | `10` | no | Per-tenant PVC quota. |
| `TENANT_LIMIT_CPU` | `500m` | no | Default per-tenant CPU limit. |
| `TENANT_LIMIT_MEMORY` | `512Mi` | no | Default per-tenant memory limit. |
| `KMS_BACKEND` / `APP_KMS_BACKEND` | `fernet` | no | Envelope-encryption backend: `fernet`, `aws`, `gcp`, `azure`, `vault`. |
| `KMS_FERNET_KEY` / `APP_KMS_FERNET_KEY` | (none) | conditional | Fernet key for the `fernet` KMS backend. |
| `AWS_KMS_KEY_ID` | (none) | conditional | KMS key ID (AWS backend). |
| `AWS_REGION` | (none) | no | AWS region for KMS/services. |
| `AWS_ENDPOINT_URL` | (none) | no | Custom AWS endpoint (e.g. LocalStack). |
| `GCP_KMS_KEY_NAME` | (none) | conditional | KMS key name (GCP backend). |
| `AZURE_KEYVAULT_URL` | (none) | conditional | Key Vault URL (Azure backend). |
| `AZURE_KEYVAULT_KEY` | (none) | conditional | Key Vault key name (Azure backend). |
| `VAULT_ADDR` | (none) | conditional | HashiCorp Vault address (Vault backend / vault client). |
| `VAULT_TOKEN` | (none) | conditional | Vault token. |
| `VAULT_NAMESPACE` | (none) | no | Vault namespace (Enterprise). |
| `VAULT_TRANSIT_KEY` | (default) | no | Vault transit key name. |
| `VAULT_TRANSIT_MOUNT` | (default) | no | Vault transit mount point. |
| `AUDIT_ANCHOR_PER_TENANT` | `false` | no | Anchor the audit chain per tenant. |
| `AUDIT_ANCHOR_BATCH_SIZE` | `100` | no | Rows per anchor batch. |
| `AUDIT_ANCHOR_KEY_CACHE_SIZE` | `1000` | no | Per-tenant anchor-key cache size. |
| `AUDIT_ANCHOR_GENESIS` | `GENESIS` | no | Genesis sentinel for an empty audit chain. |

## Graphiti memory

Enable/disable and provider selection for the persistent memory layer. Read in
`apps/backend/integrations/graphiti/config.py`, `query_memory.py`. Provider
credential/model vars (`OPENAI_*`, `AZURE_OPENAI_*`, `VOYAGE_*`, `GOOGLE_*`,
`OPENROUTER_*`, `OLLAMA_*`, `ANTHROPIC_API_KEY`, `GRAPHITI_ANTHROPIC_MODEL`) are
listed under [provider credentials](#non-claude-provider-credentials).

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `GRAPHITI_ENABLED` | `true` | no (off disables) | Enable the Graphiti memory layer. |
| `GRAPHITI_LLM_PROVIDER` | `openai` | no | LLM provider: `openai`/`anthropic`/`azure_openai`/`ollama`/`google`/`openrouter`. |
| `GRAPHITI_EMBEDDER_PROVIDER` | `openai` | no | Embedder provider: `openai`/`voyage`/`azure_openai`/`ollama`/`google`/`openrouter`. |
| `GRAPHITI_DATABASE` | `magestic_ai_memory` | no | LadybugDB database name. |
| `GRAPHITI_DB_PATH` | `~/.magestic-ai/memories` | no | LadybugDB storage path. |
| `GRAPHITI_ANTHROPIC_MODEL` | `claude-sonnet-4-5` | no | Anthropic model when Graphiti LLM = anthropic. |

## Observability & tracing

Read in `apps/web-server/server/observability/*`,
`apps/backend/core/job_tracing.py`.

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `""` | no | OTLP endpoint; set enables OpenTelemetry export. |
| `OTEL_EXPORTER_OTLP_PROTOCOL` | `grpc` | no | OTLP protocol (`grpc`/`http`). |
| `OTEL_SERVICE_NAME` | `aifactory-web` | no | Service name for web-server traces/metrics. |
| `OTEL_SERVICE_NAME_AGENT` | `aifactory-agent` | no | Service name for agent traces. |

## TFactory / PFactory handoff

Read in `apps/backend/pfactory/tfactory_client.py`, `pfactory/tiers.py`,
`services/agent_service.py`. (Poller-side `PFACTORY_*` / `AIFACTORY_URL` vars
are under [Intake poller](#intake-poller).)

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `TFACTORY_BASE_URL` | `""` | conditional | TFactory base URL; unset disables the handoff (a local marker is still written). |
| `TFACTORY_TOKEN` | (none) | no | Bearer token for TFactory (falls back to `APP_API_TOKEN`). |
| `TFACTORY_HANDOFF_PATH` | `/api/specs/ingest` | no | TFactory handoff endpoint path. |
| `TFACTORY_PROJECT_ID` | (derived) | no | TFactory project ID for the handoff (`tfactory_client.py`). The pull-request back-fill and task calls use the project recorded in the task's `tfactory_handoff.json` first. A repeat hand-over whose send fails leaves `sent: false` in that file and keeps the last successful project as `last_sent_project_id`. |

## Batch API (Anthropic Message Batches)

Read in `apps/backend/analysis/insight_extractor.py` (helper: `core/batch.py`).

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `AIFACTORY_BATCH_MIN_JOBS` | `2` | no | Below this many concurrent completions, skip the batch path. |
| `AIFACTORY_BATCH_TIMEOUT` | `120` | no | Hard timeout (seconds) for the batch poll loop. |
| `AIFACTORY_BATCH_DISABLE` | off | no | Kill-switch forcing the sequential path. |

## Frontend build (Vite)

Baked into the static bundle at build time. Read in `apps/frontend-web/src/*`.

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `VITE_API_URL` | (same-origin) | no | Backend base URL for integration settings. |
| `VITE_API_BASE_URL` | `/api` | no | API base path for the API client. |
| `VITE_WS_BASE_URL` | (derived) | no | WebSocket base URL. |
| `VITE_DEBUG` | off | no | Enable verbose frontend debug logging (with `DEV`). |
| `VITE_PFACTORY_URL` | `https://pfactory.freundcloud.org.uk` | no | Plan-portal link in the portal switcher. |
| `VITE_AIFACTORY_URL` | `https://aifactory.freundcloud.org.uk` | no | Build-portal link in the portal switcher. |
| `VITE_TFACTORY_URL` | `https://tfactory.freundcloud.org.uk` | no | Test-portal link in the portal switcher. |
| `VITE_CFACTORY_URL` | `https://cfactory.freundcloud.org.uk` | no | Cockpit link in the portal switcher. |

## Trusted-plan ingest

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `AIFACTORY_TRUSTED_PLAN_KEY_<AUTHORITY>` | (none) | no | HMAC key verifying a signed Task Contract v2 from an upstream authority (e.g. `AIFACTORY_TRUSTED_PLAN_KEY_PFACTORY`). Legacy single-key entry; matches envelopes with no `kid`. See [Task Contract](./task-contract). Read in `apps/backend/trusted_plan.py`. |
| `AIFACTORY_TRUSTED_PLAN_KEY_<AUTHORITY>__<KID>` | (none) | no | Keyed rotation entry: registers one verification key under `authority/kid` (kid case-insensitive). Multiple kids can be active at once for zero-downtime rotation. See [Trusted-plan Key Rotation](./compliance/trusted-plan-key-rotation). |
| `AIFACTORY_TRUSTED_PLAN_RETIRED_KIDS` | (none) | no | Comma-separated `authority/kid` (or bare `kid`) to revoke; a retired kid is rejected at verify time even if its key material is still configured. |
| `AIFACTORY_TRUSTED_PLAN_EXPIRY` | (none) | no | Comma-separated `authority/kid=DATE` (legacy key: `authority=DATE`); a key at or past DATE, or with an unparseable DATE, is rejected. See the key-rotation guide. |
| `AIFACTORY_BASELINE_DRIFT` | `blast-radius` | no | Baseline-freshness policy on the trusted-plan path (#1109). `blast-radius` rejects with 422 only when a file in `baseline.blast_radius.files` changed between the approved commit and the target repo's HEAD, and records unrelated drift as a warning; `reject` rejects any divergence from `baseline.commit`; `warn` never rejects but still records the verdict on the spec's provenance; `off` skips the check. An unrecognised value falls back to `blast-radius` — a typo must not disable a supply-chain control. Read in `apps/backend/trusted_plan.py`. |

### Baseline freshness (#1109)

**User story.** As a reviewer who approved a plan against the repo as it stood
last Tuesday, I want the build to refuse — or at minimum say so on the record —
when the code the plan is about has moved since, so my approval does not silently
attach to a tree nobody reviewed.

The signature gate answers *did anyone edit the instructions*. Baseline
freshness answers *are the instructions still about this codebase*. A contract
carries the approved commit twice (`provenance.baseline_commit` and
`baseline.commit`), both inside the signed bytes, so both are already
tamper-evident; this gate is what reads them back.

Verdicts recorded on `requirements.json` under `provenance.baseline_drift`:

| Verdict | Meaning | Rejected under… |
|---------|---------|-----------------|
| `absent` | The contract carries no baseline (greenfield, or a v1 plan). Nothing recorded. | never |
| `current` | HEAD is the approved commit (a short SHA still counts as the same commit). | never |
| `unknown` | HEAD could not be resolved, or the approved commit is not in this clone (e.g. a shallow clone). | never |
| `drifted` | The tree moved, but no blast-radius file was touched. | `reject` |
| `blast_radius_changed` | A file the plan intends to touch changed since approval. | `reject`, `blast-radius` |

`unknown` never rejects, deliberately: a control that cannot see must say so
rather than guess. Guessing "current" would hide the very drift the gate exists
to catch; guessing "drifted" would turn every shallow clone into an outage.
Every non-`absent` verdict is written to the spec's provenance even when it does
not reject — "we proceeded" is a decision, and an auditor should not have to
reconstruct it from a log line.

## Approved-model registry

Read in `apps/backend/model_registry.py`. See [Approved-model Registry](./compliance/model-registry).

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `AIFACTORY_MODEL_REGISTRY_ENFORCE` | `warn` | no | Registry assertion mode: `warn` (log unregistered/mis-staged model, never block), `deny` (raise and fail the stage), `off` (skip). Default is advisory — routing behaviour is unchanged. |
| `AIFACTORY_MODEL_REGISTRY` | (built-in) | no | Override the approved-model allowlist: inline JSON or a path to a JSON file. Invalid/unreadable value fails safe to the built-in `DEFAULT_REGISTRY`. |

## Debug helpers

Read in `apps/backend/core/debug.py`, `ui/status.py`, and various runners.

| Variable | Default | Required | Purpose |
|----------|---------|----------|---------|
| `DEBUG` / `APP_DEBUG` | off | no | Enable debug logging across backend + web server. |
| `DEBUG_LEVEL` | `1` | no | Debug verbosity: 1=basic, 2=detailed, 3=verbose. |
| `DEBUG_LOG_FILE` | (stdout) | no | Write debug logs to a file instead of stdout. |

## Intentionally excluded (incidental)

These are read by the code but are pure OS / runtime / toolchain noise an
operator does not configure for AIFactory. They are listed here so the
reconciliation below accounts for every grepped name.

- **OS / shell / terminal**: `PATH`, `HOME`, `PWD`, `TERM`, `SHELL`, `EDITOR`,
  `VISUAL`, `NO_COLOR`, `FORCE_COLOR`, `XDG_RUNTIME_DIR`, `XDG_CACHE_HOME`.
- **Python / Node runtime**: `PYTHONPATH`, `PYTHONUNBUFFERED`, `PYTHONIOENCODING`,
  `NODE_ENV`, `DEV` (Vite build-mode flag).
- **Injected by the Claude Code CLI / k8s, not set by operators**:
  `CLAUDE_CODE_ENTRYPOINT`, `CLAUDE_PROJECT_DIR`, `KUBECONFIG`, `TRACEPARENT`
  (W3C trace-context propagation).
- **Analyzer example strings / test fixtures** (not AIFactory config — they are
  literals inside code that scans *other* repos, or pytest fixtures):
  `VAR`, `VAR_NAME`, `API_KEY`, `QUOTED`, `ALREADY_SET`, and the bare `PORT`
  example in `analysis/analyzers/port_detector.py` (the real port is `APP_PORT`).

## Completeness

This reference was reconciled against an exhaustive grep of the codebase
(`os.environ`, `os.getenv`, `getenv(`, `env.get(`, `process.env`,
`import.meta.env`, every `APP_`-prefixed pydantic `Settings` field, the
`_PASSTHROUGH_BUILD_ENV` allowlist, and every indirected `_ENV_*` constant).

- **303** unique variable names found in code.
- **288** documented above (including the `_PASSTHROUGH_BUILD_ENV` allowlist and
  recognized/scrubbed credentials).
- **15** intentionally excluded as incidental (OS/runtime noise, CLI-injected
  vars, the analyzer `PORT` example) — a subset of the fuller excluded list
  above, which also names OS vars read only via `env.get`/fixtures.
- **0** unaccounted for.

### Refused in production (slice D)

With `AIFACTORY_FORBID_INPOD_AGENTS=true` (factory-gitops#372) these features stop working until they get a Job path (#2095, #1932). Each says why instead of failing silently:

| Feature | Behaviour when refused |
| --- | --- |
| `POST /tasks/{id}/apply-correction` (`confirm=true`) | HTTP 409, nothing written. The TFactory fix loop needs a QA-only Job (follow-up) before FORBID is on. |
| Insights chat (all providers) | An `insights:chunk` error event; no session message is added. |
| Insights "generate task" | `success: false` with the refusal text. |
| Changelog generation | Changelog error event; generation does not start. |
| AI merge-conflict resolution | `success: false`; the merge falls back to manual conflict handling. |
