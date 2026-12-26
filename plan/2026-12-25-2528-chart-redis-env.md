---
status: approved
issue: 2528
spec: spec/2026-12-25-2528-chart-redis-env.md
tiers:
  1: "heavy - deployment: existing installs start using Redis"
  2: "heavy - secrets: which environment names reach child processes"
  3: "standard - two small guards for a bad URL, with regression tests"
reviewers:
  - agy (plan)  # heavy steps, before approval
  - agy (diff)  # second provider on the change
files:
  - charts/aifactory/templates/deployment.yaml
  - charts/aifactory/values.yaml
  - tests/helm/test_redis_toggle.py
  - apps/backend/core/auth.py
  - tests/test_agent_env_scrub.py
  - apps/web-server/server/websockets/event_bus.py
  - tests/test_event_bus.py
  - apps/web-server/server/rmux/redis_transport.py
  - tests/rmux/test_redis_transport.py
  - apps/web-server/server/main.py
  - docs/docs/concepts/multi-replica.md
  - CHANGELOG.md
  - intent/2026-12-25-2528-chart-redis-env.md
  - spec/2026-12-25-2528-chart-redis-env.md
  - plan/2026-12-25-2528-chart-redis-env.md
dependencies: []
---

# Plan: the chart's Redis settings reach the app

The chart sets `REDIS_URL` and `REDIS_CHANNEL`; the app reads `APP_REDIS_URL`
and `APP_REDIS_CHANNEL`. So `redis.enabled=true` does nothing today.

Decided by the manager on the owner's pre-approval of 2026-12-23:

- Rename in the chart. The Secret key stays `REDIS_URL`. No name is read twice.
- Deny `APP_REDIS_URL` to agent and build processes. Plain `REDIS_URL` stays allowed,
  because projects under build use it for their own Redis.
- Event publishing and the terminal mirror must not raise on a URL redis-py
  cannot parse.
- No automatic NetworkPolicy rule; document `networkPolicy.egress.extraRules`.

On upgrade, an install with `redis.enabled=true` starts using Redis: UI events,
live terminal output and the pane index go there. If Redis is unreachable
(the default NetworkPolicy blocks 6379), each published event waits about 5 s,
and streamed text and build progress crawl. So the egress rule goes in before
the upgrade, with an image that has this fix.

No handed-off steps. A tried patch for all steps applies with `git apply`; it was
saved outside the repo by the planner.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 the pod gets names the app reads | `tests/helm/test_redis_toggle.py::test_app_reads_every_name_redis_adds` | pre-merge |
| O2 default render unchanged | SHA-256 of `helm template` before and after | pre-merge |
| O3 URL not passed to agent or build processes | `tests/test_agent_env_scrub.py::test_app_redis_url_never_reaches_a_child` | pre-merge |
| O4 bad URL does not raise | `tests/test_event_bus.py::test_publish_event_survives_a_url_without_a_scheme`, `tests/rmux/test_redis_transport.py::test_url_without_a_scheme_does_not_raise` | pre-merge |
| O5 operator is told | `CHANGELOG.md` entry and the guide section | pre-merge |

## Steps

1. Chart and documentation.
   - `charts/aifactory/templates/deployment.yaml` (about lines 240-259): the env
     names become `APP_REDIS_URL` (both branches) and `APP_REDIS_CHANNEL`.
     `secretKeyRef.key` stays `REDIS_URL`.
   - `charts/aifactory/values.yaml`, `redis:` comment: say which names the pod
     gets and that egress needs `extraRules`.
   - `tests/helm/test_redis_toggle.py`: assert the new env names (not the Secret
     key), and with Redis off neither the old nor the new names; add `test_app_reads_every_name_redis_adds`, which parses `config.py`
     with `ast` because the CI helm job has no web-server dependencies.
   - `docs/docs/concepts/multi-replica.md`: correct the injected names and add
     "Before you upgrade or enable" (URL scheme, image version, egress rule for
     an in-cluster or external Redis, smoke check, what goes to Redis, shared
     Redis keys). Correct the "disabled" line and the startup ERROR/DEBUG
     sentence. Say the password must be percent-encoded, add the 5 s wait under
     "Redis becomes unreachable", and remove the Sentinel/Cluster claim here and
     in `values.yaml` (there also: WARNING, not ERROR, on reconnect).
   - `CHANGELOG.md`, `[Unreleased]` / Fixed: the fix and the upgrade note.
   Check: the helm tests pass; the default render hash is unchanged.
   Deps: none
   Traps: rendering needs the sub-chart in `charts/aifactory/charts`; never
   touch a cluster.
   Skills: none
2. `apps/backend/core/auth.py`, `_AGENT_ENV_DENY_EXACT` (after
   `APP_DATABASE_URL`, about line 127): add `APP_REDIS_URL` with a short reason.
   Do not add plain `REDIS_URL`. Test in `tests/test_agent_env_scrub.py`:
   it asks `is_denied_env_key`, because the blanking of unknown names would hide a
   missing entry. The
   web terminal shell is not covered: it keeps the server's environment.
   Check: `pytest tests/test_agent_env_scrub.py` passes.
   Deps: none
   Traps: none
   Skills: none
3. `apps/web-server/server/websockets/event_bus.py`, `publish_event` (about lines
   385-393): start the `try` before `_get_redis_publisher()`. Test in
   `tests/test_event_bus.py` with URL `redis:6379`.
   In `rmux/redis_transport.py` `_get_client`, return None on `ValueError` from
   `from_url`, without logging the URL; test `get_pane` and
   `publish_pane_bytes` in `tests/rmux/test_redis_transport.py`.
   In `main.py` the "disabled" log line names `APP_REDIS_URL`.
   Check: `pytest tests/test_event_bus.py tests/rmux/test_redis_transport.py`
   passes.
   Deps: none
   Traps: none
   Skills: none

## Tests

- `pytest tests/helm/test_redis_toggle.py tests/test_agent_env_scrub.py
  tests/test_event_bus.py tests/test_env_passthrough_credentials.py
  tests/rmux/test_redis_transport.py tests/test_redis_ws_fanout_integration.py`
  with a temporary HOME: all pass (trial: 64 passed, 2 skipped; old code: 10 of
  the new and updated tests fail).
- `helm template r charts/aifactory --set postgres.externalSecretName=p | sha256sum`:
  `90e7a17afcc13d92418b4d65c7be584f1c248743ef98c42715bff829a92e7111` before and
  after (at the planning base).

## Rollback

Revert the commit. Installs go back to running without Redis. For one install,
set `redis.enabled=false`.

## Deviations

- Three more chart tests expected the old names and now expect the `APP_REDIS_*` ones:
  `tests/helm/test_otel_toggle.py`, `tests/helm/test_saml_scim_toggle.py`,
  `tests/helm/test_workspace_storage_toggle.py`. CI found them; the plan's search had
  covered `test_redis_toggle.py` only.

## Evidence

- 1 red: `pytest tests/helm/test_redis_toggle.py tests/test_agent_env_scrub.py tests/test_event_bus.py tests/test_env_passthrough_credentials.py tests/rmux/test_redis_transport.py tests/test_redis_ws_fanout_integration.py` with the dev source → 10 failed, 54 passed, 2 skipped
- 1: `pytest` with the same files and the fix → 64 passed, 2 skipped
- 1: `helm template r charts/aifactory --set postgres.externalSecretName=p | sha256sum` → 90e7a17afcc13d92 before and after
- 2 red: `pytest tests/test_agent_env_scrub.py::test_app_redis_url_never_reaches_a_child` with the dev source → failed
- 2: `pytest tests/test_agent_env_scrub.py` → passed within the 64
- 3 red: `pytest tests/test_event_bus.py tests/rmux/test_redis_transport.py` with the dev source → 2 failed
- 3: `pytest tests/test_event_bus.py tests/rmux/test_redis_transport.py` → passed within the 64
- 3: `pytest` over the test files that name the event bus, the transport or the deny list → 1429 passed, 2 skipped; web-server 40 passed
- O1: `pytest tests/helm/test_redis_toggle.py` → passed within the 64
- O2: `helm template r charts/aifactory --set postgres.externalSecretName=p | sha256sum` → the same before and after
- O3: `pytest tests/test_agent_env_scrub.py` → passed within the 64
- O4: `pytest tests/test_event_bus.py tests/rmux/test_redis_transport.py` → passed within the 64
- O5: docs/docs/concepts/multi-replica.md

## Review triage

- agy-plan r1: 2 findings
- agy-plan r1 F1 the child process test could pass without the change => fixed (plan/2026-12-25-2528-chart-redis-env.md, step 2)
- agy-plan r1 F2 with Redis off the test should refuse both the old and the new names => fixed (plan/2026-12-25-2528-chart-redis-env.md, step 1)
- agy-diff r1: 0 findings
