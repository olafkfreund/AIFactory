---
status: approved
issue: 2183
author: olafkfreund
---

# Intent: Route-table authz test uses a guard registry

## Problem

`apps/web-server/tests/test_project_authz_route_table.py` is the gate that says every mounted route is project-authorized or explicitly public. For routes with a project path parameter it checks real FastAPI dependency objects. For the other two kinds it reads source text:

- REST routes that take the project from the body, the query or a task id (69 routes on `dev` today);
- WebSocket routes (7).

The source check passes when a guard's name appears as an identifier anywhere in the handler or in up to three levels of helpers. A bare reference to a guard that is never called, or a call to a resolver such as `resolve_owner_org_id` that authorizes nothing, passes the gate. (Corrected after the plan review: a name in a comment does not pass today, because the check reads the syntax tree; the new test still proves a comment-only handler fails.) The public allowlist (`NON_PROJECT_ROUTES`, about 160 entries) carries no reason per entry, so nobody can tell why a route is exempt.

## Proposed outcome

- Guards register themselves in one explicit registry in `server/routes/project_authz.py`.
- The test walks every mounted REST and WebSocket route and passes a route only when a registered guard object is in its dependency tree, or the handler carries a registered declaration naming its guard, or the route is in the allowlist with a non-empty reason.
- No source inspection is left in the test.
- A handler that names a guard only in a comment, a handler that only calls a resolver, and an undeclared WebSocket route each fail the test.
- No change to what the server does at run time.

## Affected users and systems

- AIFactory `apps/web-server` only: authz modules, route modules with in-body guards, and one test file.
- Developers adding a route: an unguarded route fails CI until it is registered, declared or allowlisted with a reason.
- PFactory and TFactory have the same test shape (PFactory#1103, TFactory#1651). They are not changed here; the pull request names the follow-up issues to file.

## Constraints

- Must not change run-time behaviour: no new dependency execution, no change in the order of validation and authorization errors.
- Must not fix other issues. A route found to be unguarded is reported in the pull request and fixed here only if the fix is a one-line guard.
- Must not allowlist a route that has a project or task path parameter (existing hygiene rule stays).
- No deploy, no cluster change, no secrets.

## Open questions

None. Known limit, accepted: a declaration on a handler proves the handler was declared guarded, not that its body calls the guard. Dependency registration is the stronger form and is used wherever the guard already runs as a dependency.
