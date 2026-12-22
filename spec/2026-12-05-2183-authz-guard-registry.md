---
status: approved
issue: 2183
intent: intent/2026-12-05-2183-authz-guard-registry.md
---

# Spec: Route-table authz test uses a guard registry

## Design

### Registry (`apps/web-server/server/routes/project_authz.py`)

Three small module-level functions and two containers. None of them runs on a request.

- `project_guard(obj)` adds `obj` to a `weakref.WeakSet` and returns it unchanged. It is used as a decorator on a guard function or class, or called on a closure before it is returned. A weak set, because `require_acw_access` builds a closure per call and nothing should pin those.
- `is_project_guard(obj)` is true when `obj` is a registered object, or an instance of a registered class. Registering `ProjectAccessChecker` therefore covers `TaskAccessChecker`, `QuestionAccessChecker` and every instance, including the per-request instances `project_github_token` creates. Instances are never added to the set.
- `guarded_by(*guards)` is a decorator for a route handler whose guard runs in the body. It raises `ValueError` at import when a named guard is not registered or when no guard is named, records `handler -> guards` in a dict, and returns the handler unchanged.

### What is registered

| Guard | File | Kind |
| ----- | ---- | ---- |
| `require_project_role`, `authorize_project_for_user`, `authorize_host_path`, `accessible_project_ids`, `accessible_org_ids` | `routes/project_authz.py` | function |
| `ProjectAccessChecker` (covers Task/Question subclasses) | `routes/project_authz.py` | class |
| `project_github_token` | `routes/project_github.py` | dependency |
| the `_check` closure of `require_acw_access` (replaces the ad hoc `_check.project_guard = True`) | `mcp_stdio/auth.py` | dependency |
| `_worktree_path_member` | `routes/worktree_tools.py` | dependency |
| `_git_query_path_viewer`, `_git_body_path_member` | `routes/git.py` | dependency |
| `_github_auto_detect_admin`, `_github_persist_token_admin`, `_github_detect_repo_viewer`, `_github_remote_admin`, `_github_fork_info_viewer` | `routes/github.py` | dependency |
| `_pod_auth` (run-token guard; the run row binds the project) | `routes/investigations.py` | dependency |
| `_service_only`, `_authorize_path`, `_owned` | `routes/terminal.py` | in-body function |
| `may_use` | `pty/access.py` | in-body function |
| `_org_lookup_ok` | `websockets/events.py` | in-body function |
| `TaskSocketAccess`, `AllTaskSocketAccess` | `websockets/task_access.py` | in-body class |

Not registered, on purpose: `resolve_owner_org_id` (a resolver; it authorizes nothing), `require_acw_scope` and `require_acw_principal` (authentication and key scope, not project access).

### Dependency or declaration, per route

Measured on `dev` (34e19b4b): 76 route/method pairs pass today by source inspection only.

- **Dependency registration, no handler edit (17):** the guard already runs as a `Depends`; registering the dependency function is enough. Worktree tools (2), `/api/git/*` (5), `/api/github/{auto-detect,persist-token,detect-repo,remote,fork-info}` (5), investigation pod callbacks (5).
- **Declaration with `@guarded_by` (58):** the guard runs in the handler body after the handler has resolved the project from the body, a query value, a task id, a terminal session or a run row. This includes all 7 WebSocket endpoints.
- **Allowlist (1):** `GET /api/github/cli/check` reports whether the `gh` binary is installed and reads no project data. It passed only because its router dependency mentions a guard name.

No handler is converted from an in-body guard to a new `Depends`. A conversion would run authorization before body validation and change which error a bad request gets, which the intent forbids. So "prefer Depends where it is a one-line change" resolves to: wherever the guard is already a dependency, register it; nowhere else.

### Test (`apps/web-server/tests/test_project_authz_route_table.py`)

- `_dependency_guard(route)`: walks `route.dependant` and returns true when any `dep.call` satisfies `is_project_guard`. `project_github_token` counts only when the path contains `{projectId}`, as today: on other paths it authorizes a project only if the request happens to name one.
- `_route_is_guarded(route)`: `_dependency_guard(route)` or `route.endpoint` has a `guarded_by` entry.
- `test_every_project_route_ws_and_mcp_tool_is_guarded` walks every `APIRoute` and `APIWebSocketRoute`. A route with a `{project_id}`, `{projectId}` or `{task_id}` path parameter must have a dependency guard (a declaration is not enough; unchanged rule). Every other route must be guarded or allowlisted.
- `NON_PROJECT_ROUTES` becomes `dict[tuple[str, str], str]`: route to reason. The test asserts every reason is non-empty and keeps the stale-entry and no-project-parameter asserts. The MCP tool scope assertions stay as they are.
- `_extract_ast_symbols`, `_walk_dependant_guards`, `_route_authz_guards`, `_actual_project_checker`, `_is_server_callable`, `PROJECT_AUTHZ_PRIMITIVES` and the `ast`, `inspect`, `textwrap` imports are deleted.
- Negative tests on a throwaway `FastAPI()` app: a handler that names a guard only in a comment; a handler that only calls `resolve_owner_org_id`; an undeclared WebSocket route; `guarded_by` given an unregistered function raises `ValueError`.

## Alternatives rejected

- **Keep source inspection, tighten the name list.** Still passes on a name in a comment. This is the defect.
- **A table in the test mapping handler to guard.** No production edit, but the declaration then lives away from the handler and a new route's author never sees it. The issue asks for registration at the guard.
- **Convert in-body guards to `Depends`.** Stronger, but each conversion changes error ordering and needs its own behaviour tests. Too wide for a test-gate follow-up; file per-route issues if wanted.
- **Prove the guard runs** (context variable set by guards, checked by calling every route). Needs valid inputs and fixtures for about 220 routes. Out of proportion.
- **Register every checker instance in `__init__`.** `project_github_token` builds a checker per request; an identity set would grow without bound. Class registration plus `isinstance` avoids it.

## Risks

- A `guarded_by` declaration is a promise, not proof: a handler can declare a guard and never call it. The reviewer of step 4 of the plan reads each of the 58 bodies once; after that the risk is a later edit removing the call. Dependency-registered routes do not have this weakness.
- Registering something that is not a guard would silently pass routes. The registered set is fixed in this spec; adding to it is a deviation that must be recorded.
- `@guarded_by` placed below a wrapping decorator (`@honest_status`, `@audit_task_route`) would record the inner function, not the one the router mounts, and the test would fail for that route. Fails closed.
- Reasons for the about 160 existing allowlist entries are written from the route's code, not assumed. An entry with no honest reason is reported in the pull request, not given a comforting one.
- Other teams edit route modules in the same wave. Merge conflicts on decorator lines are likely and mechanical.

## Verification

- `apps/backend/.venv/bin/pytest apps/web-server/tests/test_project_authz_route_table.py -q -o asyncio_mode=auto` passes (72 tests today, plus the new negatives).
- Red first: with the test rewritten and nothing registered outside `project_authz.py`, the walker fails and lists the 76 pairs above.
- `apps/web-server/tests/test_projects_registry_api.py` and `tests/test_project_registry_containment.py` still pass.
- `grep -n "import ast\|import inspect\|import textwrap\|project_guard = True" apps/web-server/tests/test_project_authz_route_table.py apps/web-server/server/mcp_stdio/auth.py` prints nothing.
- `ruff check` and `ruff format --check` on the touched files pass.
