---
status: draft
issue: 2174
spec: spec/2026-12-05-2174-factory-yml-onboarding.md
coders:        # this wave is Fable-only (owner decision 2026-12-05): every step goes to the team's Claude implementer
  1: claude    # independent: no Deps, passes its own check alone
  2: claude    # independent: no Deps, passes its own check alone
  3: claude    # wave rule; sequential after 1 and 2, same implementer session
  4: claude    # heavy; sequential after 3, same implementer session
  5: claude    # heavy; sequential after 4, same implementer session
  6: claude    # wave rule; documentation after 5
tiers:
  1: "standard — new parser, local logic, own unit tests"
  2: "light — one six-line method on one provider, with an existing test file"
  3: "standard — new discovery logic with an injected reader and a regression check for the trusted-branch rule"
  4: "heavy — concurrency: a loop, a worker thread and a cross-thread refresh flag"
  5: "heavy — security: a public route authenticated only by an HMAC, and an auth-middleware exemption"
  6: "light — documentation and a docstring, checked by the existing hooks"
reviewers:
  - codex (plan)   # plan review before approval, a provider other than the planner
  - codex (diff)   # diff review after step 6, a provider other than the implementer
files:
  - plan/2026-12-05-2174-factory-yml-onboarding.md
  - apps/backend/intake/factory_yml.py                             # new
  - tests/test_factory_yml.py                                      # new
  - apps/backend/runners/github/providers/http_github_provider.py  # add api_get
  - tests/test_github_tenant_token_provider.py                     # api_get test
  - apps/web-server/server/services/intake_poller.py
  - tests/test_intake_poller_service.py
  - apps/web-server/server/routes/intake_webhook.py                # new
  - tests/test_intake_webhook.py                                   # new
  - apps/web-server/server/main.py                                 # register the route
  - apps/web-server/server/auth.py                                 # one public prefix
  - apps/web-server/.env.example
  - docs/docs/environment-reference.md
  - CHANGELOG.md
dependencies: []
---

# Plan: Onboard a repo with `.factory.yml`, not an environment variable

Issue olafkfreund/AIFactory#2174, part of olafkfreund/Factory#3864 (W3). Base branch `dev`. Branch `feat/2174-factory-yml-onboarding`.

## Approved decisions (copied from the spec)

- **D1 schema.** `.factory.yml` version 1 has exactly these top-level keys: `version` (required, integer 1), `change_mode`, `base_branch`, `tiers`, `approvers`, `verify_lane`, `secret_refs`, `docs`. Unknown keys and wrong types fail closed: the repo is not onboarded and one warning is logged. Only `change_mode` and `base_branch` are consumed in this change; the rest is validated and carried.
- **D2 discovery.** Candidates are registry projects whose `repo_identity` starts with `github.com/`. The file is read through `_provider_for(cfg)` with `api_get("/repos/<owner>/<repo>/contents/.factory.yml")` and **no `ref`**, so it always comes from the default branch. 404 means not onboarded (silent). Invalid means not onboarded (one warning, repeated only when the message changes). Any other read error keeps the previous config for that project.
- **D3 refresh.** `poller_loop` re-discovers every 300 s or when `request_refresh()` was called. Injected `repos` means no discovery (today's behaviour, existing tests unchanged).
- **D4 webhook.** `POST /api/intake/webhook/github`. Secret from `AIFACTORY_INTAKE_WEBHOOK_SECRET`; unset means 404. HMAC-SHA256 of the raw body against `X-Hub-Signature-256`; bad or missing means 401. Body cap 5 MiB (413). It only calls `request_refresh()`; it never passes a repo or project id on.
- **D5 env fallback.** `AIFACTORY_INTAKE_REPOS` still works, with one deprecation warning at start. Discovery wins for a repo in both, but the env spelling of `repo` is kept so `processed_store` claims stay valid.
- **D6 credentials.** No new credential store and no new token path.
- **Deferred:** GitLab group webhook and GitLab/GHE discovery (see Deviations), multi-installation token for the poller thread.

## Steps

1. `apps/backend/intake/factory_yml.py` (new) and `tests/test_factory_yml.py` (new): the parser → verify by `pytest tests/test_factory_yml.py -q`
   Deps: none
   Public surface, nothing else exported:

   ```python
   class FactoryYmlError(ValueError): ...

   @dataclass(frozen=True)
   class FactoryYml:
       change_mode: str | None = None
       base_branch: str | None = None
       tiers: dict[str, tuple[str, ...]] = field(default_factory=dict)
       approvers: tuple[str, ...] = ()
       verify_lane: str | None = None
       secret_refs: tuple[str, ...] = ()
       docs: tuple[str, ...] = ()

   MAX_BYTES = 64 * 1024
   def parse(text: str) -> FactoryYml: ...
   ```

   Rules (each breach raises `FactoryYmlError`):
   - `len(text.encode()) <= MAX_BYTES`; `yaml.safe_load` result is a `dict`. On `yaml.YAMLError` raise `FactoryYmlError("not valid YAML")` with `from None`.
   - `version` present and `type(v) is int and v == 1`.
   - `set(doc) - ALLOWED` is empty. The message lists at most five unknown keys, each through `repr()` and cut to 40 characters.
   - `change_mode`, `verify_lane`: `str` matching `^[A-Za-z0-9_-]{1,64}$`.
   - `base_branch`: `str` matching `^[A-Za-z0-9._/-]{1,255}$`, not starting with `-` or `/`, no `..`.
   - `tiers`: `dict`; keys in `{t.value for t in pfactory.tiers.Tier}` (`apps/backend/pfactory/tiers.py:63`); values are lists of stages from `("intent", "spec", "plan")`.
   - `approvers`: list of `str` matching `^[A-Za-z0-9][A-Za-z0-9-]{0,38}$`.
   - `secret_refs`: list of `str` matching `^[A-Za-z_][A-Za-z0-9_]{0,127}$`.
   - `docs`: list of `str`, 1 to 512 characters, no leading `/`, no backslash, no `..` path segment.
   - Every list: a real `list`, at most 50 items, no duplicates.
   Tests, one assertion group each: a full valid file round-trips to the dataclass; a minimal `version: 1` file gives the defaults; then one failing case per rule above (unknown top-level key, unknown tier, unknown stage, `version: true`, `version: 2`, missing version, non-mapping document, string where a list is expected, `base_branch: ../x`, `docs: [/etc/passwd]`, `docs: [a/../b]`, `secret_refs: ["ghp_abc-123!"]`, 51 items, duplicate item, oversize text, broken YAML). One test asserts that the error for a bad `secret_refs` value does not contain the value.
   Traps:
   - `isinstance(True, int)` is true in Python; use `type(v) is int`.
   - PyYAML error text quotes the document. Never put `str(exc)` of a `yaml.YAMLError` or any value from the file into the message; name the key only. The caller logs the message.
   - `yaml.safe_load` only, never `yaml.load`.
   - `safe_load` keeps the last of two duplicate keys without an error. Accepted; do not add a custom loader.
   - Import `Tier` as `from pfactory.tiers import Tier` (the backend dir is on `sys.path`; `apps/backend/intake/poller.py` imports it the same way). Do not export from `intake/__init__.py`.
   - Test files start with the same `sys.path` shim as `tests/test_intake_poller_service.py:19-21`.

2. `apps/backend/runners/github/providers/http_github_provider.py:384-397`: add `api_get` after `get_repository_info`; test in `tests/test_github_tenant_token_provider.py` → verify by `pytest tests/test_github_tenant_token_provider.py -q`
   Deps: none

   ```python
   async def api_get(self, endpoint: str, params: dict[str, Any] | None = None) -> Any:
       """GET one REST endpoint as JSON (same call shape as GitHubProvider.api_get)."""
       async with self._client() as client:
           resp = await client.get(endpoint, params=params)
           resp.raise_for_status()
           return resp.json()
   ```

   Test: with the file's existing `httpx.MockTransport` pattern, a GET of `/repos/o/r/contents/.factory.yml` returns the JSON and sends `Authorization: Bearer <token>`; a 404 raises `httpx.HTTPStatusError` whose `response.status_code == 404`.
   Traps:
   - Place it in the work-item half, above the "VCS half, deliberately absent" banner at line 397. Do not touch the `_vcs_unsupported` methods.
   - Do not change `gitlab_provider.py` or `protocol.py`: #2173 (W2b) is editing them.

3. `apps/web-server/server/services/intake_poller.py:85-148`: discovery and merge, after `load_repo_configs`; tests in `tests/test_intake_poller_service.py` → verify by `pytest tests/test_intake_poller_service.py -q`
   Deps: 1, 2
   Add (names are part of the plan; step 4, step 5 and the tests use them):

   ```python
   FACTORY_YML = ".factory.yml"

   def discover_repo_configs(projects, read_file, previous=()) -> list[RepoConfig]: ...
   def merge_repo_configs(discovered, env_repos) -> list[RepoConfig]: ...
   def resolve_repo_configs(env_repos, previous=()) -> list[RepoConfig]: ...
   def _read_factory_yml(cfg: RepoConfig) -> str | None: ...
   ```

   - `discover_repo_configs`: pure. For `project_id, project` in `sorted(projects.items())`: take `project.get("repo_identity")`; skip unless it is a `str` starting with `github.com/`; `repo` is the rest. Skip a repo already seen in this pass, with one `logger.warning` naming both project ids. Build `cfg = RepoConfig(provider="github", repo=repo, project_id=project_id)`. Then:
     - `text = read_file(cfg)`. `None` → not onboarded, forget any remembered warning for the project.
     - `read_file` raises → `logger.warning("intake discovery: could not read %s for %s (%s); keeping previous state", ...)` with the exception **type name only**, and append the entry of `previous` with the same `project_id` and the same repo (compared lower case), if there is one.
     - `factory_yml.parse(text)` raises `FactoryYmlError` → not onboarded; warn `"intake discovery: %s not onboarded, invalid .factory.yml: %s"` once per distinct `(project_id, message)`. Remember the last message in a module-level `dict[str, str]`. Pass the message through `factory_common.logsafe.sanitize_log` (used the same way in `routes/copilot_mcp.py:40`).
     - parsed → append `dataclasses.replace(cfg, change_mode=parsed.change_mode, base_branch=parsed.base_branch)`.
   - `merge_repo_configs`: key is `_declared_ref(cfg).lower()` (`intake_poller.py:143`). Result is the discovered entries, then the env entries whose key was not discovered. For a key in both, keep the discovered entry but with `repo=env.repo`.
   - `_read_factory_yml(cfg)`: the real reader, same shape as `_fetch_issues` (`intake_poller.py:158`):

     ```python
     async def _go():
         provider = _provider_for(cfg)
         try:
             # No ref: GitHub serves the default branch. Never add one (spec D2).
             data = await provider.api_get(f"/repos/{provider.repo}/contents/{FACTORY_YML}")
         except Exception as exc:
             if _is_not_found(exc):
                 return None
             raise
         if not isinstance(data, dict) or data.get("type") != "file" or data.get("encoding") != "base64":
             return ""   # not a plain file: parse("") raises, so it is reported as invalid
         raw = base64.b64decode(data.get("content") or "")
         return raw.decode("utf-8", errors="replace")
     return _run_async(_go())
     ```

     `_is_not_found(exc)`: true when `getattr(getattr(exc, "response", None), "status_code", None) == 404` (httpx) or `"HTTP 404" in str(exc)` (gh CLI: `GHCommandError`, `gh_client.py:233`).
   - `resolve_repo_configs(env_repos, previous)`: `projects = project_registry.load_projects()`; `return merge_repo_configs(discover_repo_configs(projects, _read_factory_yml, previous), env_repos)`. Import `project_registry` inside the function (`from .. import project_registry`).
   - Add `# shortcut: one contents call per GitHub-bound project per pass, in sequence; batch or cache by ETag when the fleet passes ~100 projects` above the loop.
   - Add the four public names to `__all__` (line 45).
   Tests (new, in `tests/test_intake_poller_service.py`), all with a fake `read_file` and plain dict projects:
   - (a) valid file → one `RepoConfig` with `provider == "github"`, `repo == "o/r"`, the project id, and the file's `base_branch` and `change_mode`;
   - (b) invalid file → `[]` and exactly one warning across two passes with the same message;
   - 404 (`None`) → `[]`, and a repo that was in `previous` is dropped;
   - reader raises → the `previous` entry is kept; with no previous entry the result is `[]`;
   - `repo_identity` of `gitlab.com/g/p`, `None`, or missing → skipped, reader not called;
   - two projects with the same identity → one config, for the lower project id;
   - `merge_repo_configs`: env-only repo kept; repo in both → discovered `project_id` and `base_branch`, env spelling `O/R`;
   - `_read_factory_yml` with `_provider_for` monkeypatched to a fake provider recording calls: the endpoint is exactly `/repos/o/r/contents/.factory.yml` and `api_get` got **one positional argument and no params** (this is the "never from a PR or feature branch" check); a base64 body decodes; a `type: "dir"` answer returns `""`; an exception with `response.status_code == 404` returns `None`; an exception whose text contains `HTTP 404` returns `None`; any other exception propagates.
   Traps:
   - Do not pass `params` to `GitHubProvider.api_get`: `gh_client.py:580-582` turns params into `-f` flags, which make `gh api` send a POST.
   - `gh_client.py:220-230` maps any stderr containing `403` or `429` to `RateLimitExceeded`. That is a read error here (keep previous), not a 404. Do not special-case it.
   - `_run_async` is `asyncio.run` (`intake_poller.py:151`): `_read_factory_yml` and `resolve_repo_configs` must only run in a worker thread, never on the event loop. `load_projects()` is a blocking DB read for the same reason.
   - `repo_identity` is already lower case (`project_identity.py:34`). Do not re-normalise it and do not lower-case env entries.
   - Never log file content or `str(exc)` of a read error (a provider error can quote a URL or header). Type name only.
   - Module-level imports stay cheap (see the test file's docstring): `base64` and `dataclasses` at the top are fine; `factory_yml` joins the existing `from intake ...` block at line 31; `project_registry` and `sanitize_log` are imported inside the functions with `# noqa: PLC0415`, as line 213 does.
   - Leave `load_repo_configs` and its tests untouched.

4. `apps/web-server/server/services/intake_poller.py:417-472` (`poller_loop`): refresh each TTL or on request, and the deprecation warning; tests in `tests/test_intake_poller_service.py` → verify by `pytest tests/test_intake_poller_service.py tests/test_intake_poller.py -q`
   Deps: 3
   - Module level: `_DISCOVERY_TTL_S = 300.0`, `_refresh_requested = threading.Event()`, and

     ```python
     def request_refresh() -> None:
         """Ask the poller to re-discover repos on its next tick (thread-safe)."""
         _refresh_requested.set()
     ```

     Add `request_refresh` to `__all__`.
   - In `poller_loop`, replace line 430 (`repos = repos if repos is not None else load_repo_configs()`) with:

     ```python
     discover = repos is None
     env_repos = load_repo_configs() if discover else []
     if env_repos:
         logger.warning(
             "AIFACTORY_INTAKE_REPOS is deprecated and will be removed in the next "
             "release; onboard repos with a .factory.yml on their default branch"
         )
     repos = list(env_repos) if discover else repos
     last_discovery: float | None = None
     ```

   - At the top of the `while` body, before the poll `try`:

     ```python
     if discover and (
         last_discovery is None
         or _refresh_requested.is_set()
         or time.monotonic() - last_discovery >= _DISCOVERY_TTL_S
     ):
         _refresh_requested.clear()
         last_discovery = time.monotonic()
         try:
             found = await asyncio.wait_for(
                 asyncio.to_thread(resolve_repo_configs, env_repos, repos),
                 timeout=poll_timeout,
             )
         except Exception:  # noqa: BLE001 — discovery must never kill the poller
             logger.warning("intake discovery failed; keeping %d repos", len(repos), exc_info=True)
         else:
             if len(found) != len(repos):
                 logger.info("intake discovery: %d repos", len(found))
             repos = found
     ```

     `asyncio.wait_for` raises `TimeoutError`, which the `except Exception` covers.
   - Keep the "intake poller started" log line and everything from line 432 down as it is.
   Tests (new):
   - (a, end to end) `AIFACTORY_INTAKE_REPOS` unset, `ip.resolve_repo_configs` monkeypatched to return `[]` on the first call and one `RepoConfig` afterwards, `ip._DISCOVERY_TTL_S` monkeypatched to `0`, fake `poll_once` recording `repos` and setting `stop` on the second tick, `interval=0.01`: the second tick polls the new repo. No restart, no injected `repos`.
   - `request_refresh()` with the TTL left at 300: the next tick re-discovers, and the flag is clear afterwards.
   - `resolve_repo_configs` raising → the loop keeps the previous list and still polls.
   - (d) `AIFACTORY_INTAKE_REPOS` set and `resolve_repo_configs` monkeypatched to `lambda env, prev: ip.merge_repo_configs([], env)`: the env repo is polled, and exactly one record contains `deprecated`.
   - `repos=[...]` injected: `resolve_repo_configs` (monkeypatched to raise) is never called. The two existing loop tests at lines 124 and 144 must pass unchanged.
   Traps:
   - The loop is `async`; `time` is not imported in this module yet. Add `import threading` and `import time` at the top.
   - Clear the flag **before** discovering: a webhook that arrives during the pass must cause another pass, not be lost.
   - Set `last_discovery` before the attempt, so a discovery that times out is retried after the TTL and abandoned threads cannot pile up every tick.
   - In tests reset the module state: `monkeypatch.setattr(ip, "_refresh_requested", threading.Event())`.
   - A heavy step needs a red line in Evidence: run the new end-to-end test before the loop change and record the failure.

5. `apps/web-server/server/routes/intake_webhook.py` (new), `apps/web-server/server/main.py:40-56` and `:641`, `apps/web-server/server/auth.py:269-295`, `tests/test_intake_webhook.py` (new): the webhook → verify by `pytest tests/test_intake_webhook.py -q`
   Deps: 4
   - Route module, about 60 lines:

     ```python
     router = APIRouter()
     _MAX_BODY = 5 * 1024 * 1024
     _REFRESH_EVENTS = {"installation", "installation_repositories"}

     @router.post("/webhook/github", status_code=202)
     async def github_webhook(request: Request) -> dict[str, bool]:
         secret = (os.environ.get("AIFACTORY_INTAKE_WEBHOOK_SECRET") or "").strip()
         if not secret:
             raise HTTPException(status_code=404)
         # reject by declared size, read, then check the real size
         # HMAC-SHA256(secret, body) vs X-Hub-Signature-256 with hmac.compare_digest -> 401
         # then decide by X-GitHub-Event and call intake_poller.request_refresh()
     ```

     - Size: a `Content-Length` header that is not an integer or is above `_MAX_BODY` → 413 before reading; `len(body) > _MAX_BODY` after reading → 413.
     - Signature: header must start with `sha256=`; compare `hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()` to the rest with `hmac.compare_digest`. Missing, malformed or different → `HTTPException(401)` with no detail about why.
     - Only after the signature passes, read `X-GitHub-Event`. `installation` and `installation_repositories` → refresh. `push` → `json.loads(body)`; refresh only when the payload is a dict, `payload.get("ref") == "refs/heads/" + default_branch` where `default_branch = (payload.get("repository") or {}).get("default_branch")` is a non-empty `str`, and some commit in `payload.get("commits") or []` has `.factory.yml` in its `added`, `modified` or `removed` list. A body that is not JSON → no refresh, still 202. Any other event → no refresh.
     - Return `{"refresh": <bool>}`.
   - `main.py`: add `intake_webhook` to the `from .routes import (...)` block at lines 40-56, and after line 641 add

     ```python
     # #2174: GitHub App webhook that asks the intake poller to re-discover repos.
     app.include_router(intake_webhook.router, prefix="/api/intake", tags=["Intake"])
     ```

   - `auth.py`: add to `PUBLIC_PREFIXES`, after `"/api/mcp-stdio/",` at line 294:

     ```python
     # #2174: GitHub webhooks carry no portal token. The route authenticates
     # each request by HMAC (routes/intake_webhook.py) and is 404 when
     # AIFACTORY_INTAKE_WEBHOOK_SECRET is unset.
     "/api/intake/webhook/",
     ```

   Tests (`tests/test_intake_webhook.py`, a bare `FastAPI()` app with the router under `/api/intake` and `fastapi.testclient.TestClient`; `ip.request_refresh` monkeypatched to a counter):
   - (c) secret set, correct signature, `X-GitHub-Event: installation` → 202, `{"refresh": true}`, one refresh;
   - (c) wrong signature → 401, no refresh; missing header → 401; header without the `sha256=` prefix → 401;
   - secret unset → 404 even with a signature; secret set to spaces → 404;
   - `push` to the default branch touching `.factory.yml` → refresh; `push` to `refs/heads/feature` touching it → no refresh; `push` to the default branch not touching it → no refresh;
   - `ping` → 202, no refresh;
   - `Content-Length` above the cap → 413;
   - the payload's repository name and installation id are never passed to `request_refresh` (it takes no arguments; assert the counter was called with none);
   - `"/api/intake/webhook/" in TokenAuthMiddleware.PUBLIC_PREFIXES`, and `"/api/intake/webhook/github".startswith(TokenAuthMiddleware.PUBLIC_PREFIXES)`.
   Traps:
   - Compute the HMAC over the **raw bytes** from `await request.body()`, never over re-serialised JSON.
   - Do not log the secret, the signature header or the body. One `logger.info` with the event name passed through `sanitize_log` and the refresh decision is enough.
   - The prefix is `/api/intake/webhook/` with the trailing slash. A shorter prefix would make any future `/api/intake/...` route public.
   - Read the secret per request, not at import, so tests can set it with `monkeypatch.setenv` and an operator can rotate it with a restart only.
   - Import `intake_poller` as `from server.services import intake_poller`; importing it does not start the poller.
   - No replay protection and no delivery-id store: the only effect is an idempotent flag (spec D4). Do not add one.
   - The repo's `security-lint` and banned-constructs gates run in the hooks and in CI. If one flags the new route, fix the code; do not add an allowlist entry.
   - A heavy step needs a red line in Evidence: run the bad-signature test before the signature check exists and record the failure.

6. Docs: `apps/web-server/server/services/intake_poller.py:1-15` (module docstring), `apps/web-server/.env.example:115-117`, `docs/docs/environment-reference.md:340-350`, `CHANGELOG.md:1-2` → verify by `pre-commit run --files <the four files>` and `grep -rn AIFACTORY_INTAKE_WEBHOOK_SECRET apps/web-server/.env.example docs/docs/environment-reference.md`
   Deps: 5
   - Docstring: `AIFACTORY_INTAKE_REPOS` is a deprecated fallback; repos are discovered from registry projects with a `.factory.yml` on the default branch; name `AIFACTORY_INTAKE_WEBHOOK_SECRET`.
   - `.env.example:117`: replace the comment with `# DEPRECATED (removed next release): JSON list; use .factory.yml on the repo's default branch`, and add `# AIFACTORY_INTAKE_WEBHOOK_SECRET=     # GitHub App webhook HMAC secret; webhook is off when unset`.
   - `environment-reference.md:348`: the `AIFACTORY_INTAKE_REPOS` row becomes "Deprecated, removed in the next release. JSON list of repos; superseded by `.factory.yml` discovery." Add a row for `AIFACTORY_INTAKE_WEBHOOK_SECRET` (default none, not required, "HMAC secret for `POST /api/intake/webhook/github`; the route answers 404 when unset"). Under the table add a short "Repo onboarding" paragraph: the schema from D1 as a YAML block, read from the default branch only, picked up within five minutes or at once with the webhook.
   - `CHANGELOG.md` under `## [Unreleased]`: an `### Added` entry (repo onboarding by `.factory.yml`, discovery refresh, GitHub webhook) and a `### Deprecated` entry (`AIFACTORY_INTAKE_REPOS`), both ending `(#2174)`.
   Traps:
   - The charts do not name either variable (`grep -rn INTAKE charts` is empty). Do not add them: wiring the secret is the owner's factory-gitops step.
   - `tests/test_scan_secrets.py` reads `.env.example`. Leave the new variable's value empty.
   - Follow the wording style of the existing CHANGELOG entries (one sentence per entry, user-visible effect first).

## Post-merge

Owner steps. None of them is done by this change, and until they are done the environment variable keeps intake working:

1. GitHub App: grant Contents (read), Pull requests, Actions and Checks; set the webhook URL to `https://<aifactory-host>/api/intake/webhook/github`; subscribe to `installation`, `installation_repositories` and `push`.
2. Create the webhook secret, store it in the cluster's secret store and expose it to the AIFactory web server as `AIFACTORY_INTAKE_WEBHOOK_SECRET` (factory-gitops).
3. Add a `.factory.yml` to the default branch of each repo now in `AIFACTORY_INTAKE_REPOS`, confirm `intake discovery: N repos` in the web-server log, then remove `AIFACTORY_INTAKE_REPOS` from factory-gitops.

## Tests

```bash
cd <worktree> || exit 1
ln -sfn /mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv apps/backend/.venv   # only if the hook needs it
apps/backend/.venv/bin/python -m pytest \
  tests/test_factory_yml.py tests/test_github_tenant_token_provider.py \
  tests/test_intake_poller_service.py tests/test_intake_poller.py tests/test_intake_webhook.py -q
ruff check apps/backend/intake apps/web-server/server/services/intake_poller.py \
  apps/web-server/server/routes/intake_webhook.py tests/test_factory_yml.py tests/test_intake_webhook.py
ruff format --check <the same paths>
```

Expected: all pass, no new warnings. The pre-commit hooks run on every commit; never skip them.

## Rollback

Revert the merge commit. Nothing is migrated and no stored data changes shape. With the change reverted the poller reads only `AIFACTORY_INTAKE_REPOS`, as before; that variable is still set in factory-gitops because this change does not remove it. Short of a revert, leaving `AIFACTORY_INTAKE_WEBHOOK_SECRET` unset turns the webhook off, and a repo is taken out of discovery by deleting its `.factory.yml`.

## Deviations

- Scope item 6 of the scout's list, the GitLab group webhook, is deferred. #2173 (W2b, GitLab parity) is open and another team is editing the GitLab provider in this wave. GitLab and GitHub Enterprise repos keep using `AIFACTORY_INTAKE_REPOS` until a follow-up issue adds their discovery. The team lead files that follow-up when the PR opens.

## Draft review

Pending.

## Evidence

None yet.

## Review triage

None yet.
