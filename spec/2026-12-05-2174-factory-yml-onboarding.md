---
status: approved
issue: 2174
intent: intent/2026-12-05-2174-factory-yml-onboarding.md
---

# Spec: Onboard a repo with `.factory.yml`, not an environment variable

GitHub first. Everything below works without an owner action; the owner steps that turn it on in production are in Verification.

## Design

### D1. `.factory.yml` schema, version 1

New module `apps/backend/intake/factory_yml.py` with one function, `parse(text: str) -> FactoryYml`, a frozen dataclass `FactoryYml` and one exception, `FactoryYmlError`. It uses `yaml.safe_load` (PyYAML is already in `requirements.lock`). No file or network access in this module.

```yaml
version: 1                # required, must be the integer 1
change_mode: migration    # optional string
base_branch: dev          # optional branch name
tiers:                    # optional: tier -> the stages it requires
  low: [plan]
  medium: [spec, plan]
  hard: [intent, spec, plan]
approvers: [alice, bob]   # optional provider logins
verify_lane: unit         # optional lane name
secret_refs: [NPM_TOKEN]  # optional NAMES of secrets, never values
docs: [docs/README.md]    # optional repo-relative paths to load
```

Rules. Any breach raises `FactoryYmlError` with a message that names the key and never echoes a value:

- The text is at most 64 KiB and the document is a mapping.
- `version` is required and is the integer `1` (`true` is not `1`).
- Any key outside the eight above is an error. So is an unknown tier (only `low`, `medium`, `hard`, the values of `pfactory.tiers.Tier`) or an unknown stage (only `intent`, `spec`, `plan`).
- `change_mode`, `verify_lane`: string matching `^[A-Za-z0-9_-]{1,64}$`.
- `base_branch`: string matching `^[A-Za-z0-9._/-]{1,255}$`, not starting with `-` or `/`, without `..`.
- `approvers`: list of strings matching `^[A-Za-z0-9][A-Za-z0-9-]{0,38}$`.
- `secret_refs`: list of strings matching `^[A-Za-z_][A-Za-z0-9_]{0,127}$`. A name pattern this strict cannot hold a pasted token with punctuation; the list is still names only by contract.
- `docs`: list of relative POSIX paths: not empty, no leading `/`, no `..` segment, no backslash, at most 512 characters.
- Lists hold at most 50 items and no duplicates.

Missing optional keys become `None` or an empty tuple. This slice consumes `change_mode` and `base_branch` (they fill `RepoConfig`, `apps/backend/intake/poller.py:67`). The other fields are validated and carried on `FactoryYml` for the stage, approval and verify work that follows in the handover programme; nothing reads them yet.

### D2. Discovery

In `apps/web-server/server/services/intake_poller.py`:

- Candidates are the projects from `project_registry.load_projects()` whose `repo_identity` (`database/models.py:330`, normalised by `project_identity.normalize_repo_identity` to `host/owner/repo`, lower case) starts with `github.com/`. The candidate is `RepoConfig(provider="github", repo="owner/repo", project_id=<id>)`. Projects are visited in project-id order; a second project bound to the same repo is skipped with one log line, because the processed store is keyed by repo.
- The file is read through the provider the poller already uses, `_provider_for(cfg)` (`intake_poller.py:120`), in two GETs:
  1. `/repos/<owner>/<repo>/contents/` lists the root of the default branch. The request carries no `ref`, so GitHub answers from the default branch. There is no code path that passes a branch or a pull request. `base_branch` in the file only says where builds integrate; it never chooses where the file is read from.
  2. If the listing has an entry named `.factory.yml` with `type: file` and `size` of at most 64 KiB, `/repos/<owner>/<repo>/git/blobs/<sha>` returns its content, with the `sha` taken from that listing.
- The listing reports a symlink as `type: symlink` (a direct contents read of the path would follow it), so a symlink, a directory or an oversize file counts as invalid. No entry means not onboarded, and it is not an error response, so the gh CLI layer logs nothing for the usual case of a repo without the file.
- The provider tree under `apps/backend/runners/github/` is a vendored copy checked byte for byte by `.github/workflows/factory-github-drift.yml`; this change does not edit it. The gh-CLI `GitHubProvider` already has `api_get` (`github_provider.py:553`). `HttpGitHubProvider` (used when a project has its own token) has none, so for it the reader issues the same two GETs on the provider's own httpx client (`_client()`, `http_github_provider.py:131`). A public `api_get` on that provider belongs in the Factory hub canonical and is a follow-up.
- Outcomes per project:
  - file parsed: onboarded with `change_mode` and `base_branch` from the file;
  - no `.factory.yml` entry in the listing: not onboarded, no log;
  - the listing itself answers 404 (repo gone, or the credential cannot see it): not onboarded, one warning, repeated only when the message changes;
  - invalid file, or the parser fails in any unexpected way: not onboarded, one warning naming the project, the repo and the parser's message. The warning repeats only when the message changes. One bad file never stops the pass for the other repos;
  - any other read error (network, 403, rate limit, timeout): keep the project's config from the previous pass if there was one, and log a warning. A transient error must not drop a working repo; an invalid file must.
- Pure core, injected reader, so tests need no network: `discover_repo_configs(projects, read_file, previous=())`.

### D3. Refresh without restart

`poller_loop` (`intake_poller.py:417`) loads repos once today. New behaviour when the caller did not inject `repos`:

- At each tick, if no discovery is running and the last one started more than 300 seconds ago or a refresh was requested, start one discovery pass in a worker thread. The loop does not wait for it: polling continues with the current list, and the result replaces the list at the first tick after the pass finishes. At most one pass runs at a time. If a pass fails, the current list stays.
- `request_refresh()` sets a module-level `threading.Event`. The webhook calls it. The loop clears it when it starts a pass, so a burst of webhooks costs one pass, and a request that arrives during a pass starts another one afterwards. Worst-case pick-up after a webhook is two poll intervals plus the pass itself (about a minute by default); without a webhook add 300 s.
- A caller that injects `repos` (the existing tests) gets exactly today's behaviour: no discovery.

### D4. Webhook

New `apps/web-server/server/routes/intake_webhook.py`, registered in `server/main.py` as `POST /api/intake/webhook/github`.

- Secret: environment variable `AIFACTORY_INTAKE_WEBHOOK_SECRET`. Unset or empty: the route answers 404 and does nothing.
- The prefix `/api/intake/webhook/` joins `TokenAuthMiddleware.PUBLIC_PREFIXES` (`server/auth.py:269`), as SCIM and the MCP proxies do, because GitHub cannot send a portal token. The HMAC is the authentication.
- A `Content-Length` over 5 MiB is answered 413 at once. The body is read as a stream and the read stops with 413 as soon as it passes 5 MiB, so a request without a length cannot make the server buffer more.
- Verify `X-Hub-Signature-256` over the raw body with HMAC-SHA256. The header must match `sha256=` plus 64 lower-case hex digits before it is compared with `hmac.compare_digest`. Missing, malformed or wrong: 401. The secret and the signature are never logged.
- After verification, by `X-GitHub-Event`:
  - `installation`, `installation_repositories`: request a refresh;
  - `push`: request a refresh only when `ref` equals `refs/heads/<repository.default_branch>` and a commit lists `.factory.yml` as added, modified or removed. This only decides whether to look again. Which repos exist and which project they belong to always comes from the project registry and the provider read in D2;
  - anything else (including `ping`): no refresh.
- Answer 202 with `{"refresh": true|false}`. No replay protection: the only effect is an idempotent refresh, bounded to one per poll interval.

### D5. `AIFACTORY_INTAKE_REPOS` becomes a deprecated fallback

- `load_repo_configs()` is unchanged. When the variable is non-empty, `poller_loop` logs one warning at start: deprecated, removed in the next release, use `.factory.yml`.
- The polled list is discovery plus the environment entries whose repo was not discovered. Repos are compared without case and after stripping a `github:` prefix. For a repo in both, discovery's `project_id`, `change_mode` and `base_branch` win, but the environment's spelling of `repo` is kept, because `processed_store` keys claims by that exact string and a changed spelling would orphan the existing claims.
- The same must hold after the variable is removed. A discovered repo that is not in the environment takes the spelling of its most recent claim in `processed_store`, found without regard to case and with or without the `github:` prefix (one new read-only function there). Only a repo with no claim at all gets the registry's lower-case spelling.
- Docs: module docstring, `apps/web-server/.env.example:117` (it wrongly says comma-separated today), `docs/docs/environment-reference.md:348`, CHANGELOG. The charts do not name the variable, so they do not change.

### D6. Credentials

No new store and no new token path. Discovery reads with whatever `_provider_for` gives the poller today: the project's own token, or the `gh` login that `services/github_app.py` keeps current from the App installation token. The CFactory install callback (`cfactory/git_install.py`) stays in CFactory; AIFactory learns of an install through the webhook in D4 and needs no install state of its own.

## Alternatives rejected

- **Read `.factory.yml` from the configured `base_branch`.** The file would then name the branch it is trusted from. The default branch is set in the provider by a repo admin, not by a commit.
- **Discover from the GitHub App's installation repository list.** It would onboard repos that have no AIFactory project, and a project id would have to come from the file or the payload, which the repo's contributors control. Binding stays in the registry.
- **Have the webhook pass the repo to refresh.** Cheaper per event, but it makes the payload an input to what is polled. A full pass every few minutes is cheap at fleet size.
- **Add `fetch_file` to the `GitProvider` protocol, or `api_get` to `HttpGitHubProvider`.** The provider tree is vendored from the Factory hub and drift-checked; a change there needs a hub change and a re-vendor first, and #2173 is editing the same tree.
- **Read the file with one contents call on its path.** GitHub follows a symlink there, and a missing file is a 404 that the gh CLI layer logs as a warning on every pass for every repo without the file.
- **Make `processed_store` case-insensitive.** It would need a data migration of the exactly-once store. Reusing the stored spelling needs one read.
- **Remove `AIFACTORY_INTAKE_REPOS` now.** factory-gitops still sets it and this run may not change factory-gitops; production intake would stop.
- **Register the webhook route only when the secret is set.** A route that answers 404 when off is the same to a caller and can be tested without rebuilding the app.
- **A pydantic model for the schema.** The backend package parses its other YAML with plain checks, and "unknown key fails" is one set difference.

## Risks

- **Every project with a GitHub repo and a `.factory.yml` is polled once the poller is on.** That is the feature, and it needs a commit on the repo's default branch. The poller itself stays behind `AIFACTORY_INTAKE_POLLER`.
- **Read cost.** One contents call per GitHub-bound project every 300 s, in sequence. Fine for tens of projects; the code carries a `shortcut:` comment naming the limit.
- **Multi-installation mode** (`github_app.multi_installation()`): the poller thread has no per-org token today, for issue fetches as well. Discovery inherits that gap and reports it as a read error. Not fixed here.
- **GitHub Enterprise and GitLab repos are not discovered** (identity host is not `github.com`). They keep using the environment variable. The GitLab group webhook is deferred until #2173 lands; the plan records it.
- **gh-CLI error text.** A 404 on the root listing is recognised by `HTTP 404` in the error message. If gh changes that text, an unreachable repo is treated as a read error (previous state kept) instead of not onboarded. The gh layer also logs its own warning for that 404 on every pass; that noise is limited to projects bound to a repo the credential cannot see.
- **Root listings are capped at 1,000 entries by GitHub.** A repo with more root entries may not show `.factory.yml` and is then not onboarded.
- **Private client access.** For `HttpGitHubProvider` the reader calls `_client()`. A test with the real provider and a mock transport pins it until the hub offers `api_get`.
- **A public route.** It does one HMAC over at most 5 MiB and sets a flag. It exists only where the secret is set.

## Verification

- `pytest tests/test_factory_yml.py tests/test_intake_poller_service.py tests/test_intake_poller.py tests/test_intake_webhook.py` passes, and covers:
  - (a) a project with a valid `.factory.yml` and no environment variable is polled with the file's `base_branch` and `change_mode`;
  - (b) an invalid file is skipped with one warning, and the read never passes a `ref`;
  - (c) a bad or missing signature gets 401 and requests no refresh; a good `installation` event gets 202 and requests one; an unset secret gets 404;
  - (d) the environment fallback still yields its repos, with one deprecation warning, and discovery wins for a repo in both;
  - a transient read error keeps the previous config; a missing file drops it; a symlink or a file that makes the YAML parser raise is skipped without stopping the pass;
  - `poller_loop` picks up a newly discovered repo on a later tick without a restart, through the real resolver with a fake registry and provider; polling continues while a pass is running and no second pass starts;
  - after the variable is removed, a discovered repo keeps the spelling of its existing claims;
  - a signed and an unsigned request through `create_app()` with portal auth on, and an oversize body without `Content-Length`.
- `ruff check` and `ruff format --check` on the changed files; the repo's pre-commit hooks pass.
- Owner steps after merge (not part of this change):
  1. GitHub App: grant Contents (read), Pull requests, Actions and Checks; set the webhook URL to `https://<aifactory-host>/api/intake/webhook/github`; subscribe to `installation`, `installation_repositories` and `push`.
  2. Put the webhook secret in the cluster's secret store and expose it to the web server as `AIFACTORY_INTAKE_WEBHOOK_SECRET` (factory-gitops).
  3. Once each watched repo has a `.factory.yml` on its default branch, remove `AIFACTORY_INTAKE_REPOS` from factory-gitops.
