---
status: draft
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
   → verify by step 2.
   Traps: `resolve_tenant` returns `DEFAULT_TENANT` for a missing header, so
   an unstamped project and a header-less request still match (as the list
   does); do not change `tenant_matches`.

2. Tests, `apps/web-server/tests/test_project_tenant_check.py`, multi-tenant
   on, one org with a tenant-A project and a caller whose team role covers it
   but who sends `X-Tenant-Id: B`:
   - `GET`, `PATCH`, `DELETE /api/projects/{id}` → 404; with header A → as
     before (200/expected status).
   - one `require_project_access` route outside `projects.py` (changelog or
     files), one `require_task_access` task route, one direct
     `require_project_role` route (inbox, worktree merge or PR) → 404 for B.
   - remote MCP: a project-scoped tool over the HTTP transport with header B
     → not found; if the tool path does not see the variable, stop and report
     (do not widen scope).
   - multi-tenant off: the same calls behave as before.
   - unit: `require_project_role` uses the context tenant only when `tenant`
     is not passed; outside a request (variable unset) no tenant check.
   → verify by `pytest apps/web-server/tests/test_project_tenant_check.py`,
   the full web-server suite, and `scripts/cq_ratchet.py` (as CI runs it).

3. Docs (manager): if a multi-tenant doc exists, one paragraph that every
   project route is tenant-checked and answers 404 across tenants.
   → verify by reading.

## Tests

Step 2 tests; full web-server suite; `scripts/cq_ratchet.py`; CodeQL-style
rule: no side effects inside `assert`.

## Rollback

Revert the commit. No data or schema change.

## Plan review

Pending.

## Deviations

None yet.
