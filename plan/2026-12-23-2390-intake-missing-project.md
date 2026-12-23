---
status: approved
issue: 2390
tiers:
  1: "standard — new local logic in the poller with regression tests"
  2: "standard — adds a field to the public health response, with a test"
  3: "light — one warning after an existing action, with a test"
reviewers:
  - codex  # plan review, before approval
  - codex  # diff review; Claude implements
files:
  - plan/2026-12-23-2390-intake-missing-project.md
  - apps/backend/intake/poller.py
  - apps/web-server/server/services/intake_poller.py
  - apps/web-server/server/main.py
  - apps/web-server/server/project_registry.py
  - apps/web-server/server/routes/github.py
  - apps/web-server/server/routes/projects.py
  - tests/test_intake_poller.py
  - tests/test_intake_poller_service.py
  - docs/docs/configuration-reference.md  # what the health field means
dependencies: []
---

# Plan: a watched repository without a project is reported, not hidden (#2390)

## Why

`AIFACTORY_INTAKE_REPOS` binds each watched repository to a fixed project id.
When that project no longer exists, `_get_project_provider` raises `ValueError`
before any issue is fetched. `poll_once` then logs a full traceback on every
pass (every 30 seconds in production), and `/api/health` does not mention
intake. In production this hid a dead entry for at least five weeks.

## Proposed outcome

- **O1.** A missing project is logged once as a warning without a traceback, and once more when the project is back. Other fetch errors are logged as today.
- **O2.** `/api/health` shows how many repositories are watched and how many have no project, as counts only. `status` stays `healthy`.
- **O3.** Removing a watched project logs a warning. It is not refused.

## Design

- `server/project_registry.py` gets `ProjectNotFoundError(ValueError)`.
  `_get_project_provider` raises it at the lookup that supplies the project data,
  with the same message. Its other callers catch `ValueError` or `Exception` and
  see no difference. There is no second lookup, so a project removed between two
  reads cannot slip through as an ordinary error.
- `intake/poller.py` gets `ProjectMissingError`, because the backend package does
  not import the server. `_provider_for` translates the server error into it.
- `poll_once` gets an optional `project_found` dict, filled during the pass:
  `False` for a missing project, `True` after a successful fetch, no entry after
  any other fetch error. A missing project is counted in `fetch-errors` and not
  logged there; every other error keeps its traceback.
- `poller_loop` gives each pass its own dict and reads it only when that pass
  completed in time. Only the loop changes the remembered state and logs the
  change. An abandoned pass writes to a dict nobody reads, so it can neither
  repeat a warning nor bring back an old result. No entry leaves the state as it was.
- The key is the provider-qualified reference (`_declared_ref`) plus the project
  id, so a GitHub and a GitLab repository with the same path count separately.
- `intake_health()` returns `{"enabled": bool, "watched": int, "missing_projects": int}`.
  `missing_projects` is 0 until the first pass has run. `/api/health` is public,
  so it never contains a repository name or project id.
- `status` stays `healthy`: the liveness probe uses this endpoint, and a restart
  cannot fix a wrong setting.
- `remove_project` logs a warning after the archive succeeded, when the poller is
  enabled and the id is in `load_repo_configs()`.
- The state is kept in memory. A restart logs the warning once more, which is wanted.

Rejected:

- Finding the project by repository: a repository is unique only per
  organisation, so an issue could run in another tenant's project with that
  tenant's credentials.
- Creating the project automatically: the poller knows no organisation or tenant,
  and it would bring back projects that were removed on purpose.
- Refusing to remove a watched project: an outdated setting would block a removal.
- Looking the project up in the poller before asking for the provider: the
  project could still be removed between the two reads.
- A page in the settings UI: #2174 plans to retire this setting.

Risks: the health response gains a field; existing fields do not change.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A missing project is logged once as a warning without a traceback, and once more when the project is back. Other fetch errors are logged as today. | new tests in tests/test_intake_poller.py and tests/test_intake_poller_service.py | pre-merge |
| O2 `/api/health` shows how many repositories are watched and how many have no project, as counts only. `status` stays `healthy`. | new test in tests/test_intake_poller_service.py | pre-merge |
| O3 Removing a watched project logs a warning. It is not refused. | new test in tests/test_intake_poller_service.py | pre-merge |

## Steps

1. `apps/web-server/server/project_registry.py`,
   `apps/web-server/server/routes/github.py:1244`,
   `apps/backend/intake/poller.py:51,257` and
   `apps/web-server/server/services/intake_poller.py:120,448`: add the two error
   types, the `project_found` dict and the loop's state with its two log lines →
   verify by tests: two passes with a missing project give one warning and no
   traceback; the healthy repository in the same pass is still routed; recovery
   logs once; missing again logs again; an unrelated `ValueError` and a registry
   read error keep their traceback and change nothing; an abandoned pass that
   finishes after a newer one changes neither the count nor the log; two watches
   with the same path on two providers count as two
   Deps: none
   Traps: keep the message `Project <id> not found`; reset the module state between tests
   Skills: none
2. `apps/web-server/server/services/intake_poller.py` and
   `apps/web-server/server/main.py:765`: add `intake_health()` and the `intake`
   field; describe it in the configuration reference → verify by a test on the
   real unauthenticated endpoint with one missing project: HTTP 200, `status`
   `healthy`, `version` and `provider_auth` still there, and exactly the three intake values
   Deps: 1
   Traps: the endpoint is public; `status` must not change; run the OpenAPI drift check
   Skills: none
3. `apps/web-server/server/routes/projects.py:1040`: warn after the archive →
   verify by a test for a watched and an unwatched project
   Deps: none
   Traps: a malformed `AIFACTORY_INTAKE_REPOS` must not make a finished removal fail
   Skills: none

## Post-merge

1. After the next AIFactory release, check that `/api/health` has the `intake`
   field with `missing_projects` 0.

## Tests

- `pytest tests/test_intake_poller.py tests/test_intake_poller_service.py`
- The full backend and web suites, with a temporary HOME.
- ruff and mypy through the ratchet.

## Rollback

Revert the commit. There is no stored data and no migration.

## Deviations

- Watched entries are identified by their position in the configured list, not by
  provider-qualified reference plus project id. The list is fixed while the loop
  runs, so this is simpler, and two providers with the same path still count twice.
- The setting is described in `docs/docs/environment-reference.md`, not in the
  configuration reference, so the health field is documented there. That page
  called the setting comma-separated; it is a JSON list, which is corrected.
- The removal warning uses the list the running poller loaded, not
  `load_repo_configs()`: reading the setting again after the archive could fail a
  removal that had already happened.

## Evidence

- 1 red: `pytest tests/test_intake_poller.py` before the code → ImportError: ProjectMissingError
- 1: `pytest tests/test_intake_poller.py tests/test_intake_poller_service.py` → 46 passed
- 1: `pytest tests/test_intake_poller_service.py` with one dict shared by all passes → test_an_abandoned_pass_cannot_overwrite_a_newer_one fails, as it should
- 2: `pytest tests/test_intake_poller_service.py -k public_health` → passed
- 3: `pytest tests/test_intake_poller_service.py -k removing` → 2 passed
- 3: full local suites → backend 8931 passed, 3 failed; web 2102 passed, 127 failed, 74 errors
- 3: the failing web files on 3.25.0 and on this branch → the same 127 failures and 74 errors on both, so they come from the local setup; 1 of the 3 backend failures is also on 3.25.0, the other 2 pass when run again
- 3: `scripts/cq_ratchet.py` for ruff and mypy → 0 regressed
- O1: `pytest tests/test_intake_poller.py tests/test_intake_poller_service.py` → 46 passed
- O2: `pytest tests/test_intake_poller_service.py -k public_health` → passed
- O3: `pytest tests/test_intake_poller_service.py -k removing` → 2 passed

## Review triage

- codex r1: 3 findings
- codex r1 F1 [blocker] An abandoned pass can overwrite a newer observation => fixed (plan/2026-12-23-2390-intake-missing-project.md)
- codex r1 F2 [blocker] A project removed between two lookups still raises an unclassified error => fixed (plan/2026-12-23-2390-intake-missing-project.md)
- codex r1 F3 Two watches that differ only in provider collapse into one count => fixed (plan/2026-12-23-2390-intake-missing-project.md)
- codex-diff r1: 2 findings
- codex-diff r1 F1 Reading the setting after the archive can fail a finished removal => fixed (apps/web-server/server/services/intake_poller.py)
- codex-diff r1 F2 Configured names are logged without cleaning => fixed (apps/web-server/server/services/intake_poller.py)
- codex-diff r2: 0 findings
