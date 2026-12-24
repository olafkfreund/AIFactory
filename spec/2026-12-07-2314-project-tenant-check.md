---
status: approved
issue: 2314
intent: intent/2026-12-07-2314-project-tenant-check.md
---

# Spec: every project route checks the caller's tenant

## Design

The tenant check moves into the one function every project authorization
already reaches, `require_project_role` (`routes/project_authz.py:153`). It
already takes `tenant=` and returns `404 Project not found` on a mismatch
(lines 176-179); today only callers that pass it get the check.

1. **Request tenant in a context variable.** `server/tenancy.py` gains
   `_request_tenant: ContextVar[str | None]` (default `None`) with
   `current_request_tenant()`, following the `CorrelationIdMiddleware` pattern
   (`observability/correlation_id.py`). A small middleware registered next to
   `CorrelationIdMiddleware` (`main.py:552`) sets it to `resolve_tenant(request)`
   for every HTTP request when `multi_tenant_enabled()`, and resets it after.
2. **Default tenant in the role check.** In `require_project_role`, when
   `tenant is None` and multi-tenant mode is on, use `current_request_tenant()`.
   An explicit `tenant=` still wins. Outside a request (background jobs,
   the stdio MCP process, tests calling it directly) the variable is `None`
   and behaviour is unchanged.
3. **`tenant_scoped`.** `ProjectAccessChecker` keeps passing an explicit
   tenant when `tenant_scoped=True`; with the new default the flag becomes
   redundant but is left in place (removing it is churn, not a fix).

Result: the ~68 `require_project_access` routes, `require_task_access` task
routes and the ~50 direct `require_project_role` calls all check the tenant
in a request, with no call-site edits.

### Amendments after the plan review (2026-12-07)

- **T1. Remote MCP loopback carries the tenant.** `mcp_remote/tools.py:167-173`
  calls the REST API again over a loopback request; it forwards
  `X-Tenant-Id` set to `current_request_tenant()` (when set), so the inner
  request is checked against the same tenant as the outer one.
- **T2. Bulk visibility is tenant-filtered.** `accessible_project_ids`
  (`routes/project_authz.py:245-275`) drops projects whose tenant does not
  match the request tenant before every grant path, including the
  full-access shortcuts; the MCP running-task filter
  (`mcp_stdio/router.py:402-414`) uses those project ids instead of the org.
- **T3. WebSocket shortcuts check the tenant.** The legacy full-access and
  service-principal shortcuts in `pty/access.py:33-43` and
  `websockets/task_access.py:22-29,137-144` keep their role bypass but
  first require the project's tenant to match the handshake tenant (the
  middleware sets the variable for `websocket` scopes too).
- **T4. Tests use the real update method** (`PUT /api/projects/{id}`,
  `routes/projects.py:976`) and check list contents, not just by-id denials.

### Amendments after review round 2 (2026-12-07, manager decisions; cap reached)

- **T5. Remote MCP sessions are bound to key and tenant.**
  `mcp_remote/server.py` records `(key_id, tenant)` per SSE session
  (`_session_keys`, lines 138-185); a message POST whose key or tenant differs
  is rejected before dispatch.
- **T6. The local stdio MCP client can name its tenant.**
  `apps/backend/agents/tools_pkg/http_client.py` sends `X-Tenant-Id` from the
  optional `AIFACTORY_TENANT` environment variable (set in the user's MCP
  config, beside `AIFACTORY_MCP_KEY`); unset keeps today's default tenant.
  Documented.
- **T7. Single-tenant behaviour is unchanged.** The running-task filter in
  `mcp_stdio/router.py:402-414` uses the tenant-filtered project ids only when
  multi-tenant mode is on; otherwise the org filter stays.
- **T8. Project-less terminal sessions carry a tenant.** A terminal created
  without a project (`routes/terminal.py` `create_terminal`, legacy
  full-access or auth-disabled callers) stores the creator's request tenant
  on the session; attach requires the same tenant, so its creator can attach
  and another tenant cannot.

## Alternatives rejected

- **Flip `tenant_scoped` to default True.** Covers the dependencies only; the
  ~50 direct `require_project_role` calls stay open.
- **Pass `request` (or the tenant) to every direct call.** About 50 edits
  across 18 files, and the next new call site can forget it again.
- **Fix only `GET/PATCH/DELETE /api/projects/{id}`** (the issue's wording).
  Leaves the same hole on every other project route.

## Risks

- A service or person that relies today on reaching another tenant's project
  by id gets `404`. CFactory sends `X-Tenant-Id`; nothing legitimate should
  depend on crossing tenants (that is the bug).
- Remote MCP (`mcp_remote`, SSE): tool calls must run in a context that
  carries the request's variable. If they do not, the check is simply absent
  there, as today (no new failure); the plan verifies it with a test.
- Background tasks started from a request inherit the variable at creation.
  They only narrow what they can see, never widen it.
- Hosts: AIFactory web server in multi-tenant deployments only.

## Verification

- Tests with `AIFACTORY_MULTI_TENANT` on and two tenants in one org: a
  tenant-B caller with an org/team role gets `404` on `GET`, `PATCH` and
  `DELETE /api/projects/{id}` for a tenant-A project, on one route each of
  the `require_project_access`, `require_task_access` and direct
  `require_project_role` kinds (e.g. changelog, a task route, worktree merge
  or inbox), and on a remote MCP project tool; the tenant-A caller still
  succeeds.
- The same tests with multi-tenant off: unchanged results.
- A unit test that `require_project_role` uses the context tenant only when
  `tenant` is not passed, and nothing outside a request.
- Full web-server suite and the repo ratchets.
