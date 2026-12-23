---
status: draft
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

- `intake/poller.py` gets `ProjectMissingError(ValueError)`. `poll_once` catches
  it before the general `except`, counts it in `fetch-errors`, and does not log.
- `services/intake_poller.py`, `_provider_for`: look the id up with
  `load_projects()` before building the provider. If it is missing, remember
  `(repo, project_id)` in a module-level set, log one warning if it is new, and
  raise `ProjectMissingError`. If it is there and was remembered, forget it and
  log one info line.
- An error while reading the registry (for example, the database is down) is not
  a missing project: it goes through the general `except`, with its traceback,
  and leaves the set unchanged.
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
- A new error type in `routes/github.py`: it has 18 other call sites that do not
  need it.
- A page in the settings UI: #2174 plans to retire this setting.

Risks: one more registry read per watched repository and pass, which is small
next to the GitHub request that follows it. The health response gains a field;
existing fields do not change.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A missing project is logged once as a warning without a traceback, and once more when the project is back. Other fetch errors are logged as today. | new tests in tests/test_intake_poller.py and tests/test_intake_poller_service.py | pre-merge |
| O2 `/api/health` shows how many repositories are watched and how many have no project, as counts only. `status` stays `healthy`. | new test in tests/test_intake_poller_service.py | pre-merge |
| O3 Removing a watched project logs a warning. It is not refused. | new test in tests/test_intake_poller_service.py | pre-merge |

## Steps

1. `apps/backend/intake/poller.py:51,257` and
   `apps/web-server/server/services/intake_poller.py:120`: add
   `ProjectMissingError`, the lookup, the remembered set and the two log lines →
   verify by tests: two passes with a missing project give one warning and no
   traceback; the healthy repository in the same pass is still routed; recovery
   logs once; missing again logs again; a registry read error keeps its traceback
   and does not count as missing
   Deps: none
   Traps: `_provider_for` runs in a worker thread and an abandoned pass can overlap the next one, so use only single set operations; reset the module-level set between tests
   Skills: none
2. `apps/web-server/server/services/intake_poller.py` and
   `apps/web-server/server/main.py:765`: add `intake_health()` and the `intake`
   field; describe it in the configuration reference → verify by a test that the
   counts are right and that neither the repository nor the id is in the response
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

None yet.

## Evidence

## Review triage
