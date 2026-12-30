---
status: approved
issue: 2174
spec: spec/2026-12-30-2174-factory-yml-on-dev.md
tiers:
  1: "standard — new parser with its own tests"
  2: "standard — one read-only query on the claim store, with tests"
  3: "heavy — security: decides which project receives a repository's issues"
  4: "heavy — concurrency: background pass, shared watch state"
  5: "heavy — security: a public route authenticated only by an HMAC"
  6: "light — documentation"
reviewers:
  - codex (plan)   # heavy plan, a provider other than the planner
  - codex (diff)   # a provider other than the implementer
files:
  - intent/2026-12-30-2174-factory-yml-on-dev.md
  - spec/2026-12-30-2174-factory-yml-on-dev.md
  - plan/2026-12-30-2174-factory-yml-on-dev.md
  - apps/backend/intake/factory_yml.py
  - tests/test_factory_yml.py
  - apps/backend/intake/processed_store.py
  - tests/test_intake_processed_store.py
  - apps/web-server/server/services/intake_poller.py
  - apps/web-server/server/routes/projects.py
  - tests/test_intake_poller_service.py
  - apps/web-server/server/routes/intake_webhook.py
  - tests/test_intake_webhook.py
  - apps/web-server/server/main.py
  - apps/web-server/server/auth.py
  - apps/web-server/openapi.yaml
  - apps/web-server/tests/test_project_authz_route_table.py
  - apps/web-server/tests/test_service_keys_registry.py
  - apps/web-server/.env.example
  - docs/docs/environment-reference.md
  - CHANGELOG.md
dependencies: []
---

# Plan: onboard a repository by `.factory.yml`, on today's dev

Port PR #2306 onto dev with the changes D1 to D6 of the spec. Repositories
without a `.factory.yml` behave as today. `AIFACTORY_INTAKE_REPOS` stays.
The PR says `Refs #2174`.

## How to port

`P=origin/feat/2174-factory-yml-onboarding` (head `97774e466`),
`MB=ab8185669`.

- New file: `git show $P:<path> > <path>`.
- Hunk that applies to dev: `git diff $MB $P -- <path> | git apply`. Never add
  `--3way` or `--index`: both stage.
- Everything else: read `git diff $MB $P -- <path>` and put it in by hand. Keep
  every dev change around it.
- Do not edit `apps/backend/runners/github/` (vendored, drift-checked).
- Do not bring over the old intent, spec or plan files.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 watched after committing a file that names the project, no restart | loop tests through the real resolver, step 4 | pre-merge |
| O2 polling without the file is as today, the variable works, one warning at most for an unreadable repo | env loop test, read-error test, merge tests, existing intake tests | pre-merge |
| O3 label intake sends the issues only to the named project | discovery tests, step 3 | pre-merge |
| O4 an invalid file is not onboarded, one log line | parser and discovery tests | pre-merge |
| O5 signed webhook refreshes early, off without the secret | tests/test_intake_webhook.py | pre-merge |

## Steps

1. `apps/backend/intake/factory_yml.py` and `tests/test_factory_yml.py` (new):
   take both from `$P`. Add `project`: in `_ALLOWED`, a `FactoryYml.project: str`
   field (first, no default), checked with `_name(doc, "project")`; missing
   raises `FactoryYmlError("project is required")`. Put `project: p` in every
   test document, the invalid ones too (including `test_explicit_null_fails_closed`,
   the error-echo and bounded-message tests), so each still fails for its own
   reason. Only the "not a mapping" and empty documents stay without it. Every
   expected `FactoryYml(...)` gets `project="p"`. New test
   `test_project_is_required`: missing, `7`, `a b` and 65 characters all raise,
   and the message holds no value from the file.
   → verify by `pytest tests/test_factory_yml.py`
   Deps: none
   Traps: never put PyYAML's error text or a file value in a message.
   Skills: none

2. `apps/backend/intake/processed_store.py:22-37,213-240` and
   `tests/test_intake_processed_store.py`: apply both hunks of `$P` with
   `git apply` (both apply cleanly): `repo_spelling` and its tests.
   → verify by `pytest tests/test_intake_processed_store.py`; the new
   `repo_spelling` tests fail with `AttributeError` without the function.
   Deps: none
   Traps: read-only query; unlike its neighbours it lets `sqlite3.Error`
   through; no schema change.
   Skills: none

3. `apps/web-server/server/services/intake_poller.py:159-231` (after
   `load_repo_configs` and at `_run_async`) and
   `tests/test_intake_poller_service.py` (append): port from `$P` the block
   "Repo discovery by .factory.yml": `FACTORY_YML`, `_discovery_warned`,
   `_discovery_lock`, `discover_repo_configs`, `merge_repo_configs`,
   `_no_spelling`, `_is_not_found`, `_api_getter`, `_read_factory_yml`,
   `resolve_repo_configs`, the new imports and `__all__` names. Keep dev's
   `_declared_ref` (`qualified_repo`) and `_provider_for`; `sanitize_log` is
   already imported at line 33.
   Changes to the ported code:
   - `discover_repo_configs(projects, read_file, previous=(), accepts=lambda cfg: True)`.
     Replace the `seen` loop. First group candidates by repository: sorted
     project ids with a `github.com/` `repo_identity` and
     `any(r.get("primary") and r.get("status") != "conflict" for r in project.get("repositories") or [])`.
     Then per repository try the candidates in order:
     - `RepoNotReadableError` (new, subclass of `FactoryYmlError`, raised by
       `_read_factory_yml` for the listing 404): warn, try the next.
     - any other exception: warn, remember "failed", try the next.
     - `FactoryYmlError` (bad file): warn, stop. Nothing for this repository.
     - text or `None`: stop. For text, parse it; onboard only if
       `parsed.project` is a candidate and `accepts(cfg for that project)`,
       else warn "file names a project that cannot take this repository".
       `accepts` raising counts as a failed read.
     - No candidate answered and one "failed": keep the `previous` entry of
       this repository whose `project_id` is still a candidate. Nothing from
       `previous` is kept otherwise.
   - Every warning goes through `_discovery_warned[project_id]`, read errors
     included (for any other exception the message is the type name only), so it
     logs once per reason. An entry is popped only when that project's own read
     succeeds and the pass has no warning for it; otherwise a bad file or a
     failing first candidate would log again on every pass.
   - A `previous` entry belongs to a repository when
     `_declared_ref(entry).lower()` matches, as in `$P`.
   - New `_accepts(cfg) -> bool`: `_resolve_project_path` and
     `_check_declared_repo(cfg.project_id, path, _declared_ref(cfg))` from
     `server.routes.from_issue` (import inside the function); `False` for no
     path or `HTTPException`.
   - `resolve_repo_configs(env_repos)`: no `previous` argument. It keeps the
     last discovered list (not the merged one) in module `_last_found`, set
     only after a whole pass succeeds, and passes `accepts=_accepts`. So env
     entries are never "kept" and collapsed.
   Tests: bring over `$P`'s discovery, merge, reader and resolver tests. The
   `_projects` helper adds `"repositories": [{"primary": True, "status": "ok"}]`;
   the YAML carries `project:` matching the test's project id; resolver and
   loop tests stub `ip._accepts` to return True; the autouse fixture resets
   `_last_found`. Previous entries in `test_discover_read_error_keeps_the_previous_entry`
   stay as they are. Replace
   `test_discover_two_projects_on_one_repo_uses_the_lower_id` with:
   - `test_discover_only_the_named_project_is_onboarded` (`a` and `z` on one
     repo, file says `z` → only `z`);
   - `test_discover_a_file_naming_an_unbound_project_onboards_nothing`;
   - `test_discover_mixed_results_leave_one_owner` (`previous` is `a`'s entry,
     `a`'s read raises, `z`'s succeeds with `project: z` → only `z`; both
     raise → only `a`; two passes with `a` failing and `z` answering warn
     once);
   - `test_discover_needs_a_primary_row` (no rows, or only a conflict row →
     the reader is not called);
   - `test_accepts_rejects_a_repo_that_is_not_the_projects_own` (real
     `_accepts`, a registry project whose `settings.gitRepo` is another
     repository → `False`; its own → `True`), and discovery with
     `accepts` False onboards nothing;
   - `test_read_error_is_warned_once` (real reader, fake provider whose listing
     raises a non-404 error, two passes → one warning; same for 404).
   → verify by `pytest tests/test_intake_poller_service.py`
   Red: the new tests, before the functions exist.
   Deps: 1, 2
   Traps: never pass `ref` or `params` to the GitHub reads; one contents call on
   the root, then the blob by sha (a path read follows symlinks); log the
   exception type only for read errors; this file runs under the strict ruff
   and mypy ratchets.
   Skills: none

4. `apps/web-server/server/services/intake_poller.py:553-613` (`poller_loop`),
   `apps/web-server/server/routes/projects.py:1090-1094`,
   `tests/test_intake_poller_service.py`: port `_DISCOVERY_TTL_S`,
   `_refresh_requested`, `request_refresh`, `_advance_discovery` and the loop
   changes (`discover`, `env_repos`, `discovery`, `try/finally` cancel).
   `_advance_discovery` starts the pass with
   `asyncio.to_thread(resolve_repo_configs, env_repos)`.
   Keep dev's `project_found` / `_watch_state.update` code as it is.
   Do not port the `AIFACTORY_INTAKE_REPOS is deprecated` warning.
   Where `_advance_discovery` takes a finished result, replace `repos = found`
   with: `if found != repos:` log the count when it changed, then
   `repos = found` and `_watch_state.follow(repos)`. An equal list keeps the old
   object and state.
   New method on `_WatchState` (`reset` stays for the loop start):
   `follow(repos)` sets `self.repos = repos` and keeps in `missing` the indexes
   of entries whose `(project_id, repo)` was missing before.
   In the missing-project warning (line 84-89) say
   "until AIFACTORY_INTAKE_REPOS or the repository's .factory.yml is corrected".
   `projects.py`: the message becomes "removed project %s is still watched by
   intake" (the existing test matches "still watched").
   Tests: bring over `$P`'s loop tests; every fake `poll_once` takes
   `(repos, deps, **_kw)`; fake `resolve_repo_configs` takes `(env)`. Replace
   `test_loop_warns_once_about_the_env_variable` with
   `test_loop_polls_env_repos_from_the_first_tick_without_a_warning`. Add
   `test_loop_watches_discovered_repos` (after a pass, `is_watched(p)` is true
   and `intake_health()["watched"] == 1`) and
   `test_a_changed_list_keeps_the_missing_state` (TTL 0; a project stays
   missing while another entry is added: health still counts 1 and it is
   logged once).
   → verify by `pytest tests/test_intake_poller_service.py tests/test_intake_poller.py tests/test_intake_round_limit.py tests/test_one_spec_per_issue.py`
   Red: `test_loop_discovers_through_the_real_resolver` and
   `test_loop_watches_discovered_repos` before the loop change.
   Deps: 3
   Traps: never await the discovery task or wrap it in `wait_for`; clear the
   refresh flag when a pass starts.
   Skills: none

5. New from `$P`: `apps/web-server/server/routes/intake_webhook.py`,
   `tests/test_intake_webhook.py`. Apply `$P`'s hunk to
   `apps/web-server/server/main.py` (import and `include_router` beside
   `from_issue.router`, line 665) and `apps/web-server/openapi.yaml` (both apply
   cleanly). By hand: add `"/api/intake/webhook/github",` with a comment
   (HMAC in the route) to `PUBLIC_PATHS`, not to `PUBLIC_PREFIXES`
   (`apps/web-server/server/auth.py:304-313`); in
   `apps/web-server/tests/test_service_keys_registry.py:599-608` add the path
   to `PUBLIC` with the reason "PUBLIC_PATHS: HMAC webhook"; in
   `apps/web-server/tests/test_project_authz_route_table.py` add a group to
   `_NON_PROJECT_GROUPS` (dev turned the set into groups): "HMAC-authenticated
   webhook; takes no project id" → `("POST", "/api/intake/webhook/github")`.
   In `test_real_app_exemption_is_only_the_webhook` also assert that a POST to
   `/api/intake/webhook/other` is 401.
   → verify by `pytest tests/test_intake_webhook.py apps/web-server/tests/test_project_authz_route_table.py apps/web-server/tests/test_service_keys_registry.py tests/saml/test_routes_login_discovery.py`
   Red: `test_bad_signature_is_401` with the digest comparison removed (returns
   202), then put it back.
   Deps: 4
   Traps: exact path only; signature format check before
   `compare_digest`; never `await request.body()`; no allowlist entry for
   `security-lint`.
   Skills: none

6. `apps/web-server/server/services/intake_poller.py:1-16` (docstring),
   `apps/web-server/.env.example:118-119`,
   `docs/docs/environment-reference.md:426-450`, `CHANGELOG.md` under
   `## [Unreleased]`: document discovery and
   `AIFACTORY_INTAKE_WEBHOOK_SECRET`. Call `AIFACTORY_INTAKE_REPOS` the list for
   repositories without a `.factory.yml`, never deprecated. In the reference
   add the webhook secret row and a short "Repo onboarding" block with the
   schema, `project:` included, default branch only, picked up within about
   5 minutes. One `### Added` CHANGELOG entry ending `(#2174)`.
   → verify by `grep -c AIFACTORY_INTAKE_WEBHOOK_SECRET apps/web-server/.env.example docs/docs/environment-reference.md`
   (1 or more each) and `grep -ci deprecat apps/web-server/server/services/intake_poller.py` (0)
   Deps: 5
   Traps: leave the variable's value empty in `.env.example`; no chart change.
   Skills: none

## Post-merge

1. Owner, when wanted: give the GitHub App Contents read, set the webhook URL
   `https://<host>/api/intake/webhook/github` (events `installation`,
   `installation_repositories`, `push`) and set
   `AIFACTORY_INTAKE_WEBHOOK_SECRET`. Without it discovery still runs every
   5 minutes.

## Tests

The step commands, then `ruff check` and `ruff format --check` on the changed
Python files. All pass. `git diff --stat origin/dev -- apps/backend/runners/github`
prints nothing. Manager, after committing: both `scripts/cq_ratchet.py` runs as
in `.github/workflows/cq-ratchet.yml` pass.

## Rollback

Revert the merge. No stored data changes. Unsetting the webhook secret turns the
route off; deleting a `.factory.yml` removes that repository from discovery.

## Deviations

None in behaviour. Two tests were added beyond step 3's list:
`test_discover_a_failed_check_counts_as_a_failed_read` and
`test_resolve_keeps_only_what_a_file_onboarded` (without the second, saving the
merged list instead of the discovered one passed every test).

From the diff review (codex-diff r1), all stricter than the ported code:

- The parser rejects YAML merge keys and repeated keys, and a `base_branch` that
  `git check-ref-format --branch` rejects.
- The gh client's own log lines are dropped during a discovery read, so an
  unreadable repository gives one warning, not one more on every pass (O2).
- `merge_repo_configs` compares repositories with `repo_form`, so an
  `AIFACTORY_INTAKE_REPOS` entry written as a github.com URL also gives way to
  the file (O3).

## Evidence

- 1 red: `pytest tests/test_factory_yml.py` with the parser as in `$P` → 8 failed (`project` unknown or not required)
- 1: `pytest tests/test_factory_yml.py tests/test_intake_processed_store.py` → 64 passed
- 2 red: `pytest tests/test_intake_processed_store.py` → 9 failed, `AttributeError: ... no attribute 'repo_spelling'`
- 2: same run as step 1 → 64 passed
- 3 red: `pytest tests/test_intake_poller_service.py` → every test errors in the new fixture, `AttributeError` on the missing discovery names
- 3: `pytest tests/test_intake_poller_service.py` → 68 passed
- 3 guards: with the project/accepts check, the once-only warning or the conflict check removed → 3, 5 and 1 failed; with the merged list saved as `_last_found` → 1 failed
- 4 red: `pytest tests/test_intake_poller_service.py -k "real_resolver or watches_discovered or onboards_a_repo or changed_list"` → 4 failed (the whole file hangs without the loop change)
- 4: `pytest tests/test_intake_poller_service.py tests/test_intake_poller.py tests/test_intake_round_limit.py tests/test_one_spec_per_issue.py` → 210 passed; `follow` replaced by `reset` → 1 failed
- 5 red: digest comparison removed → `test_bad_signature_is_401` failed, 202 == 401; path not in `PUBLIC_PATHS` → 2 failed
- 5: `pytest tests/test_intake_webhook.py apps/web-server/tests/test_project_authz_route_table.py apps/web-server/tests/test_service_keys_registry.py tests/saml/test_routes_login_discovery.py` → 144 passed
- 5: `scripts/generate-openapi-spec.py` → `openapi.yaml` unchanged
- 6: the two `grep` commands → 1 and 1; 0
- O1: `test_loop_discovers_through_the_real_resolver`, `test_loop_onboards_a_repo_added_later` → passed
- O2: `test_loop_polls_env_repos_from_the_first_tick_without_a_warning`, `test_read_error_is_warned_once`, merge tests, existing intake tests → passed
- O3: `test_discover_only_the_named_project_is_onboarded`, `..._naming_an_unbound_project_onboards_nothing`, `..._mixed_results_leave_one_owner` → passed
- O4: `tests/test_factory_yml.py`, `test_discover_invalid_file_is_skipped_with_one_warning` → passed
- O5: `tests/test_intake_webhook.py` → passed
- Final: the step 1 to 4 test files → 274 passed; the step 5 test files → 144 passed
- Lint: `ruff check` and `ruff format --check` on the 13 changed Python files → pass; strict ruff and mypy counts per file not above the base (`intake_poller.py` mypy 15 → 10)
- `git diff --stat origin/dev -- apps/backend/runners/github` → empty
- Review fixes, red: the new cases in `tests/test_factory_yml.py` and `tests/test_intake_poller_service.py` before the fix → 13 failed, 126 passed
- Review fixes: `base_branch` compared with `git check-ref-format --branch` on 347 names → no difference
- After the review fixes: the step 1 to 4 test files → 288 passed; the step 5 test files → 144 passed; `ruff check` and `ruff format --check` on the 13 Python files → pass; strict ruff 14 → 12 for `intake_poller.py`, 0 for both new modules; mypy 0 for both new modules, 10 for `intake_poller.py`

## Review triage

- codex-plan r1: 13 findings
- codex-plan r1 F1 Mixed read results could leave two owners for one repository => fixed (spec D2, step 3: one decision per repository, mixed-result test)
- codex-plan r1 F2 Read errors would log on every pass, so O2 was not true => fixed (intent O2, spec D3, step 3: once per project and reason, test through the reader)
- codex-plan r1 F3 Discovery could watch a repository that dispatch rejects => fixed (spec D2, step 3: _accepts uses _check_declared_repo)
- codex-plan r1 F4 A project whose rows are all in conflict was still onboarded => fixed (spec D2, step 3: a primary row not in conflict is required)
- codex-plan r1 F5 After a restart the variable wins until the first pass ends => fixed (spec Risks)
- codex-plan r1 F6 Auto-Fix on a second project is not stopped by O3 => fixed (intent O3 narrowed to label intake, spec Risks)
- codex-plan r1 F7 Required project key breaks the negative parser tests => fixed (step 1)
- codex-plan r1 F8 Watch state reset forgets a missing project => fixed (spec D4, step 4: follow keeps the mark)
- codex-plan r1 F9 Missing-project warning names only the variable => fixed (spec D5, step 4)
- codex-plan r1 F10 An abandoned poll can dispatch with the old list => fixed (spec Risks, known limit)
- codex-plan r1 F11 Public prefix is wider than the one route => fixed (spec D6, step 5: exact path)
- codex-plan r1 F12 Newest claim spelling only could route an old issue again => rejected: a routed issue carries factory:queued, which is skipped before any claim is read (apps/backend/intake/poller.py:142)
- codex-plan r1 F13 Intent does not list what of #2174 remains; webhook could be deferred => fixed (intent Not covered; webhook kept, it is reviewed code and O5)
- codex-diff r1: 5 findings
- codex-diff r1 F1 Nested YAML merge keys expand without a limit while parsing => fixed (this change)
- codex-diff r1 F2 A repeated project key silently keeps the last owner => fixed (this change)
- codex-diff r1 F3 The gh client logs an unreadable repository on every pass => fixed (this change)
- codex-diff r1 F4 base_branch accepts names git rejects => fixed (this change)
- codex-diff r1 F5 The claim store is scanned once per discovered repository => rejected: minor; one local scan per repository every 5 minutes, off the event loop, and discovery already states its limit of about 100 projects
