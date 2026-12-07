---
status: approved
issue: 2314
spec: spec/2026-12-07-2314-project-tenant-check.md
coders:
  1: codex # owner: cheapest capable coder (gpt-6.2-sol) via handoff; steps 1-2 in one session
  2: codex # same session
tiers:
  1: "heavy — security boundary between tenants"
  2: "heavy — security tests are the only check of the invariant"
  3: "light — documentation (manager)"
reviewers:
  - codex (plan) # agent-team default plan reviewer
  - claude (diff) # steps 1-2 are implemented by Codex
files:
  - apps/web-server/server/tenancy.py
  - apps/web-server/server/main.py
  - apps/web-server/server/routes/project_authz.py
  - apps/web-server/server/mcp_remote/tools.py # T1 loopback header
  - apps/web-server/server/mcp_stdio/router.py # T2 running-task filter
  - apps/web-server/server/pty/access.py # T3, T8
  - apps/web-server/server/mcp_remote/server.py # T5
  - apps/backend/agents/tools_pkg/http_client.py # T6
  - apps/web-server/server/routes/terminal.py # T8
  - apps/web-server/server/pty/*.py # T8 session tenant field, if the session class lives there
  - apps/backend/tests/**/test_http_client*.py # T6
  - apps/web-server/server/websockets/task_access.py # T3
  - apps/web-server/tests/test_project_tenant_check.py # new
  - apps/web-server/tests/conftest.py # only if a two-tenant fixture is needed
  - docs/**/multi-tenant*.md # step 3, if a multi-tenant doc exists
  - plan/2026-12-07-2314-project-tenant-check.md
dependencies: []
---

# Plan: every project route checks the caller's tenant

Approved decisions (spec): the request's tenant goes into a context variable
set by a middleware for every HTTP request in multi-tenant mode;
`require_project_role` (`apps/web-server/server/routes/project_authz.py:153`)
uses it when no `tenant=` is passed, so every project authorization (the
`require_project_access` and `require_task_access` dependencies and ~50
direct calls) answers `404 Project not found` for another tenant's project.
Explicit `tenant=` wins; outside a request nothing changes; multi-tenant off
changes nothing; `tenant_scoped` stays. No call-site edits.

## Steps

1. Context tenant.
   - `server/tenancy.py`: `_request_tenant: ContextVar[str | None]` (default
     `None`), `current_request_tenant()`, and a pure ASGI middleware class
     `RequestTenantMiddleware` that, for `http` and `websocket` scopes when
     `multi_tenant_enabled()`, sets the variable from the `X-Tenant-Id` header
     (same rule as `resolve_tenant`, lines 46-58) and resets it in `finally`.
     Pure ASGI, not `BaseHTTPMiddleware`, so streaming and SSE (remote MCP)
     responses keep the value.
   - `server/main.py:552`: register it next to `CorrelationIdMiddleware`
     (outer, before `TokenAuthMiddleware` runs routes).
   - `routes/project_authz.py:153-179`: `if tenant is None and
     multi_tenant_enabled(): tenant = current_request_tenant()`.
   - T1: `mcp_remote/tools.py:167-173` loopback adds `X-Tenant-Id:
     current_request_tenant()` when it is set.
   - T2: `routes/project_authz.py:245-275` `accessible_project_ids` filters
     `projects` by `tenant_matches(project.get("tenant_id"),
     current_request_tenant())` (when multi-tenant and the variable is set)
     before the full-access return and the grant loop;
     `mcp_stdio/router.py:402-414` filters running tasks by those ids, not by
     org, only when multi-tenant mode is on (T7).
   - T5: `mcp_remote/server.py` binds each SSE session to `(key_id, tenant)`
     and rejects a message POST whose key or tenant differs, before dispatch.
   - T6: `apps/backend/agents/tools_pkg/http_client.py:158-180` adds
     `X-Tenant-Id` from `AIFACTORY_TENANT` when set.
   - T8: a project-less terminal session stores its creator's request tenant;
     `pty/access.py` attach requires a matching tenant.
   - T3: `pty/access.py:33-43` and `websockets/task_access.py:22-29,137-144`:
     before the legacy/service shortcuts return true or every id, require the
     project's tenant to match the handshake tenant (look the project up in
     `project_registry.aload_projects()`); denial fails closed as today.
   → verify by step 2.
   Traps: `resolve_tenant` returns `DEFAULT_TENANT` for a missing header, so
   an unstamped project and a header-less request still match (as the list
   does); do not change `tenant_matches`.

2. Tests, `apps/web-server/tests/test_project_tenant_check.py`, multi-tenant
   on, one org with a tenant-A project and a caller whose team role covers it
   but who sends `X-Tenant-Id: B`:
   - `GET`, `PUT` (valid body), `DELETE /api/projects/{id}` → 404 and the
     project unchanged; with header A → as before.
   - one `require_project_access` route outside `projects.py` (changelog or
     files), one `require_task_access` task route, one direct
     `require_project_role` route (inbox, worktree merge or PR) → 404 for B.
   - remote MCP through the real SSE message POST and REST loopback: a
     project tool (e.g. list_tasks) succeeds for A and is denied for B; MCP
     project, pending-question and running-task lists for B contain no A
     project.
   - `accessible_project_ids` with mixed tenants (also under the legacy
     full-access token) returns only the request tenant's projects.
   - WebSocket: terminal attach and task-stream visibility with A and B
     handshakes, including the legacy full-access and service shortcuts.
   - T5: SSE session opened with tenant A, message POST with tenant B (same
     key) → rejected, nothing dispatched.
   - T6: the stdio client sends `X-Tenant-Id` iff `AIFACTORY_TENANT` is set
     (`apps/backend` test).
   - T7: multi-tenant off, an org member without a team grant still sees the
     same running-task ids as before.
   - T8: project-less terminal: create then attach succeeds for the creator's
     tenant, fails for another.
   - multi-tenant off: the same calls behave as before.
   - unit: `require_project_role` uses the context tenant only when `tenant`
     is not passed; outside a request (variable unset) no tenant check.
   → verify by `pytest apps/web-server/tests/test_project_tenant_check.py`,
   the full web-server suite, and `scripts/cq_ratchet.py` (as CI runs it).

3. Docs (manager): if a multi-tenant doc exists, one paragraph that every
   project route is tenant-checked and answers 404 across tenants, and the
   optional `AIFACTORY_TENANT` for the stdio MCP client (T6).
   → verify by reading.

## Tests

Step 2 tests; full web-server suite; `scripts/cq_ratchet.py`; CodeQL-style
rule: no side effects inside `assert`.

## Rollback

Revert the commit. No data or schema change.

## Plan review

Codex `gpt-6-luna` round 1 (2026-12-07): NOT READY, three P1 and one P2, all
confirmed against the code; folded in as spec amendments T1-T4 and the
steps above. Round 2: NOT READY, one P1 and three P2, confirmed; folded in
as T5-T8 by the manager (review cap reached).

## Deviations

Existing tests updated for the new binding/tenant default: `apps/web-server/tests/test_mcp_remote_session_key.py`.

The full-app SSE check exposed a duplicate ASGI response from FastAPI after the
MCP transport had already responded. The SSE handlers now let the transport
send the response once, and the existing POST fixture sends the transport's
202 acknowledgement.

The PTY manager stamps project-less sessions at creation. Both terminal
creation and CLI login terminals use that manager.

Step 2 (T6): the stdio client test lives at `tests/test_mcp_http_client_tenant.py`, beside `tests/test_mcp_http_client.py`, because `apps/backend/tests/` is gitignored and never runs in CI (manager).

Diff review round 1: events WebSocket, rmux console sessions and the SSE mismatch message were also tenant-checked (outside T1-T8; manager decision, intent covers every project authorization).
This includes the tenant stamp in `apps/web-server/server/rmux/session.py` and the existing routing test updates in `tests/test_ws_org_routing.py`.

Diff review round 2 (P2): the events WebSocket caches a project's org and tenant together under the existing 30 s TTL instead of reading the registry for every event (manager); regression test in `tests/test_ws_org_routing.py`.
