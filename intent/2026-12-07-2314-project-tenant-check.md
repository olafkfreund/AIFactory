---
status: approved
issue: 2314
author: olafkfreund
---

# Intent: every project route checks the caller's tenant

## Problem

With `AIFACTORY_MULTI_TENANT` on, only the project list
(`_visible_projects`, `routes/projects.py:509-523`) and the repository routes
#2194 added (`tenant_scoped=True`, `routes/projects.py:1093-1094`) compare a
project's `tenant_id` with the request's tenant (`resolve_tenant`). Every
other route that authorizes with `require_project_access(...)` checks org and
team only. A caller in tenant B with a role in the same org or team can read,
change or delete a tenant-A project by id.

The issue names `GET/PATCH/DELETE /api/projects/{id}`, but the same checker
guards about 68 other project routes (changelog, context, files, git, github,
execution, auto-fix, settings, task logs), `require_task_access` guards task
routes, and about 50 call sites call `require_project_role` directly (tasks,
execution, worktree merge, inbox, plan approval, PR, terminal, the MCP
router). None of them pass a tenant. Fixing three routes would leave the
rest open.

## Proposed outcome

With multi-tenant mode on, every project authorization in the web server
(the `require_project_access` and `require_task_access` dependencies and
direct `require_project_role` calls) answers `404 Project not found` for a
project stamped with another tenant,
exactly as the list hides it. With multi-tenant mode off nothing changes.

## Affected users and systems

AIFactory web server (`apps/web-server/server/routes/project_authz.py` and
the routes using it); multi-tenant deployments; CFactory and other service
callers, which already send `X-Tenant-Id`.

## Constraints

- Same response as a missing project (`404`), so ids do not leak across
  tenants.
- No change when `AIFACTORY_MULTI_TENANT` is off.
- No route may lose its existing org/team/role check.

## Open questions

- Should any route stay cross-tenant on purpose? Proposed default: none;
  the tenant check moves into the shared role check, and an opt-out
  would need its own reason.
