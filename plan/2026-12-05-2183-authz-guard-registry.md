---
status: approved
issue: 2183
spec: spec/2026-12-05-2183-authz-guard-registry.md
coders:
  1: claude # Fable-only wave; small and self-checking
  2: claude # Fable-only wave; needs step 1 only
  3: claude # Fable-only wave; needs steps 1-2
  4: claude # Fable-only wave; needs steps 1-3
  5: claude # Fable-only wave; verification after step 4
  6: codex # owner (2026-12-12): Codex and agy as parallel teams; heavy and long
  7: codex # same session as step 6
  8: claude # manager-assigned implementer (owner decision 2026-12-22)
tiers:
  1: "standard — new local helper in the authz module, no run-time path, checked by step 2's tests"
  2: "heavy — rewrites the security gate for route authorization"
  3: "heavy — registering a non-guard would silently pass routes; the list is fixed here"
  4: "heavy — 58 declarations on security handlers; no mechanical proof the body calls the guard"
  5: "light — runs existing suites and linters, writes the PR notes"
  6: "heavy — merge of dev into five authz files (pty access, project_authz, websocket events and task access, the route-table test); a wrong resolution drops a guard"
  7: "heavy — the security gate must credit a dependency only for the resource it authorizes (diff review round 3)"
  8: "heavy - declarations and refusal tests on eight authorization routes"
reviewers:
  - codex (plan) # default plan reviewer; steps are heavy
  - codex (diff) # provider other than the implementer
  - agy (diff) # steps 6-7 are implemented by Codex, so agy reviews the final diff
files:
  - plan/2026-12-05-2183-authz-guard-registry.md
  - apps/web-server/server/routes/project_authz.py
  - apps/web-server/server/routes/project_github.py
  - apps/web-server/server/mcp_stdio/auth.py
  - apps/web-server/server/mcp_stdio/router.py
  - apps/web-server/server/pty/access.py
  - apps/web-server/server/rmux/bridge.py
  - apps/web-server/server/routes/copilot_mcp.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/routes/files.py
  - apps/web-server/server/routes/from_issue.py
  - apps/web-server/server/routes/git.py
  - apps/web-server/server/routes/github.py
  - apps/web-server/server/routes/investigations.py
  - apps/web-server/server/routes/merger.py
  - apps/web-server/server/routes/projects.py
  - apps/web-server/server/routes/stale.py
  - apps/web-server/server/routes/tasks.py
  - apps/web-server/server/routes/terminal.py
  - apps/web-server/server/routes/worktree_tools.py
  - apps/web-server/server/websockets/events.py # step 6 dev merge
  - apps/web-server/server/websockets/task_access.py # step 6 dev merge
  - apps/web-server/server/websockets/events.py
  - apps/web-server/server/websockets/logs.py
  - apps/web-server/server/websockets/progress.py
  - apps/web-server/server/websockets/task_access.py
  - apps/web-server/server/websockets/terminal.py
  - apps/web-server/tests/test_project_authz_route_table.py
dependencies: []
---

# Plan: Route-table authz test uses a guard registry

AIFactory only, base `dev` (line numbers are from 34e19b4b; re-locate by name if `dev` moved).

Approved decisions, complete:

- The route-table test stops reading source. A route passes only when (a) a registered guard object is in its FastAPI dependency tree, or (b) its handler carries a `guarded_by` declaration naming registered guards, or (c) it is in `NON_PROJECT_ROUTES` with a non-empty reason.
- REST routes (`APIRoute`) with a `{project_id}`, `{projectId}` or `{task_id}` path parameter still need (a); a declaration is not enough for them. This is today's rule and, as today, it does not apply to WebSocket routes: `/ws/tasks/{task_id}/logs` and `/ws/tasks/{task_id}/progress` authorize in the handler through `TaskSocketAccess` and pass by declaration.
- The gate covers the routes of `create_app()` plus the three routers the test already mounts, plus the opt-in remote MCP transport router (`server.mcp_remote.server.router`), which the test now mounts too.
- An unguarded route is never made to pass by allowlisting it. It is fixed with a one-line guard or the work stops with the test red.
- The registry lives in `apps/web-server/server/routes/project_authz.py`: `project_guard`, `is_project_guard`, `guarded_by`. Nothing in it runs on a request. No run-time behaviour changes anywhere in this plan.
- No handler is converted from an in-body guard to a new `Depends` (that would change which error a bad request gets). Where the guard already is a dependency, the dependency function is registered and the handler is not touched.
- `resolve_owner_org_id`, `require_acw_scope` and `require_acw_principal` are never registered: they do not check project access.
- The set of registered guards is exactly the list in step 3 plus the `project_authz.py` ones in step 1. Adding another is a deviation: record it under `## Deviations` with the reason.
- PFactory and TFactory are not changed. The pull request names the two follow-up issues to file.
- Known limit, accepted: a `guarded_by` declaration proves the handler was declared guarded, not that its body calls the guard.
- Owner decision 2026-12-22 (option (c), recorded on #2183): the eight routes whose guard is a dependency that reads the raw `Request`, so the walker cannot credit it, are declared with `@guarded_by`. `guarded_by` therefore also covers such a dependency, not only an in-body call. Each of the eight gets one refusal test. No run-time behaviour change. It may merge after a clean Codex diff review and green CI.

All commands run from the repo root of the worktree. Python is `apps/backend/.venv/bin/python` (symlink `apps/backend/.venv` from the main clone if missing). The test command everywhere below is:

    apps/backend/.venv/bin/pytest apps/web-server/tests/test_project_authz_route_table.py -q -o asyncio_mode=auto

Baseline on `dev` (34e19b4b), run by the designer on 2026-12-05 with the main clone's `apps/backend/.venv`: `72 passed, 9 warnings in 33.38s`. The route counts below (76 pairs passing by source inspection only, 17 covered by existing dependencies, 58 needing a declaration, 1 allowlisted) come from a probe that ran the current test helpers over the same app on that commit; step 3's check re-measures the 58.

## Steps

1. `apps/web-server/server/routes/project_authz.py`: add the registry and register this module's guards → verify by `apps/backend/.venv/bin/python -c "import sys; sys.path.insert(0,'apps/web-server'); from server.routes import project_authz as p; assert p.is_project_guard(p.require_project_access('viewer')) and p.is_project_guard(p.require_task_access()) and p.is_project_guard(p.require_project_role) and not p.is_project_guard(p.resolve_owner_org_id); print('ok')"` printing `ok`, and the test command still at `72 passed`.
   - Near the top of the module (after the imports, before `scope_ceiling`, about L38): `import weakref` with the other stdlib imports, then

         _PROJECT_GUARDS: weakref.WeakSet = weakref.WeakSet()
         ENDPOINT_GUARDS: dict[object, tuple[object, ...]] = {}

         def project_guard(obj):
             """Register a project-access guard (function, class or dependency closure)."""
             _PROJECT_GUARDS.add(obj)
             return obj

         def is_project_guard(obj: object) -> bool:
             return any(
                 obj is guard or (isinstance(guard, type) and isinstance(obj, guard))
                 for guard in _PROJECT_GUARDS
             )

         def guarded_by(*guards):
             """Declare the registered guard(s) a route handler calls in its body."""
             if not guards or not all(is_project_guard(g) for g in guards):
                 raise ValueError("guarded_by needs registered project guards")

             def mark(endpoint):
                 ENDPOINT_GUARDS[endpoint] = guards
                 return endpoint

             return mark

     Type the helpers the way the module's other helpers are typed (a `TypeVar` for the pass-through is enough); keep it this small.
   - Decorate with `@project_guard`: `require_project_role` (L147), `authorize_project_for_user` (L194), `authorize_host_path` (L204), `accessible_project_ids` (L226), `accessible_org_ids` (L364), `class ProjectAccessChecker` (L294). Do not decorate `TaskAccessChecker` (covered by `isinstance`), `resolve_owner_org_id` (L412), or the two factories at L339/L344 (they return instances of the registered class).
   Deps: none
   Traps: do not register instances in `ProjectAccessChecker.__init__` — `project_github_token` builds a checker per request and the set would grow without bound. `WeakSet` needs weak-referenceable members: functions and classes are; do not pass bound methods or `functools.partial` objects. AIFactory's ruff config and `standards/ruff.toml` disagree on sorting `as` aliases inside a parenthesised import: use plain names.

2. `apps/web-server/tests/test_project_authz_route_table.py` L5-9, L41-65, L229-321, L324-380: replace source inspection with the registry walker and add the negative tests → verify by the test command: the four new negative tests pass and `test_every_project_route_ws_and_mcp_tool_is_guarded` FAILS (expected red: nothing outside `project_authz.py` is registered yet, so the `require_acw_access` and `project_github_token` routes fail too; no exact count is promised here). Keep the output for `## Evidence` as the `2 red` line.
   - Delete `import ast`, `import inspect`, `import textwrap`, `PROJECT_AUTHZ_PRIMITIVES`, `_is_server_callable`, `_extract_ast_symbols`, `_walk_dependant_guards`, `_route_authz_guards`, `_actual_project_checker`.
   - Add:

         def _dependency_guard(route: APIRoute | APIWebSocketRoute) -> bool:
             def walk(dependant: object) -> bool:
                 return any(
                     (
                         project_authz.is_project_guard(dep.call)
                         # Checks a project only when the request names one; the
                         # path parameter is the only place that is guaranteed.
                         and (dep.call is not project_github_token or "{projectId}" in route.path)
                     )
                     or walk(dep)
                     for dep in getattr(dependant, "dependencies", ())
                 )

             return walk(route.dependant)

         def _route_is_guarded(route: APIRoute | APIWebSocketRoute) -> bool:
             return _dependency_guard(route) or route.endpoint in project_authz.ENDPOINT_GUARDS

   - In `test_every_project_route_ws_and_mcp_tool_is_guarded`: add `def _needs_dependency_guard(route) -> bool: return isinstance(route, APIRoute) and any(p in route.path for p in ("{project_id}", "{projectId}", "{task_id}"))`; replace the inline path-parameter `assert _actual_project_checker(route)` with collecting `(method, path)` into a `no_dependency_guard` list when `_needs_dependency_guard(route) and not _dependency_guard(route)`; after the loop use ONE assert over both lists, `assert not (no_dependency_guard or unguarded), f"no dependency guard: {no_dependency_guard}; unguarded: {unguarded}"`, so one run reports every failing route; replace `guards = _route_authz_guards(route)` / `if not guards` with `if not _route_is_guarded(route)`. Keep the three-question-routes assert, the no-project-parameter assert, the stale-entry assert (`set(NON_PROJECT_ROUTES) - seen_routes`) and the MCP tool scope loop exactly. Update the docstring: no source inspection.
   - After the three existing `app.include_router(...)` lines (L327-329) add `from server.mcp_remote.server import router as mcp_remote_router` (module import block) and `app.include_router(mcp_remote_router)`. `create_app()` mounts it only when `AIFACTORY_MCP_REMOTE_ENABLED` is set (`server/main.py` L684-693), so today the gate never sees `GET /api/mcp-remote/sse` and `POST /api/mcp-remote/messages/`. The import is mandatory (it works in the backend venv; checked by the designer): if it fails, the test fails. Add both pairs to the existing `<= seen_routes` assert next to the three question routes, so the walk must have seen them. Allowlist both with the reason "MCP transport: authenticates the acw key and carries no project; authorization is per tool call in mcp_remote.tools" after confirming it in `server/mcp_remote/server.py` L121-175. What that reason rests on, to be stated in the PR, not in the reason string: `dispatch_tool_call` calls `_authorize_call` (`server/mcp_remote/tools.py` L93) for every tool except the two in `_NO_TASK_TOOLS` (L87), `aifactory.list_projects` and `aifactory.questions_pending`, which take no project and instead filter their results (`_accessible_project_ids(key)` near L438 for the project list; `_dispatch_question` for questions). `test_mcp_dispatchers_call_project_guards` mocks `_authorize_call`, so it proves the dispatcher calls it, not what it checks; the real transport path is covered by `apps/web-server/tests/test_mcp_remote_session_key.py`, which is in `## Tests`. If `create_app()` already mounted the router because the environment flag is set, the duplicate mount is harmless to the walker.
   - `NON_PROJECT_ROUTES` (L68-226) becomes `dict[tuple[str, str], str]`, route → reason. Build it from groups so each reason is written once, for example `NON_PROJECT_ROUTES = {route: reason for reason, routes in _NON_PROJECT_GROUPS.items() for route in routes}` with `_NON_PROJECT_GROUPS: dict[str, tuple[tuple[str, str], ...]]`. Assert in the main test: `all(reason.strip() for reason in NON_PROJECT_ROUTES.values())` and that no route is in two groups (`sum(len(v) for v in groups.values()) == len(NON_PROJECT_ROUTES)`). Keep every existing entry; add `("GET", "/api/github/cli/check")` with reason "host utility: reports whether the gh binary is installed; reads no project data".
   - Reasons: open the handler for a group before naming it. Suggested groups: public or pre-login (`/`, `/api/health`, `/metrics`, `/.well-known/…`, login/OIDC/register); caller's own account (`/api/auth/me`, keys, notifications, tab-state, git/email credentials); org-scoped, guarded by org membership (`/api/orgs/…`, audit, access-review, gdpr-erasure); deployment settings and provider profiles (`/api/settings/…`, llm-endpoints, ollama, memory, mcp test); host utility with no project data (claude-code, github cli/auth/user/models, updates, skills catalog, logs); not-implemented stubs that return a fixed body (`/api/terminals/restore`, `restore-date`, `session-dates`, `sessions/{date}`, `{terminal_id}/invoke-claude`, `{terminal_id}/resume-claude`, `generate-name` if it is one). These entries are exempt on `dev` today; this step documents them and does not widen the list beyond the three additions named in this step. If an existing entry's code does not support any of the group reasons, keep the entry, give it a reason that states only what the handler does (no claim that it is safe), list it in the PR under "allowlist findings" and file a follow-up issue; do not fix it here.
   - Replace `test_unguarded_route_fails_actual_checker` (L313-321) with negatives on a throwaway `FastAPI()` app, each asserting `not _route_is_guarded(route)`:
     a. path-parameter handler with no guard (the existing case);
     b. handler whose body is only `# require_project_role(...)` in a comment plus a docstring naming `ProjectAccessChecker`, and a second handler whose body is the bare reference `_ = project_authz.require_project_role` (the old walker collected names from the syntax tree, so it was the bare reference and the resolver call, not the comment, that passed);
     g. a REST route `/tasks/{task_id}/x` decorated only with `@project_authz.guarded_by(project_authz.require_project_role)`: `_route_is_guarded(route)` is true but `_needs_dependency_guard(route) and not _dependency_guard(route)` is also true, so the main test would reject it (`pop` it from `ENDPOINT_GUARDS` afterwards);
     c. handler that calls only `project_authz.resolve_owner_org_id(request, db)`;
     d. `@app.websocket("/ws/x")` handler with no declaration (find it with `isinstance(r, APIWebSocketRoute)`);
     plus e. `pytest.raises(ValueError)` for `project_authz.guarded_by(lambda: None)` and for `project_authz.guarded_by()`; and f. one positive: a handler decorated `@project_authz.guarded_by(project_authz.require_project_role)` under `@app.get("/x")` is guarded, and a route with `dependencies=[Depends(project_authz.require_project_access())]` is guarded. Remove the positive handler from `project_authz.ENDPOINT_GUARDS` at the end of the test (`pop`).
   Deps: 1
   Traps: `uncollected-tests-allowlist.toml` and CI collect this file already; do not rename it. Do not add `xfail`/`skip` to make the red state committable: either commit steps 2-4 as one commit, or commit step 2 only once step 4 is green. `scripts/cq_ratchet.py` may count `# noqa`/`type: ignore`; do not add new ones. The file is long (741 lines); edit only the regions named, the role-matrix tests below L390 stay untouched.

3. Register the guards defined outside `project_authz.py` → verify by the test command: the main test still fails, `no_dependency_guard` is empty, and `unguarded` lists exactly the 58 pairs of step 4's tables (measured on 34e19b4b: 76 pairs passed by source inspection only; 17 are covered by the dependencies registered here and `GET /api/github/cli/check` was allowlisted in step 2).
   Import `project_guard` from `server.routes.project_authz` (match each file's existing import style, relative or absolute) and apply it:
   - `apps/web-server/server/routes/project_github.py` L22: `@project_guard` on `project_github_token`.
   - `apps/web-server/server/mcp_stdio/auth.py` L212-213: replace `_check.project_guard = True  # type: ignore[attr-defined]` and `return _check` with `return project_guard(_check)` in `require_acw_access` only. Leave `require_acw_scope` (L156) and `require_acw_principal` (L186) unregistered.
   - `apps/web-server/server/routes/worktree_tools.py` L44: `_worktree_path_member`.
   - `apps/web-server/server/routes/git.py` L67, L71: `_git_query_path_viewer`, `_git_body_path_member`.
   - `apps/web-server/server/routes/github.py` L133, L139, L146, L150, L157: `_github_auto_detect_admin`, `_github_persist_token_admin`, `_github_detect_repo_viewer`, `_github_remote_admin`, `_github_fork_info_viewer`.
   - `apps/web-server/server/routes/investigations.py` L155: `_pod_auth`, with the one-line comment `# run-token guard: the run row binds the project`.
   - `apps/web-server/server/routes/terminal.py` L157, L173, L195: `_service_only`, `_authorize_path`, `_owned`.
   - `apps/web-server/server/pty/access.py` L30: `may_use`.
   - `apps/web-server/server/websockets/events.py` L179: `_org_lookup_ok`.
   - `apps/web-server/server/websockets/task_access.py` L35, L94: `class TaskSocketAccess`, `class AllTaskSocketAccess`.
   Before decorating each function, read its body and confirm it reaches a guard registered in step 1 or refuses on its own (`_service_only`, `_pod_auth`, `_org_lookup_ok` refuse on their own). If one does not, do not register it: report it and record a deviation.
   Deps: 1, 2
   Traps: `_check` in `require_acw_access` is a closure built per call; `project_guard(_check)` must wrap the returned object, not decorate the inner `def` differently for the two sibling factories. `_pod_auth` is used through `_PodAuth = Annotated[None, Depends(_pod_auth)]` (L168): the decorator returns the same function, so that line needs no change. Check for import cycles after each file: `apps/backend/.venv/bin/python -c "import sys; sys.path.insert(0,'apps/web-server'); import server.main"`. Other teams edit these modules in this wave: touch only the decorator and import lines.

4. Declare the in-body guard on each handler in the tables below with `@guarded_by(<guard>, ...)` placed directly under the route decorator → verify by the test command: all tests pass (72 + new negatives, 0 failed).
   Import `guarded_by` and the guards named from `server.routes.project_authz` (or the guard's own module). For each row: read the handler, find the call that authorizes, follow helpers until a registered guard is reached, and name that registered guard (the last column is what source inspection saw, a hint, not the answer). Name every registered guard the body relies on when there are two branches (for example `clear_terminal_sessions` uses `_authorize_path` and `_service_only`).

   {"event": "Logging initialized. Log directory: /home/olafkfreund/.aifactory/logs", "level": "info", "logger": "server.logging_config", "timestamp": "2026-12-05T11:22:31.258121Z"}
   {"event": "Log files: server.log, errors.log, agent.log", "level": "info", "logger": "server.logging_config", "timestamp": "2026-12-05T11:22:31.258341Z"}
   {"event": "Stdio MCP proxy mounted at /api/mcp-stdio", "level": "info", "logger": "server.main", "timestamp": "2026-12-05T11:22:31.640997Z"}
   {"event": "Logging initialized. Log directory: /home/olafkfreund/.aifactory/logs", "level": "info", "logger": "server.logging_config", "timestamp": "2026-12-05T11:22:31.666683Z"}
   {"event": "Log files: server.log, errors.log, agent.log", "level": "info", "logger": "server.logging_config", "timestamp": "2026-12-05T11:22:31.666839Z"}
   {"event": "Stdio MCP proxy mounted at /api/mcp-stdio", "level": "info", "logger": "server.main", "timestamp": "2026-12-05T11:22:31.844563Z"}

   `server/mcp_stdio/router.py`

   | Route | Handler (def line on dev) | Guard seen in body or helpers |
   | --- | --- | --- |
   | `POST /api/mcp-stdio/investigations` | `proxy_create_investigation` L177 | `authorize_project_for_user` |
   | `GET /api/mcp-stdio/investigations/{run_id}` | `proxy_get_investigation` L195 | `authorize_project_for_user` |
   | `GET /api/mcp-stdio/investigations/{run_id}/logs` | `proxy_investigation_logs` L206 | `authorize_project_for_user` |
   | `POST /api/mcp-stdio/investigations/{run_id}/lease` | `proxy_investigation_lease` L219 | `authorize_project_for_user` |
   | `POST /api/mcp-stdio/investigations/{run_id}/stop` | `proxy_investigation_stop` L234 | `authorize_project_for_user` |
   | `GET /api/mcp-stdio/projects` | `proxy_list_projects` L305 | `accessible_project_ids` |
   | `GET /api/mcp-stdio/questions/pending` | `proxy_questions_pending` L322 | `accessible_project_ids` |
   | `GET /api/mcp-stdio/tasks` | `proxy_list_tasks` L372 | `accessible_project_ids`, `require_project_role` |
   | `GET /api/mcp-stdio/tasks/running` | `proxy_get_running_tasks` L395 | `accessible_org_ids`, `accessible_project_ids` |
   | `POST /api/mcp-stdio/projects` | `proxy_add_project` L477 | none by name: follow the helper the body calls |

   `server/rmux/bridge.py`

   | Route | Handler (def line on dev) | Guard seen in body or helpers |
   | --- | --- | --- |
   | `POST /api/tasks/{spec_id}/agent-console/attach` | `attach` L230 | `authorize_project_for_user` |
   | `POST /api/tasks/{spec_id}/agent-console/detach` | `detach` L297 | `authorize_project_for_user` |
   | `WS /api/tasks/{spec_id}/agent-console/ws` | `agent_console_ws` L348 | `authorize_project_for_user` |

   `server/routes/copilot_mcp.py`

   | Route | Handler (def line on dev) | Guard seen in body or helpers |
   | --- | --- | --- |
   | `POST /mcp` | `mcp_endpoint` L364 | `require_project_role` |

   `server/routes/execution.py`

   | Route | Handler (def line on dev) | Guard seen in body or helpers |
   | --- | --- | --- |
   | `GET /api/tasks/running` | `get_running_tasks` L323 | `accessible_project_ids` |
   | `POST /api/tasks/from-plan` | `create_from_trusted_plan` L1656 | none by name: follow the helper the body calls |

   `server/routes/files.py`

   | Route | Handler (def line on dev) | Guard seen in body or helpers |
   | --- | --- | --- |
   | `GET /api/files/discover` | `discover_projects` L305 (wrapped) | `accessible_project_ids`, `require_project_role` |
   | `GET /api/files/list` | `list_directory_direct` L400 (wrapped) | `accessible_project_ids`, `require_project_role` |
   | `GET /api/files/read` | `read_file_direct` L460 (wrapped) | `require_project_role` |
   | `GET /api/files/serve` | `serve_project_file` L594 | `require_project_role` |

   `server/routes/from_issue.py`

   | Route | Handler (def line on dev) | Guard seen in body or helpers |
   | --- | --- | --- |
   | `POST /api/tasks/from-issue` | `create_from_issue` L421 | `authorize_project_for_user` |

   `server/routes/github.py`

   | Route | Handler (def line on dev) | Guard seen in body or helpers |
   | --- | --- | --- |
   | `GET /api/github/repos` | `list_github_user_repos` L925 | `accessible_project_ids` |
   | `GET /api/github/branches` | `get_github_branches` L988 | `accessible_project_ids` |
   | `POST /api/github/repos` | `create_github_repo` L1012 (wrapped) | `require_project_role` |

   `server/routes/investigations.py`

   | Route | Handler (def line on dev) | Guard seen in body or helpers |
   | --- | --- | --- |
   | `POST /api/investigations` | `create` L78 | `authorize_project_for_user` |
   | `GET /api/investigations/{run_id}` | `get` L112 | `authorize_project_for_user` |
   | `GET /api/investigations/{run_id}/logs` | `logs` L120 | `authorize_project_for_user` |
   | `POST /api/investigations/{run_id}/lease` | `lease` L132 | `authorize_project_for_user` |
   | `POST /api/investigations/{run_id}/stop` | `stop` L144 | `authorize_project_for_user` |

   `server/routes/merger.py`

   | Route | Handler (def line on dev) | Guard seen in body or helpers |
   | --- | --- | --- |
   | `GET /api/maintenance/merger` | `report_merger` L88 | `accessible_org_ids` |
   | `POST /api/maintenance/merger/run` | `run_merger` L115 | `accessible_org_ids` |

   `server/routes/projects.py`

   | Route | Handler (def line on dev) | Guard seen in body or helpers |
   | --- | --- | --- |
   | `GET /api/projects/by-slug/{slug}` | `get_project_by_slug` L106 | `authorize_project_for_user` |
   | `GET /api/projects` | `list_projects` L487 | `accessible_project_ids` |
   | `POST /api/projects/scan` | `scan_for_projects` L591 | `accessible_project_ids` |
   | `POST /api/projects` | `add_project` L742 | `authorize_project_for_user` |

   `server/routes/stale.py`

   | Route | Handler (def line on dev) | Guard seen in body or helpers |
   | --- | --- | --- |
   | `GET /api/maintenance/stale-tasks` | `report_stale` L186 | `accessible_project_ids` |
   | `POST /api/maintenance/stale-tasks/reap` | `reap_stale` L204 | `accessible_project_ids` |

   `server/routes/tasks.py`

   | Route | Handler (def line on dev) | Guard seen in body or helpers |
   | --- | --- | --- |
   | `GET /api/tasks` | `list_tasks` L128 | `accessible_project_ids`, `require_project_role` |
   | `POST /api/tasks` | `create_task` L249 | `require_project_role` |

   `server/routes/terminal.py`

   | Route | Handler (def line on dev) | Guard seen in body or helpers |
   | --- | --- | --- |
   | `GET /api/terminals` | `list_terminals` L218 | `may_use` |
   | `POST /api/terminals` | `create_terminal` L232 | `may_use` |
   | `GET /api/terminals/sessions` | `get_sessions` L350 | `may_use` |
   | `POST /api/terminals/cleanup` | `cleanup_terminals` L360 | `_service_only` |
   | `DELETE /api/terminals/sessions` | `clear_terminal_sessions` L383 | `_authorize_path`, `_service_only` |
   | `GET /api/terminals/worktrees` | `list_terminal_worktrees` L494 (wrapped) | `_authorize_path` |
   | `POST /api/terminals/worktrees` | `create_terminal_worktree` L517 | `_authorize_path` |
   | `DELETE /api/terminals/worktrees/{name}` | `remove_terminal_worktree` L563 (wrapped) | `_authorize_path` |
   | `GET /api/terminals/{terminal_id}` | `get_terminal` L616 | `_owned` |
   | `DELETE /api/terminals/{terminal_id}` | `close_terminal` L623 | `_owned` |
   | `POST /api/terminals/{terminal_id}/resize` | `resize_terminal` L635 | `_owned` |
   | `POST /api/terminals/{terminal_id}/buffer` | `save_terminal_buffer` L649 | `_owned` |
   | `GET /api/terminals/{terminal_id}/alive` | `check_terminal_alive` L747 | `may_use` |

   `server/websockets/events.py`

   | Route | Handler (def line on dev) | Guard seen in body or helpers |
   | --- | --- | --- |
   | `WS /ws/events` | `events_websocket` L194 | `_org_lookup_ok` |

   `server/websockets/logs.py`

   | Route | Handler (def line on dev) | Guard seen in body or helpers |
   | --- | --- | --- |
   | `WS /ws/tasks/{task_id}/logs` | `task_logs_websocket` L19 | `TaskSocketAccess` |
   | `WS /ws/logs` | `all_logs_websocket` L86 | `AllTaskSocketAccess` |

   `server/websockets/progress.py`

   | Route | Handler (def line on dev) | Guard seen in body or helpers |
   | --- | --- | --- |
   | `WS /ws/tasks/{task_id}/progress` | `task_progress_websocket` L19 | `TaskSocketAccess` |
   | `WS /ws/progress` | `all_progress_websocket` L100 | `AllTaskSocketAccess` |

   `server/websockets/terminal.py`

   | Route | Handler (def line on dev) | Guard seen in body or helpers |
   | --- | --- | --- |
   | `WS /ws/terminal/{terminal_id}` | `terminal_websocket` L54 | `may_use` |

   Known cases: `proxy_add_project` delegates to `routes.projects.add_project`; declare the guard `add_project` declares. `create_from_trusted_plan` authorizes through `_authorize_resolved_project` (execution.py); follow it. `create_github_repo` authorizes through `_authorize_github_path` → `authorize_host_path`. `list_terminals` and `get_sessions` filter through `_visible` → `may_use`. The `mcp_stdio` investigation proxies call the `routes/investigations.py` handlers or their helper; name the guard those reach.
   If a handler reaches no registered guard: it is a finding. A one-line guard call that matches its siblings may be added here and recorded under `## Deviations`. Anything larger: do not allowlist it and do not declare a guard it does not reach. Leave the test red for that route, file the issue, and stop with `needs_owner`, naming the route and the missing check. The only route moved to the allowlist by this plan is `GET /api/github/cli/check`, whose handler (`routes/github.py` L469-486) runs `gh --version` and reads no request input.
   Deps: 1, 2, 3
   Traps: rows marked `(wrapped)` have `@honest_status` under the route decorator; `execution.py` also uses `@audit_task_route`. `@guarded_by` must sit between the route decorator and any wrapping decorator, because the test looks up `route.endpoint`, which is the wrapper. Order for WebSockets is the same: `@router.websocket(...)` then `@guarded_by(...)`. A declaration names objects, so the guard must be imported in that module; do not import a guard into a module only to name one the body does not reach. Do not reformat the handlers; `ruff format` only what you touched.

5. Verify the whole change and write the PR notes → verify by the commands in `## Tests`, all green.
   PR body must contain: links to `intent/`, `spec/`, `plan/` for this slug; who did which step; the red output count from step 2; any "allowlist findings" and unguarded-handler findings; the accepted limit of `guarded_by`; and "Follow-ups to file: PFactory (route-table test, see PFactory#1103) and TFactory (see TFactory#1651) need the same registry; not implemented here."
   Deps: 4
   Traps: never merge; the coordinator merges. `gh` watch commands need `--interval 60`. A shared CI blocker means stop and report blocked.

6. Merge `origin/dev` into the branch (scope extension, 2026-12-12). Resolve the conflicts in `apps/web-server/server/pty/access.py`, `apps/web-server/server/routes/project_authz.py`, `apps/web-server/server/websockets/events.py`, `apps/web-server/server/websockets/task_access.py` and `apps/web-server/tests/test_project_authz_route_table.py`. Keep every dev guard and behaviour, and keep this plan's registry, `@guarded_by` declarations and walker. Every route or WebSocket that dev added must pass the walker: registered, declared with `@guarded_by`, or allowlisted with a reason.
   → verify by `## Tests` all green.
   Deps: 5
   Traps: do not weaken a dev guard to make the walker pass; declare it instead.

7. Diff review round 3, folded in:
   - (a) A guard registry entry names the path parameters its guard authorizes: project guards name `project_id` (and `slug` where used); task guards name `task_id` and `spec_id`. The walker credits a dependency guard on a route only when the route's path has one of the parameters that guard authorizes. Otherwise the route needs `@guarded_by` or an allowlist entry. Add negative tests: a project guard as a dependency on a route whose only path parameter is `task_id` is not credited, and a task guard on a `project_id` route is not credited. Diff review round 4 (F1) tightens this: when the path has `project_id`, `projectId` or `task_id`, the guard must authorize one of those; a guard for another parameter of the same path (the `run_id` run token) is not credited. Negative test on a mixed-parameter route.
   - (b) Each public allowlist entry for an OAuth or email callback route states, in its reason, how the request is bound to the caller (the state parameter and the function that checks it). A test asserts that every callback allowlist reason names that function.
   - (c) Record red and green runs for (a) and (b) under `## Evidence`, plus the walker's intermediate route-gate counts before and after.
   - (d) Query and body parameters (amendment 2026-12-12, after step 7 left 14 routes unguarded).
     - A dependency guard is also credited when the route has no path parameter that the guard authorizes, provided the dependency itself reads one of its authorized names as a query or body parameter. The walker checks this from the dependency's FastAPI dependant, not from source text.
     - A route whose path has a parameter the guard does not authorize still gets no credit. For example, a project guard reading query `project_id` on a `/tasks/{task_id}` route is not credited.
     - Add a negative test for that case, and a positive test for a body-bound `project_id` on a pathless route.
     - The 14 routes (two create-and-run, two worktree-open, five GitHub, five Git) must pass without allowlist entries. Eight of them get their credit from step 8, not from this walker rule.
   - (e) Fix the ratchet's `TID252` (relative import) in `apps/web-server/server/rmux/bridge.py`, a file this plan already lists.
   → verify by `## Tests` all green.
   Deps: 6
   Traps: tests only, plus registry metadata in `project_authz.py`; no change to run-time authorization.

8. Owner decision 2026-12-22, option (c). Add `@guarded_by(<guard>)` directly under the route decorator of the eight routes, keeping each dependency as it is:
   - `POST /api/tasks/create-and-run` → `ProjectAccessChecker`
   - `POST /api/mcp-stdio/tasks/create-and-run` → `authorize_project_for_user` (what `require_acw_access` calls)
   - `POST /api/tasks/worktree/open-in-ide`, `.../open-in-terminal` → `_worktree_path_member`
   - `POST /api/git/init` → `_git_body_path_member`
   - `GET /api/github/auto-detect` → `_github_auto_detect_admin`
   - `POST /api/github/persist-token` → `_github_persist_token_admin`
   - `POST /api/github/remote` → `_github_remote_admin`

   Update the `guarded_by` docstring to say it also covers such a dependency. In `test_project_authz_route_table.py` add one refusal test per route, against the real router and the real role check. Each must be refused by the route's own guard (the GitHub routers also run `project_github_token`, so those requests are chosen to pass it), and each must fail when that guard is removed.
   → verify by `## Tests` all green, and by removing each guard temporarily and seeing its test fail.
   Deps: 6, 7; then merge `origin/dev` once more first.
   Traps: no run-time behaviour change; the tests must not launch a process or write outside `tmp_path` even with the guard removed.

## Post-merge

1. None. No deploy, no cluster change.

## Tests

- `apps/backend/.venv/bin/pytest apps/web-server/tests/test_project_authz_route_table.py -q -o asyncio_mode=auto` → all pass.
- `apps/backend/.venv/bin/pytest apps/web-server/tests/test_projects_registry_api.py apps/web-server/tests/test_ws_CrossOrg_authz.py apps/web-server/tests/test_scoped_service_tokens.py apps/web-server/tests/test_mcp_remote_session_key.py -q -o asyncio_mode=auto` → all pass (all four files exist on 34e19b4b).
- `apps/backend/.venv/bin/pytest tests/test_project_registry_containment.py tests/test_from_issue_project_access.py -q` → all pass.
- `grep -n "import ast\|import inspect\|import textwrap\|PROJECT_AUTHZ_PRIMITIVES" apps/web-server/tests/test_project_authz_route_table.py; grep -rn "project_guard = True" apps/web-server/server` → no output.
- `apps/backend/.venv/bin/ruff check $(git diff --name-only origin/dev -- '*.py') && apps/backend/.venv/bin/ruff format --check $(git diff --name-only origin/dev -- '*.py')` → clean.
- `python3 scripts/cq_ratchet.py --config standards/ruff.toml` (CI form; the script requires `--config`) → no regression.

## Rollback

Revert the pull request's merge commit. Nothing persists: no data, schema, config or deployment change.

## Draft review

Codex plan review through the `codex exec --sandbox read-only` CLI (agent-mcp was disconnected), two rounds, static and read-only. Review output is advice, not approval.

Round 1 (NOT READY), four findings, all confirmed and fixed in this plan:

- F1 [blocker] the path-parameter dependency rule contradicted the WebSocket declarations → the rule is stated as REST-only (today's behaviour), `_needs_dependency_guard` and negative test g added.
- F2 [blocker] an `UNREVIEWED` allowlist reason could turn an unguarded route green → removed; an unguarded route is fixed in one line or the work stops red with `needs_owner`.
- F3 the opt-in remote MCP transport routes were outside the walk → the test mounts `mcp_remote.server.router`.
- F4 two asserts would hide one failure list → one combined assert.
- Claim refuted by the reviewer and accepted: a guard named only in a comment does not pass the old walker (it reads the syntax tree); a bare reference or a resolver call does. The intent was corrected and re-approved, and negative test b gained the bare-reference case.
- Unverified by the reviewer (static review): the `72 passed` baseline and the 58 count. The designer ran the baseline; step 3 re-measures the count.

Round 2 (NOT READY), F1, F2 and F4 confirmed resolved; two findings, both confirmed and fixed after the round (not re-reviewed: the two-round cap was reached):

- F3 again: the remote MCP mount was still optional → the import is mandatory and both pairs are asserted in `seen_routes`.
- New [blocker]: the MCP transport allowlist reason cited a test that mocks `_authorize_call` → the reason no longer cites it; the plan documents the two unfiltered-by-`_authorize_call` list tools and their result filters, and `test_mcp_remote_session_key.py` is in `## Tests`.

## Deviations

Step 2 review fixes in `apps/web-server/tests/test_project_authz_route_table.py`:

- P1: The walker rejects class constructors as guard dependencies. Registered classes still work in `guarded_by`, and callable checker instances still count as dependencies.
- P2: The walker excludes the query-only GitHub auto-detect dependency on REST routes with a project or task path parameter. It still credits the dependency on `/auto-detect`.

Regression and verification evidence from the worktree root:

- Before the fixes, `apps/backend/.venv/bin/python -m pytest -q apps/web-server/tests/test_project_authz_route_table.py -k 'test_guard_constructor_is_not_a_dependency_guard or test_github_query_guard_does_not_cover_a_path_parameter'` exited 1 with 2 failed, 75 deselected, and 7 warnings. Both tests failed with `AssertionError: assert not True` because the walker credited the dependency on `/projects/{project_id}`.
- After the fixes, `apps/backend/.venv/bin/python -m pytest -q apps/web-server/tests/test_project_authz_route_table.py apps/web-server/tests/test_ws_CrossOrg_authz.py` exited 0 with 80 passed and 7 warnings.
- `apps/backend/.venv/bin/ruff check apps/web-server` exited 0 with zero violations.
- `apps/backend/.venv/bin/ruff check --config standards/ruff.toml apps/web-server/tests/test_project_authz_route_table.py --output-format concise` exited 0 with zero violations.
- `apps/backend/.venv/bin/ruff format --check apps/web-server/tests/test_project_authz_route_table.py` exited 0 with 1 file already formatted.

Step 7 registers parameter names where the dependencies are defined, including
`require_acw_access` (`task_id`, `project_id`), `project_github_token`
(`projectId`) and `_pod_auth` (`run_id`). The checker classes name only the
parameters their implementations read. Routes that resolve a slug or spec ID
continue to use their existing handler declarations. The literal path-match
rule leaves 14 query/body-scoped routes without gate credit. Their FastAPI
dependencies are already present. No exemption was added for them.

Step 7(d) remains incomplete for eight routes. Their guards read the raw
FastAPI Request. The guard dependants expose the injected request but have no
query or body field for the authorized name. Endpoint input metadata alone
cannot establish which field the guard reads. Giving these guards explicit
FastAPI parameter bindings would go beyond the approved tests and registry
metadata change.

Step 8: `origin/dev` was merged a second time (b436f0ea, AIFactory#2339), after the
pull request conflicted and so could not run CI. AIFactory#2339 added
`visible_project_roles`, which `list_projects` now reads in place of
`accessible_project_ids`. It is registered with `@project_guard` and
`list_projects` declares it: one guard more than the list in steps 1 and 3.
`get_project_by_slug` reaches it too, through `_visible_projects`, so it declares
`visible_project_roles` in place of the `accessible_project_ids` in step 4's table.

## Evidence

- 6: After resolving all five conflicts, the step 6 walker classified 389 unique method/path pairs: 167 dependency, 58 declaration, 164 allowlist, 0 unguarded and 0 missing required dependency.
- 7 red: `pytest apps/web-server/tests/test_project_authz_route_table.py -q -o asyncio_mode=auto -k 'dependency_must_authorize or callback_reasons'` → 4 failed, 77 deselected. Both crossed project/task checkers and a pathless project checker were credited; the OIDC reason omitted its state checker.
- 7: Same focused command after the change → 4 passed, 77 deselected. The callback test checks all three allowlisted callbacks.
- 7: Final walker counts for the same 389 pairs: 153 dependency, 58 declaration, 164 allowlist, 14 unguarded and 0 missing required dependency. The route-table suite returned 1 failed, 80 passed. The failures of gate coverage are the two create-and-run routes, the two worktree open routes, five GitHub routes (auto-detect, persist-token, detect-repo, remote, fork-info) and five Git routes (branches, current-branch, main-branch, status, init).
- 7: The four registry/WebSocket/token/MCP files passed (27 tests), as did both containment files (27 tests). The specified backend interpreter has MCP 1.30.0 and cannot collect the two MCP-importing suites directly (`Server.__init__() got an unexpected keyword argument 'on_list_tools'`). The route-table and related results used that interpreter with PYTHONPATH unset and the cached lockfile version of MCP (2.2.0) first on sys.path.
- 7: Ruff check and format check passed on 36 Python files against origin/dev. Both source-inspection/legacy-marker searches returned no matches. The listed ratchet command requires additional arguments in the merged version; with `--base origin/dev --ruff <venv>/bin/ruff --paths 'apps/web-server/*.py'` it reported 24 unchanged and one regression in `rmux/bridge.py` (TID252, 8 → 9). Steps 6 and 7 did not edit that module.

- Steps 2-4 committed together (no xfail). Step 2 red line was observed by the earlier team run; not re-captured after the pause.
- Final: route-table test `75 passed`; registry/ws/token/mcp tests `27 passed`; containment tests `27 passed`; ruff check/format clean on changed files.

- 7(d) red: `pytest apps/web-server/tests/test_project_authz_route_table.py -q -o asyncio_mode=auto -k 'query_project_guard or body_project_guard'` → 1 failed (pathless body guard), 1 passed (query project guard on task path), 81 deselected.
- 7(d): The same focused run after checking the guard dependant’s query and body fields → 2 passed, 81 deselected. The full route-table suite returned 82 passed, 1 failed. Of 389 unique method/path pairs, 159 have dependency credit, 58 declaration credit, 164 allowlist entries and 8 no credit. Zero required path dependencies are missing. The six newly credited routes are Git branches, current-branch, main-branch, status and GitHub detect-repo and fork-info. The eight remaining are both create-and-run, both worktree-open, Git init and GitHub auto-detect, persist-token and remote.
- 7(d–e): The four registry/WebSocket/token/MCP suites passed all 27 tests. Both containment suites passed all 27 tests. Runs used the specified backend interpreter with PYTHONPATH unset and the cached lockfile MCP 2.2.0 first on sys.path. Both legacy-marker searches returned zero matches.
- 7(e): Ruff check and format check passed on all 36 Python paths in the diff against origin/dev. `scripts/cq_ratchet.py --config standards/ruff.toml --base origin/dev --ruff <venv>/bin/ruff --paths 'apps/web-server/*.py'` → 25 files checked, 1 improved, 24 unchanged, 0 regressed.

- 8 (2026-12-22), after merging `origin/dev` at 15f2be63 (one import conflict in `project_authz.py`, both sides kept): route-table suite 1 failed, 82 passed; the unguarded list was exactly the eight routes of step 8. With the eight declarations: 83 passed. With the eight refusal tests: 91 passed.
- 8: each dependency removed in turn (swapped for a no-op or for the scope-only check on the two create-and-run routes), its own refusal test run, file restored: all eight tests failed, each on the sink's 418, meaning the refused caller reached the handler.
- 8: `ruff check` and `ruff format --check` clean on the 25 changed Python files; `cq_ratchet.py --config standards/ruff.toml --base origin/dev` → 1 improved, 24 unchanged, 0 regressed. Registry/WebSocket/token/MCP suites 27 passed; containment suites 27 passed. Run in a fresh venv built from the requirements files (mcp 2.4.0, authlib 1.9.12).
- 8: full `apps/web-server/tests`: 1958 passed, 1 failed; full `tests -m "not slow"`: 8790 passed, 2 failed, 60 skipped. `test_e2e_workflows.py::...::test_project_onboarding_workflow` and `test_worktree_cleanup.py::test_failed_removal_is_returned_and_logged` pass when run alone (on this branch and on dev). `rmux/test_wrapper.py::...::test_never_returns_slash_tmp` fails on dev too here, because the temporary HOME is under `/tmp`.
- 8, after the second dev merge (two files conflicted: `project_authz.py` and the route-table test): route-table suite 91 passed; the eight guard removals repeated, all eight tests failed; ruff, format and the ruff ratchet clean; five root suites for MCP stdio and project containment 95 passed; full `apps/web-server/tests` 1961 passed, 1 failed (the same onboarding test, which passes alone).
- 8, CI on 6d8ac70c: the mypy ratchet failed on the route-table test (1 → 4 errors, in test code from earlier steps: one return type, three decorators from the `server` package that mypy sees as untyped). The return is narrowed and the decorators applied as calls; `cq_ratchet.py --tool mypy --config standards/mypy.ini` then reports 0 regressed, route-table suite 91 passed. `refresh-and-validate` (not a required check) also failed: `docs/dependencies.md` is stale for the authlib pin already on `dev` (AIFactory#2360), not from this change.
- Round 4 fixes, after `origin/dev` was merged once more (86cb60a0, no conflict). F1 red: the new mixed-parameter case of `test_dependency_must_authorize_route_parameter` failed before the walker change (1 failed, 3 passed); after it the route-table suite is 92 passed. Ruff check and format clean on 25 changed Python files; ruff and mypy ratchets as CI runs them: 1 improved, 24 unchanged, 0 regressed. Full `apps/web-server/tests`: 1981 passed, 1 failed; the failure (`test_project_onboarding_workflow`, unbound database session) also happens on clean `origin/dev` at 86cb60a0 when run alone.
- Round 5 fix (review F1), after `origin/dev` was merged once more (23c3603c, no conflict): the running-tasks proxy declares both guards it can call. Web-server suite (`-n 8 -o asyncio_mode=auto`, temporary HOME): 1980 passed, 2 failed. `test_project_onboarding_workflow` fails alone too (the known one above); `test_project_settings_store.py::test_reappearing_file_is_ignored_and_logs_keys_only` passes when run alone. Ruff check and format clean on 25 changed Python files; ruff and mypy ratchets: 1 improved, 24 unchanged, 0 regressed. Root `tests -m "not slow"` in eight parallel processes: 8806 passed, 12 failed; 11 of the 12 pass when run on their own, and `rmux/test_wrapper.py::test_never_returns_slash_tmp` fails because the temporary HOME is under `/tmp`.

## Review triage

Diff review, Codex round 1 plus a manager-side check (2026-12-22): NOT READY.

- F1 (codex, P2) confirmed: a dependency guard for any path parameter satisfied a project or task route. Fixed (step 7(a)); no current route was affected.
- F2 (codex, P3) confirmed: three memory routes with fixed replies were allowlisted as deployment settings. Moved to the "not implemented" group.
- F3 (manager-side check, P3) confirmed: `get_project_by_slug` declared a guard it no longer reaches. It now names `visible_project_roles`.
- Seen while fixing F2, not changed (outside the three routes named): these entries of the deployment-settings group also answer with a fixed or request-echoing body: `GET /api/memory/databases`, `GET /api/memory/infrastructure`, `POST /api/settings/claude-profiles/{profile_id}/complete-oauth`, `GET /api/settings/source-env`, `GET /api/settings/source-token-check`, `POST /api/ollama/install`, `POST /api/mcp/test-connection`. They name no project either way; only the stated reason is imprecise.

Diff review, Codex round 2 (2026-12-22): NOT READY, 3 findings. F1 confirmed, to fix. F2 and F3 true but not exposed, deferred.

- F1 (P3 after reading the code; Codex said P2) confirmed and fixed: `proxy_get_running_tasks` declared one of the two guards its branches call (step 4). The filtering itself was correct.
- F2 (codex, P2) deferred hardening: a future subclass of a registered checker that overrides the check without registering would still be credited. The one unregistered subclass today calls the parent check, and crediting subclasses is by design.
- F3 (codex, P2) deferred hardening: a route with both a project and a task parameter would be satisfied by a guard for either one. The built app has no such route; step 7(a) asks for one matching guard.
