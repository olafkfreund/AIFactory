---
status: approved
issue: 2174
spec: spec/2026-12-05-2174-factory-yml-onboarding.md
coders:        # this wave is Fable-only (owner decision 2026-12-05): every step goes to the team's Claude implementer
  1: claude    # independent: no Deps, passes its own check alone
  2: claude    # independent: no Deps, passes its own check alone (the same session as step 1 is fine)
  3: claude    # wave rule; sequential after 1 and 2, same implementer session
  4: claude    # heavy; sequential after 3, same implementer session
  5: claude    # heavy; sequential after 4, same implementer session
  6: claude    # wave rule; documentation after 5
tiers:
  1: "standard — new parser, local logic, own unit tests"
  2: "standard — one read-only query on the exactly-once store, with a regression check"
  3: "standard — new discovery logic with an injected reader and a regression check for the trusted-branch rule"
  4: "heavy — concurrency: a loop, a background worker thread and a cross-thread refresh flag"
  5: "heavy — security: a public route authenticated only by an HMAC, and an auth-middleware exemption"
  6: "light — documentation and a docstring, checked by the existing hooks"
reviewers:
  - codex (plan)   # plan review before approval, a provider other than the planner
  - codex (diff)   # diff review after step 6, a provider other than the implementer
files:
  - plan/2026-12-05-2174-factory-yml-onboarding.md
  - apps/backend/intake/factory_yml.py                 # new
  - tests/test_factory_yml.py                          # new
  - apps/backend/intake/processed_store.py             # one read-only function
  - tests/test_intake_processed_store.py
  - apps/web-server/server/services/intake_poller.py
  - tests/test_intake_poller_service.py
  - apps/web-server/server/routes/intake_webhook.py    # new
  - tests/test_intake_webhook.py                       # new
  - apps/web-server/server/main.py                     # register the route
  - apps/web-server/server/auth.py                     # one public prefix
  - apps/web-server/.env.example
  - docs/docs/environment-reference.md
  - CHANGELOG.md
dependencies: []
---

# Plan: Onboard a repo with `.factory.yml`, not an environment variable

Issue olafkfreund/AIFactory#2174, part of olafkfreund/Factory#3864 (W3). Base branch `dev`. Branch `feat/2174-factory-yml-onboarding`.

## Approved decisions (copied from the spec)

- **D1 schema.** `.factory.yml` version 1 has exactly these top-level keys: `version` (required, integer 1), `change_mode`, `base_branch`, `tiers`, `approvers`, `verify_lane`, `secret_refs`, `docs`. Unknown keys and wrong types fail closed: the repo is not onboarded and one warning is logged. Only `change_mode` and `base_branch` are consumed in this change; the rest is validated and carried.
- **D2 discovery.** Candidates are registry projects whose `repo_identity` starts with `github.com/`. The file is read through `_provider_for(cfg)` in two GETs, **neither with a `ref`**: the root listing of the default branch (`/repos/<o>/<r>/contents`), then the blob by the `sha` from that listing (`/repos/<o>/<r>/git/blobs/<sha>`). No entry means not onboarded (silent). A symlink, directory, oversize or invalid file, or a parser failure of any kind, means not onboarded (one warning, repeated only when the message changes). Any other read error keeps the previous config for that project. One bad repo never stops the pass.
- **Vendored providers.** `apps/backend/runners/github/**` is a vendored copy, checked byte for byte by `.github/workflows/factory-github-drift.yml`. **No step edits it.**
- **D3 refresh.** `poller_loop` starts a discovery pass every 300 s or when `request_refresh()` was called, in a background worker thread, at most one at a time. Polling does not wait for it. Injected `repos` means no discovery (today's behaviour, existing tests unchanged).
- **D4 webhook.** `POST /api/intake/webhook/github`. Secret from `AIFACTORY_INTAKE_WEBHOOK_SECRET`; unset means 404. Body read as a stream, cut off at 5 MiB (413). `X-Hub-Signature-256` must match `sha256=` plus 64 hex digits, then HMAC-SHA256 of the raw body with `hmac.compare_digest`; anything else is 401. It only calls `request_refresh()`; it never passes a repo or project id on.
- **D5 env fallback.** `AIFACTORY_INTAKE_REPOS` still works, with one deprecation warning at start. Discovery wins for a repo in both, but the env spelling of `repo` is kept. A discovered repo that is not in the env takes the spelling of its latest claim in `processed_store`, so claims survive the removal of the variable.
- **D6 credentials.** No new credential store and no new token path.
- **Deferred:** GitLab group webhook and GitLab/GHE discovery (see Deviations), a public `api_get` on `HttpGitHubProvider` in the Factory hub, a multi-installation token for the poller thread.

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

   Rules (each breach raises `FactoryYmlError`; `parse` raises nothing else):
   - `len(text.encode()) <= MAX_BYTES`. Wrap `yaml.safe_load(text)` in `except Exception` and raise `FactoryYmlError("not valid YAML") from None`. The result is a `dict`.
   - `version` present and `type(v) is int and v == 1`.
   - `set(doc) - ALLOWED` is empty. The message lists at most five unknown keys, each through `repr()` and cut to 40 characters. A non-string key is an unknown key.
   - `change_mode`, `verify_lane`: `str` matching `^[A-Za-z0-9_-]{1,64}$`.
   - `base_branch`: `str` matching `^[A-Za-z0-9._/-]{1,255}$`, not starting with `-` or `/`, no `..`.
   - `tiers`: `dict`; keys in `{t.value for t in pfactory.tiers.Tier}` (`apps/backend/pfactory/tiers.py:63`); values are lists of stages from `("intent", "spec", "plan")`.
   - `approvers`: list of `str` matching `^[A-Za-z0-9][A-Za-z0-9-]{0,38}$`.
   - `secret_refs`: list of `str` matching `^[A-Za-z_][A-Za-z0-9_]{0,127}$`.
   - `docs`: list of `str`, 1 to 512 characters, no leading `/`, no backslash, no `..` path segment.
   - Every list: a real `list`, at most 50 items, no duplicates.
   - Use `re.fullmatch` for every pattern.
   Tests, one assertion group each: a full valid file round-trips to the dataclass; a minimal `version: 1` file gives the defaults; then one failing case per rule above (unknown top-level key, unknown tier, unknown stage, `version: true`, `version: 2`, missing version, non-mapping document, string where a list is expected, `base_branch: ../x`, `base_branch` with a trailing newline, `docs: [/etc/passwd]`, `docs: [a/../b]`, `secret_refs: ["ghp_abc-123!"]`, 51 items, duplicate item, oversize text, broken YAML). Two more:
   - `x: 2001-99-99` and `a: 2001-13-45T00:00:00Z` raise `FactoryYmlError` (PyYAML raises a bare `ValueError` for an impossible date, not a `yaml.YAMLError`);
   - the error for a bad `secret_refs` value does not contain the value.
   Traps:
   - `isinstance(True, int)` is true in Python; use `type(v) is int`.
   - PyYAML error text quotes the document. Never put `str(exc)` or any value from the file into the message; name the key only. The caller logs the message.
   - `yaml.safe_load` only, never `yaml.load`.
   - `safe_load` keeps the last of two duplicate keys without an error. Accepted; do not add a custom loader.
   - `re.match` with `$` accepts a trailing newline; `re.fullmatch` does not.
   - Import `Tier` as `from pfactory.tiers import Tier` (the backend dir is on `sys.path`; `apps/backend/intake/poller.py` imports it the same way). Do not export from `intake/__init__.py`.
   - Test files start with the same `sys.path` shim as `tests/test_intake_poller_service.py:19-21`.

2. `apps/backend/intake/processed_store.py:213-238`: add `repo_spelling` after `claimed_at`; tests in `tests/test_intake_processed_store.py` → verify by `pytest tests/test_intake_processed_store.py -q`
   Deps: none

   ```python
   def repo_spelling(repo: str, *, path: Path | None = None) -> str | None:
       """The spelling of ``repo`` on its most recent claim, or None.

       Claims are keyed by the exact repo string. Discovery (#2174) names a repo
       in lower case, so it asks here first and reuses the spelling the claims
       already carry, with or without a ``github:`` prefix.
       """
       key = repo.lower()
       with _connect(path) as conn:
           rows = conn.execute(
               "SELECT repo, MAX(processed_at) FROM intake_processed "
               "WHERE lower(repo) IN (?, ?) GROUP BY repo ORDER BY 2 DESC",
               (key, f"github:{key}"),
           ).fetchall()
       if len(rows) > 1:
           logger.warning(
               "intake claims for %s exist under %d spellings; using the latest", key, len(rows)
           )
       return rows[0][0] if rows else None
   ```

   Tests: a claim under `O/R` → `repo_spelling("o/r") == "O/R"`; a claim under `github:O/R` → `"github:O/R"`; no claim → `None`; two spellings → the one claimed last, and one warning; a claim under `gitlab:o/r` is not returned; a `path` that is a directory → `sqlite3.Error` propagates.
   Traps:
   - Unlike its neighbours, this function does **not** swallow `sqlite3.Error`. "The store could not be read" must not look like "no claims": the caller (step 3) lets it fail the whole discovery pass, the loop keeps its current list, and the next pass retries.
   - Known limit, recorded under Deviations: when claims for one repo exist under two spellings (an operator re-spelled the env entry in the past), only the latest spelling is used and the older claims are not found. That is the state such a deployment is already in today, because the store has always looked up the exact string.
   - The module already has `logger` (`processed_store.py:25`).
   - Read-only. Do not change the schema, the primary key or any existing query: this table is the exactly-once guard.
   - `processed_at` is ISO text written by `_iso()` (`processed_store.py:97`), so `ORDER BY processed_at DESC` is chronological.
   - Existing tests pass `path=tmp_path / "x.db"`; do the same.

3. `apps/web-server/server/services/intake_poller.py:85-148`: discovery and merge, after `load_repo_configs`; tests in `tests/test_intake_poller_service.py` → verify by `pytest tests/test_intake_poller_service.py -q`
   Deps: 1, 2
   Add (names are part of the plan; steps 4 and 5 and the tests use them):

   ```python
   FACTORY_YML = ".factory.yml"

   def discover_repo_configs(projects, read_file, previous=()) -> list[RepoConfig]: ...
   def merge_repo_configs(discovered, env_repos, spelling=lambda repo: None) -> list[RepoConfig]: ...
   def resolve_repo_configs(env_repos, previous=()) -> list[RepoConfig]: ...
   def _read_factory_yml(cfg: RepoConfig) -> str | None: ...
   def _api_getter(provider): ...
   ```

   - `discover_repo_configs`: no I/O of its own. For `project_id, project` in `sorted(projects.items())`: take `project.get("repo_identity")`; skip unless it is a `str` starting with `github.com/` with a non-empty rest; `repo` is the rest. Skip a repo already seen in this pass, with one `logger.warning` naming both project ids. Build `cfg = RepoConfig(provider="github", repo=repo, project_id=project_id)`. Then, inside one `try` per project:
     - `text = read_file(cfg)`; `None` → not onboarded; forget any remembered warning for the project.
     - `parsed = factory_yml.parse(text)` → append `dataclasses.replace(cfg, change_mode=parsed.change_mode, base_branch=parsed.base_branch)`; forget any remembered warning.
     - `except FactoryYmlError as exc` (from the reader or the parser) → not onboarded; warn `"intake discovery: %s (%s) not onboarded: %s"` once per distinct `(project_id, message)`, remembered in a module-level `dict[str, str]`. Pass the message through `factory_common.logsafe.sanitize_log` (used the same way in `routes/copilot_mcp.py:40`).
     - `except Exception as exc` → `logger.warning("intake discovery: could not read %s for %s (%s); keeping previous state", ...)` with `type(exc).__name__` only, and append the entry of `previous` with the same `project_id` and the same repo, if there is one. Compare repos by `_declared_ref(entry).lower()`, because a previous entry may carry the env or store spelling.
   - `merge_repo_configs`: key is `_declared_ref(cfg).lower()` (`intake_poller.py:143`). Result is the discovered entries, then the env entries whose key was not discovered. A discovered entry whose key is in the env keeps `repo=env.repo`. A discovered entry that is not in the env gets `repo=spelling(cfg.repo) or cfg.repo`.
   - `_read_factory_yml(cfg)`: the real reader, same shape as `_fetch_issues` (`intake_poller.py:158`):

     ```python
     async def _go():
         provider = _provider_for(cfg)
         get = _api_getter(provider)
         base = f"/repos/{provider.repo}"
         try:
             # No ref: GitHub lists the default branch. Never add one (spec D2).
             listing = await get(f"{base}/contents")
         except Exception as exc:
             if _is_not_found(exc):
                 raise FactoryYmlError("repository not found or not readable") from None
             raise
         entries = listing if isinstance(listing, list) else []
         entry = next((e for e in entries if isinstance(e, dict) and e.get("name") == FACTORY_YML), None)
         if entry is None:
             return None
         sha, size = entry.get("sha"), entry.get("size")
         if (
             entry.get("type") != "file"            # the listing reports a symlink as "symlink"
             or type(size) is not int or size > factory_yml.MAX_BYTES
             or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40,64}", sha)
         ):
             raise FactoryYmlError("must be a regular file of at most 64 KiB")
         try:
             blob = await get(f"{base}/git/blobs/{sha}")
         except Exception as exc:
             if _is_not_found(exc):           # a submodule entry has no blob
                 raise FactoryYmlError("must be a regular file of at most 64 KiB") from None
             raise
         if not isinstance(blob, dict) or blob.get("encoding") != "base64":
             raise FactoryYmlError("unexpected blob encoding")
         try:
             return base64.b64decode(blob.get("content") or "").decode("utf-8")
         except ValueError:                   # binascii.Error and UnicodeDecodeError
             raise FactoryYmlError("not UTF-8 text") from None
     return _run_async(_go())
     ```

   - `_api_getter(provider)`: return `provider.api_get` when the provider has it (gh-CLI `GitHubProvider`, `github_provider.py:553`). Otherwise, when it has `_client` (`HttpGitHubProvider`, `http_github_provider.py:131`), return

     ```python
     async def get(endpoint: str):
         # shortcut: reaches into HttpGitHubProvider._client because the vendored
         # provider has no api_get; switch to it when the Factory hub adds one.
         async with provider._client() as client:  # noqa: SLF001
             resp = await client.get(endpoint)
             resp.raise_for_status()
             return resp.json()
     ```

     Otherwise raise `NotImplementedError` (a read error: previous state kept).
   - `_is_not_found(exc)`: true when `getattr(getattr(exc, "response", None), "status_code", None) == 404` (httpx) or `"HTTP 404" in str(exc)` (gh CLI: `GHCommandError`, `gh_client.py:233`).
   - `resolve_repo_configs(env_repos, previous)`: guarded by a module-level `_discovery_lock = threading.Lock()` so that only one pass runs in the process, even across a lifespan restart that leaves an old worker thread behind:

     ```python
     if not _discovery_lock.acquire(blocking=False):
         raise RuntimeError("intake discovery is already running")
     try:
         projects = project_registry.load_projects()
         found = discover_repo_configs(projects, _read_factory_yml, previous)
         return merge_repo_configs(found, env_repos, processed_store.repo_spelling)
     finally:
         _discovery_lock.release()
     ```

     Import `project_registry` inside the function (`from .. import project_registry`). A `sqlite3.Error` from `repo_spelling` propagates: the pass fails as a whole and the caller keeps its list.
   - Add `# shortcut: up to two GETs per GitHub-bound project per pass, in sequence; batch or cache by ETag when the fleet passes ~100 projects` above the loop in `discover_repo_configs`.
   - Add the public names to `__all__` (line 45).
   Tests (new, in `tests/test_intake_poller_service.py`):
   - With a fake `read_file` and plain dict projects:
     - (a) valid file → one `RepoConfig` with `provider == "github"`, `repo == "o/r"`, the project id, and the file's `base_branch` and `change_mode`;
     - (b) invalid file → `[]` and exactly one warning across two passes with the same message;
     - `None` → `[]`, and a repo that was in `previous` is dropped;
     - reader raises `RuntimeError` → the `previous` entry is kept (also when it is spelled `O/R`); with no previous entry the result is `[]`;
     - three projects, the middle one's reader raises `FactoryYmlError`, the first raises `RuntimeError` → the third is still onboarded (one bad repo never stops the pass);
     - `repo_identity` of `gitlab.com/g/p`, `github.com/`, `None`, or missing → skipped, reader not called;
     - two projects with the same identity → one config, for the lower project id.
   - `merge_repo_configs`: env-only repo kept; repo in both → discovered `project_id` and `base_branch`, env spelling `O/R`; discovered-only with `spelling=lambda r: "github:O/R"` → that spelling; discovered-only with no claim → `o/r`.
   - Process-wide guard: with `_read_factory_yml` monkeypatched to block on a `threading.Event`, start `resolve_repo_configs` in a thread; a second call raises `RuntimeError` at once; after the event is set and the thread joined, a third call succeeds (the lock is released, also after an exception).
   - Store failure: `processed_store.repo_spelling` monkeypatched to raise `sqlite3.OperationalError` → `resolve_repo_configs` raises it (it does not return a lower-case spelling).
   - Cutover: `resolve_repo_configs` with `load_projects` and `_read_factory_yml` monkeypatched, `AIFACTORY_INTAKE_DB` pointing at a temp DB holding a claim for `O/R`, and **no** env repos → the config's `repo` is `O/R`, and `processed_store.claimed_at(cfg.repo, n)` finds the claim.
   - `_read_factory_yml` with `ip._provider_for` monkeypatched to a fake provider whose `api_get` records its calls:
     - the calls are exactly `("/repos/o/r/contents",)` then `("/repos/o/r/git/blobs/<sha>",)`: one positional argument each, no params, and the string `ref` appears in neither (this is the "never from a PR or feature branch" check);
     - a base64 blob decodes to the text;
     - a listing without the entry → `None` and no second call;
     - an entry with `type: "symlink"`, `type: "dir"`, `size` over the cap, or a `sha` of `../x` → `FactoryYmlError` and no second call;
     - a listing error with `response.status_code == 404`, and one whose text contains `HTTP 404` → `FactoryYmlError`;
     - any other listing error propagates unchanged.
   - `_api_getter` with a real `HttpGitHubProvider(_repo="o/r", _token="t", _transport=httpx.MockTransport(...))`: the two GETs reach the transport with `Authorization: Bearer t`, and a 404 raises an error that `_is_not_found` accepts.
   Traps:
   - **Do not edit anything under `apps/backend/runners/github/`.** It is vendored from the Factory hub and `.github/workflows/factory-github-drift.yml` fails the PR on any byte of drift. #2173 (W2b) is also working there.
   - Do not pass `params` to `GitHubProvider.api_get`: `gh_client.py:580-582` turns params into `-f` flags, which make `gh api` send a POST.
   - `gh_client.py:214` logs a warning for every failed `gh` call before it raises. That is why the reader lists the root (a 200 whether or not the file exists) and does not GET the file path. Do not "simplify" it to one contents call on the path: that call also follows symlinks.
   - `gh_client.py:220-230` maps any stderr containing `403` or `429` to `RateLimitExceeded`. That is a read error here (keep previous), not a 404. Do not special-case it.
   - `_run_async` is `asyncio.run` (`intake_poller.py:151`): `_read_factory_yml` and `resolve_repo_configs` must only run in a worker thread, never on the event loop. `load_projects()` and `repo_spelling()` are blocking DB reads for the same reason.
   - `repo_identity` is already lower case (`project_identity.py:34`). Do not re-normalise it and do not lower-case env entries.
   - Never log file content or `str(exc)` of a read error (a provider error can quote a URL or a header). Type name only.
   - Module-level imports stay cheap (see the test file's docstring): `base64`, `dataclasses` and `re` at the top are fine; `factory_yml` joins the existing `from intake ...` block at line 31; `project_registry` and `sanitize_log` are imported inside the functions with `# noqa: PLC0415`, as line 213 does.
   - Leave `load_repo_configs` and its tests untouched.

4. `apps/web-server/server/services/intake_poller.py:417-472` (`poller_loop`): background refresh and the deprecation warning; tests in `tests/test_intake_poller_service.py` → verify by `pytest tests/test_intake_poller_service.py tests/test_intake_poller.py -q`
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
     discovery: asyncio.Task | None = None
     discovery_started: float | None = None
     ```

   - At the top of the `while` body, before the poll `try`:

     ```python
     if discover:
         if discovery is not None and discovery.done():
             try:
                 found = discovery.result()
             except Exception:  # noqa: BLE001 — discovery must never kill the poller
                 logger.warning(
                     "intake discovery failed; keeping %d repos", len(repos), exc_info=True
                 )
             else:
                 if len(found) != len(repos):
                     logger.info("intake discovery: %d repos", len(found))
                 repos = found
             discovery = None
         if discovery is None and (
             discovery_started is None
             or _refresh_requested.is_set()
             or time.monotonic() - discovery_started >= _DISCOVERY_TTL_S
         ):
             _refresh_requested.clear()
             discovery_started = time.monotonic()
             # One pass at a time, off the loop; polling does not wait for it.
             discovery = asyncio.create_task(
                 asyncio.to_thread(resolve_repo_configs, env_repos, tuple(repos))
             )
     ```

   - Wrap the `while` loop in `try: ... finally:` and in the `finally` do `if discovery is not None: discovery.cancel()`, so it also runs when the lifespan cancels the loop task (`main.py:360-365`). Cancelling does not stop the worker thread; `_discovery_lock` (step 3) is what keeps a restarted loop from running a second pass beside it. The restarted loop's first pass then fails with `RuntimeError`, is logged, and is retried after the TTL or on the next refresh request.
   - Keep the "intake poller started" log line and everything from line 432 down as it is.
   Tests (new). Each resets module state with `monkeypatch.setattr(ip, "_refresh_requested", threading.Event())`:
   - (a, through the real resolver) `AIFACTORY_INTAKE_REPOS` unset; `project_registry.load_projects` monkeypatched to return one project with `repo_identity: "github.com/o/r"`; `ip._provider_for` monkeypatched to a fake provider that serves a listing and a blob for a `.factory.yml` with `base_branch: dev` and `change_mode: migration`; `processed_store.repo_spelling` monkeypatched to return `None`; fake `poll_once` records `repos` and sets `stop` once it sees a non-empty list; `interval=0.01`. Assert the polled `RepoConfig` is `("github", "o/r", <project id>, "migration", "dev")`. Nothing is injected and nothing restarts.
   - Later onboarding, also through the real resolver: the same fakes, but `load_projects` returns `{}` on its first call and the project afterwards, `_DISCOVERY_TTL_S` set to `0` → the first polls see no repo and a later tick polls the new one.
   - Shutdown and restart: `_read_factory_yml` blocks on a `threading.Event`; start `poller_loop`, wait until the pass is running, cancel the loop task (as the lifespan does) and await it; start a second `poller_loop`: its `poll_once` runs, the blocked reader has still been entered exactly once, and one "intake discovery failed" warning is logged. Release the event and join before the test ends.
   - `request_refresh()` with the TTL left at 300: a second pass starts, and the flag is clear afterwards.
   - One pass in flight: `resolve_repo_configs` monkeypatched to block on a `threading.Event` and count its calls, TTL `0`, `request_refresh()` called every tick; after five ticks of `poll_once` the count is still 1 and `poll_once` has run five times (polling continues while a pass is pending). Release the event before the test ends.
   - `resolve_repo_configs` raising → the loop keeps the previous list and still polls.
   - (d) `AIFACTORY_INTAKE_REPOS` set and `resolve_repo_configs` monkeypatched to `lambda env, prev: ip.merge_repo_configs([], env)`: the env repo is polled from the first tick, and exactly one log record contains `deprecated`.
   - `repos=[...]` injected: `resolve_repo_configs` (monkeypatched to raise) is never called. The two existing loop tests at lines 124 and 144 must pass unchanged.
   Traps:
   - `time` and `threading` are not imported in this module yet; add them at the top. `asyncio` is imported inside `poller_loop` (line 426), so annotate the task variable in a way that does not need a module-level `asyncio` (the file has `from __future__ import annotations`, so the annotation above is fine).
   - Never `await` the discovery task inside the loop and never wrap it in `asyncio.wait_for`: a timed-out `to_thread` keeps running, and the next pass would then overlap it and race on the remembered-warning dict.
   - Clear the flag when a pass **starts**, not when it ends: a webhook that arrives during a pass must cause another pass.
   - A hung provider call cannot block discovery for ever: `gh_client.py:85` (30 s) and `http_github_provider.py:87` (10 s) bound every call.
   - Pass `tuple(repos)` to the thread, not the list the loop goes on using.
   - A heavy step needs a red line in Evidence: run the "(a, through the real resolver)" test before the loop change and record the failure.

5. `apps/web-server/server/routes/intake_webhook.py` (new), `apps/web-server/server/main.py:40-56` and `:641`, `apps/web-server/server/auth.py:269-295`, `tests/test_intake_webhook.py` (new): the webhook → verify by `pytest tests/test_intake_webhook.py -q`
   Deps: 4
   - Route module, about 70 lines:

     ```python
     router = APIRouter()
     _MAX_BODY = 5 * 1024 * 1024
     _SIGNATURE = re.compile(r"sha256=[0-9a-f]{64}")
     _REFRESH_EVENTS = {"installation", "installation_repositories"}

     @router.post("/webhook/github", status_code=202)
     async def github_webhook(request: Request) -> dict[str, bool]:
         secret = (os.environ.get("AIFACTORY_INTAKE_WEBHOOK_SECRET") or "").strip()
         if not secret:
             raise HTTPException(status_code=404)
         ...
     ```

     In this order:
     1. Size by header: a `Content-Length` that is not an integer → 400; above `_MAX_BODY` → 413. Nothing is read yet.
     2. Read as a stream with a hard stop:

        ```python
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > _MAX_BODY:   # check before keeping the chunk
                raise HTTPException(status_code=413)
            body += chunk
        ```

        Never call `await request.body()`: it buffers the whole request first.
     3. Signature: `header = request.headers.get("X-Hub-Signature-256", "")`; if `not _SIGNATURE.fullmatch(header)` → 401. Then `expected = "sha256=" + hmac.new(secret.encode(), bytes(body), hashlib.sha256).hexdigest()` and `if not hmac.compare_digest(expected, header)` → 401. Both 401s are a bare `HTTPException(status_code=401)`.
     4. Only now read `X-GitHub-Event`. `installation` and `installation_repositories` → refresh. `push` → `json.loads(body)` inside `try/except ValueError`, then a helper `_push_touches_factory_yml(payload) -> bool` that checks every type before it reads a field: `payload` is a dict; `payload.get("repository")` is a dict whose `default_branch` is a non-empty `str`; `payload.get("ref") == f"refs/heads/{default_branch}"`; `payload.get("commits")` is a list; and some element that is a dict has, under `added`, `modified` or `removed`, a list containing `.factory.yml`. Anything of another shape is `False`, never an exception. Not JSON → no refresh, still 202. Any other event → no refresh.
     5. `if refresh: intake_poller.request_refresh()`; return `{"refresh": refresh}`.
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

   Tests (`tests/test_intake_webhook.py`). `ip.request_refresh` is monkeypatched to a counter in every test.
   - On a bare `FastAPI()` app with the router under `/api/intake` and `fastapi.testclient.TestClient`:
     - (c) secret set, correct signature, `X-GitHub-Event: installation` → 202, `{"refresh": true}`, one refresh;
     - (c) wrong signature → 401, no refresh; missing header → 401; header without the `sha256=` prefix → 401; `sha256=` followed by non-ASCII text (sent as raw header bytes), upper-case hex, or 63 digits → 401, not a 500;
     - secret unset → 404 even with a signature; secret set to spaces → 404;
     - `push` to the default branch touching `.factory.yml` → refresh; `push` to `refs/heads/feature` touching it → no refresh; `push` to the default branch not touching it → no refresh; a signed `push` whose body is not JSON → 202, no refresh;
     - `ping` → 202, no refresh;
     - `Content-Length` above the cap → 413;
     - early cut-off, called directly because `TestClient` buffers a streamed body before the app sees it (`starlette/testclient.py`): with `_MAX_BODY` monkeypatched to 16, build `starlette.requests.Request(scope, receive)` with no `content-length` header and a `receive` stub that hands out ten 8-byte `http.request` chunks (`more_body: True`) and counts its calls; `await github_webhook(request)` raises `HTTPException` 413 and the stub was called at most three times (it stopped reading at the cap);
     - signed `push` bodies of valid JSON but the wrong shape → 202, `{"refresh": false}`, never a 500: `repository` is a string, `repository` is `null`, `commits` is a string, a commit is a number, `added` is a number, the whole payload is a list;
     - the counter was called with no arguments (nothing from the payload is passed on).
   - Through the real app (pattern: `tests/test_build_backend_503.py:46-55`): `monkeypatch.setattr(get_settings(), "DISABLE_AUTH", False)`, `from server.main import create_app`, `TestClient(create_app())` without a `with` block (no lifespan, so no poller starts):
     - a correctly signed `installation` request with **no** `Authorization` header → 202 (the route is mounted and the middleware lets it through);
     - the same request unsigned → 401; with the secret unset → 404;
     - `POST /api/intake/other` with no token → 401 from the middleware (the exemption is no wider than the webhook prefix).
   Traps:
   - Compute the HMAC over the **raw bytes**, never over re-serialised JSON.
   - `hmac.compare_digest` raises `TypeError` for a non-ASCII `str`. The `fullmatch` in step 3 runs first and makes both sides ASCII; keep that order.
   - Do not log the secret, the signature header or the body. One `logger.info` with the event name through `sanitize_log` and the refresh decision is enough.
   - The prefix is `/api/intake/webhook/` with the trailing slash. A shorter prefix would make any future `/api/intake/...` route public.
   - Read the secret per request, not at import, so tests can set it with `monkeypatch.setenv`.
   - Import `intake_poller` as `from server.services import intake_poller`; importing it does not start the poller.
   - `server.main` runs `create_app()` at import and sets the root logger to INFO; restore it as `tests/test_build_backend_503.py:50-52` does.
   - No replay protection and no delivery-id store: the only effect is an idempotent flag (spec D4). Do not add one.
   - The repo's `security-lint` and banned-constructs gates run in the hooks and in CI. If one flags the new route, fix the code; do not add an allowlist entry.
   - A heavy step needs a red line in Evidence: run the bad-signature test before the signature check exists and record the failure.

6. Docs: `apps/web-server/server/services/intake_poller.py:1-15` (module docstring), `apps/web-server/.env.example:115-117`, `docs/docs/environment-reference.md:340-350`, `CHANGELOG.md:1-2` → verify by `pre-commit run --files <the four files>` and `grep -n AIFACTORY_INTAKE_WEBHOOK_SECRET apps/web-server/.env.example docs/docs/environment-reference.md` (one hit in each)
   Deps: 5
   - Docstring: `AIFACTORY_INTAKE_REPOS` is a deprecated fallback; repos are discovered from registry projects with a `.factory.yml` on the default branch; name `AIFACTORY_INTAKE_WEBHOOK_SECRET`.
   - `.env.example:117`: replace the comment with `# DEPRECATED (removed next release): JSON list; use .factory.yml on the repo's default branch`, and add `# AIFACTORY_INTAKE_WEBHOOK_SECRET=     # GitHub App webhook HMAC secret; webhook is off when unset`.
   - `environment-reference.md:348`: the `AIFACTORY_INTAKE_REPOS` row becomes "Deprecated, removed in the next release. JSON list of repos; superseded by `.factory.yml` discovery." Add a row for `AIFACTORY_INTAKE_WEBHOOK_SECRET` (default none, not required, "HMAC secret for `POST /api/intake/webhook/github`; the route answers 404 when unset"). Under the table add a short "Repo onboarding" paragraph: the schema from D1 as a YAML block, read from the default branch only, picked up within about five minutes or within about a minute with the webhook.
   - `CHANGELOG.md` under `## [Unreleased]`: an `### Added` entry (repo onboarding by `.factory.yml`, discovery refresh, GitHub webhook) and a `### Deprecated` entry (`AIFACTORY_INTAKE_REPOS`), both ending `(#2174)`.
   Traps:
   - The charts do not name either variable (`grep -rn INTAKE charts` is empty). Do not add them: wiring the secret is the owner's factory-gitops step.
   - `tests/test_scan_secrets.py` reads `.env.example`. Leave the new variable's value empty.
   - Follow the wording style of the existing CHANGELOG entries (one sentence per entry, user-visible effect first).

## Post-merge

Owner steps. None of them is done by this change, and until they are done the environment variable keeps intake working:

1. GitHub App: grant Contents (read), Pull requests, Actions and Checks; set the webhook URL to `https://<aifactory-host>/api/intake/webhook/github`; subscribe to `installation`, `installation_repositories` and `push`.
2. Create the webhook secret, store it in the cluster's secret store and expose it to the AIFactory web server as `AIFACTORY_INTAKE_WEBHOOK_SECRET` (factory-gitops).
3. Add a `.factory.yml` to the default branch of each repo now in `AIFACTORY_INTAKE_REPOS`, confirm `intake discovery: N repos` in the web-server log, then remove `AIFACTORY_INTAKE_REPOS` from factory-gitops. Claims keep their repo spelling across the removal (step 2 and 3), so no issue is routed twice and the self-heal keeps its timestamps.

## Tests

```bash
cd <worktree> || exit 1
ln -sfn /mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv apps/backend/.venv   # only if the hook needs it
apps/backend/.venv/bin/python -m pytest \
  tests/test_factory_yml.py tests/test_intake_processed_store.py \
  tests/test_intake_poller_service.py tests/test_intake_poller.py tests/test_intake_webhook.py -q
ruff check apps/backend/intake apps/web-server/server/services/intake_poller.py \
  apps/web-server/server/routes/intake_webhook.py tests/test_factory_yml.py tests/test_intake_webhook.py
ruff format --check <the same paths>
git diff --stat origin/dev -- apps/backend/runners/github   # must print nothing
```

Expected: all pass, no new warnings, and no change under the vendored provider tree. The pre-commit hooks run on every commit; never skip them.

## Rollback

Revert the merge commit. Nothing is migrated and no stored data changes shape. With the change reverted the poller reads only `AIFACTORY_INTAKE_REPOS`, as before; that variable is still set in factory-gitops because this change does not remove it. Short of a revert, leaving `AIFACTORY_INTAKE_WEBHOOK_SECRET` unset turns the webhook off, and a repo is taken out of discovery by deleting its `.factory.yml`.

## Deviations

- Codex diff review round 1 (builder): explicit YAML `null` on an optional key now fails closed (parser change plus tests); `repo_spelling` matches a padded claim via `trim`; the env reference gained the schema example, refresh timing and removal notice. Rollout signal for a same-count cutover (finding 3) is left as is: the `intake discovery: N repos` log only fires on a count change, so the owner verifies a cutover by the `deprecated` warning disappearing after the env variable is removed.
- Scope item 6 of the scout's list, the GitLab group webhook, is deferred. #2173 (W2b, GitLab parity) is open and another team is editing the GitLab provider in this wave. GitLab and GitHub Enterprise repos keep using `AIFACTORY_INTAKE_REPOS` until a follow-up issue adds their discovery. The team lead files that follow-up when the PR opens.
- The scout's scope and the first spec draft read the file with one contents call and added `api_get` to `HttpGitHubProvider`. The plan review showed that the provider tree is vendored and drift-checked. The spec was revised and re-approved (commits `7733bab4`, `87fa5445`): root listing plus blob, no provider edit. A hub `api_get` is a follow-up for the team lead to file against olafkfreund/Factory.
- Known limit from plan review round 2: if `processed_store` holds claims for one repo under two spellings, discovery uses the latest spelling and the older claims are not found. Making the store's keys case-insensitive is a migration of the exactly-once store and is left to a follow-up issue.
- Diff re-review fixes for steps 1–3. The parser validates list item types before duplicate detection, so recursive YAML aliases raise `FactoryYmlError` and discovery drops the prior config. Claim lookup uses `parse_repo_ref` like routing and preserves the exact latest stored GitHub spelling. The fallback merge keeps every undiscovered env binding in its original order.
- Step 5 scope. Commit `14318495` regenerated `apps/web-server/openapi.yaml` so the checked-in API contract includes the mounted webhook. Commit `9a5cd46b` updated `apps/web-server/tests/test_project_authz_route_table.py` to classify the HMAC-authenticated receiver as a non-project route because it accepts no project identifier and only requests refresh.
- Owner decision. A same-count migration cannot be verified by the merged repo count or by the disappearance of the env deprecation warning. Any change to the pre-removal cutover check and its logging is left to the owner.
- Steps 1–3 red before the fixes and green in the suite below. `apps/backend/.venv/bin/python -m pytest -q --tb=short tests/test_intake_processed_store.py::test_repo_spelling_matches_a_padded_claim tests/test_intake_poller_service.py::test_discover_recursive_yaml_items_drop_the_repo tests/test_intake_poller_service.py::test_merge_preserves_all_undiscovered_env_bindings_in_order` exited 1 with 5 failed and 1 passed. Three claim variants returned `None`, recursive YAML kept the previous config, and the fallback lost the first binding. The existing ASCII-space case passed.
- Step 4 red replay. Ran `apps/backend/.venv/bin/python -` with `pytest.main(["-q", "--tb=short", "tests/test_intake_poller_service.py::test_loop_discovers_through_the_real_resolver"], plugins=[BeforeLoopDiscovery()])`. The collection hook replaced only `poller_loop` in memory with its AST node from `git show 91698d10^:apps/web-server/server/services/intake_poller.py`. Exit 1, 1 failed with `TimeoutError` because the loop never polled the discovered repo.
- Step 5 red replay. Ran `apps/backend/.venv/bin/python -` with `pytest.main(["-q", "--tb=short", "tests/test_intake_webhook.py::test_bad_signature_is_401"], plugins=[HmacRegressionControl()])`. The collection hook mocked the webhook module's digest comparison to return true only in the in-process test run to simulate the missing comparison. Exit 1, 1 failed and 4 passed. The well-formed wrong digest returned 202 where the test expected 401. The step 5 commit introduced the route and its HMAC check together, so no route-only historical revision exists.
- Steps 1–5 green. `apps/backend/.venv/bin/python -m pytest tests/test_factory_yml.py tests/test_intake_processed_store.py tests/test_intake_poller_service.py tests/test_intake_poller.py tests/test_intake_webhook.py -q` exited 0 with 159 passed. `apps/backend/.venv/bin/python -m pytest apps/web-server/tests/test_project_authz_route_table.py::test_every_project_route_ws_and_mcp_tool_is_guarded -q` exited 0 with 1 passed and 9 Pydantic and Starlette deprecation warnings.
- `ruff check apps/backend/intake apps/web-server/server/services/intake_poller.py apps/web-server/server/routes/intake_webhook.py tests/test_factory_yml.py tests/test_intake_webhook.py tests/test_intake_processed_store.py tests/test_intake_poller_service.py` exited 0 with all checks passed. `ruff format --check` on the same paths exited 0 with 11 files already formatted. `git diff --exit-code origin/dev -- apps/backend/runners/github` exited 0 with no diff.
- Step 6 verification. `pre-commit run --files apps/web-server/server/services/intake_poller.py apps/web-server/.env.example docs/docs/environment-reference.md CHANGELOG.md` exited 0 with 4 hooks passed and 7 skipped for file selection. `grep -n AIFACTORY_INTAKE_WEBHOOK_SECRET apps/web-server/.env.example docs/docs/environment-reference.md` exited 0 with one match per file.

## Draft review

Codex plan review from the CLI (`codex exec --sandbox read-only`), two rounds, 2026-12-05. Codex labels a finding CONFIRMED when its own check found the gap, and REFUTED when the plan's claim did not hold; all of the findings below were real gaps in the draft.

Round 1, verdict NOT READY, seven findings, all fixed in the plan (and in the spec where the design changed; spec re-approved in `87fa5445`):

1. Blocker: step 2 edited `http_github_provider.py`, which is vendored and drift-checked (`.github/workflows/factory-github-drift.yml`). Fixed: no step edits the provider tree; the reader uses `api_get` or the provider's own client.
2. The webhook buffered the body before the size check, and `hmac.compare_digest` raises `TypeError` on a non-ASCII header. Fixed: stream with a hard stop, signature format checked first.
3. Removing the env variable changed the repo spelling and orphaned claims. Fixed: new step 2 (`processed_store.repo_spelling`) and the merge rule.
4. A contents read of the path follows symlinks, and PyYAML raises a bare `ValueError` for an impossible date, which would have aborted the pass. Fixed: root listing plus blob; the parser catches every exception; one `try` per project.
5. A timed-out discovery pass kept running and could overlap the next. Fixed: one background task, never awaited.
6. A missing file was a `gh` 404, logged as a warning on every pass. Fixed by the root listing.
7. The tests stubbed the resolver and used a bare app. Fixed: tests through the real resolver and through `create_app()` with auth on.

Round 2, verdict NOT READY, four findings; rounds were capped at two, so these fixes were not reviewed again:

1. High: with claims under two spellings of one repo, picking the latest hides the older ones; and a SQLite error looked like "no claims". Fixed in part: the error now fails the pass, and two spellings log a warning. Rejected in part: reading claims under several spellings needs a change to the exactly-once store's keys, which is a migration outside this issue; a deployment with two spellings is already in that state today. Recorded under Deviations.
2. Medium: a discovery thread can outlive the loop on a lifespan restart, and the cleanup did not run on cancellation. Fixed: process-wide `_discovery_lock`, `try/finally`, and a shutdown-and-restart test.
3. Medium: the oversize test passed through `TestClient`, which buffers, and the handler kept a chunk before checking. Fixed: check before keeping, and a direct test with an ASGI `receive` stub.
4. Medium: a signed push with a non-object `repository` would raise `AttributeError` (500). Fixed: typed helper and malformed-shape tests.

Round 2 also confirmed that round-1 findings 1, 2, 4, 6 and 7 are fixed, with one remark on 7 (the later-onboarding test still stubbed the resolver), which is fixed too. Not verified by the reviewer: live GitHub behaviour and the test suite, which does not exist yet.

## Evidence

- Steps 1-5: `pytest tests/test_factory_yml.py tests/test_intake_processed_store.py tests/test_intake_poller_service.py tests/test_intake_poller.py tests/test_intake_webhook.py -q` all pass; `ruff check` and `ruff format --check` clean on the touched files.
- Red lines for the heavy steps 4 and 5 (test failing before the code) were not recorded: the tests were written together with the code. The tests assert the behaviour directly (bad signature 401, discovery through the real resolver).
- Step 6: one `AIFACTORY_INTAKE_WEBHOOK_SECRET` hit each in `.env.example` and `environment-reference.md`.


## Review triage

None yet.
