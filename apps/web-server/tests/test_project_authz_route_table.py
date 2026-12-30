"""Generated route-table authz walker and require_project_role matrix tests (#2181)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import Body, Depends, FastAPI, HTTPException, Request, WebSocket
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, APIWebSocketRoute
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from server.database.engine import get_db
from server.database.models import (
    Base,
    Organization,
    OrgMember,
    Team,
    TeamMembership,
    User,
)
from server.main import create_app
from server.mcp_remote import tools as mcp_remote_tools
from server.mcp_remote.auth import AuthenticatedKey
from server.mcp_remote.server import router as mcp_remote_router
from server.mcp_stdio import auth as stdio_auth
from server.mcp_stdio.router import investigation_router, router
from server.rmux import console_router
from server.routes import (
    context,
    copilot_mcp,
    execution,
    git,
    github,
    investigations,
    project_authz,
    project_github,
    worktree_tools,
)
from server.utils.roles import ROLE_LEVELS
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

_DUMMY_HASH = "x"
_WEB_SERVER = Path(__file__).resolve().parents[1]
if str(_WEB_SERVER) not in sys.path:
    sys.path.insert(0, str(_WEB_SERVER))

# Allowlist of routes that name no project, grouped by the reason each is exempt.
_NON_PROJECT_GROUPS: dict[str, tuple[tuple[str, str], ...]] = {
    "host utility: reports whether the gh binary is installed; reads no project data": (
        ("GET", "/api/github/cli/check"),
    ),
    "HMAC-authenticated webhook; takes no project id": (
        ("POST", "/api/intake/webhook/github"),
    ),
    "MCP transport: authenticates the acw key; authorization is per tool call": (
        ("GET", "/api/mcp-remote/sse"),
        ("POST", "/api/mcp-remote/messages/"),
    ),
    "authorize_access_token checks the state parameter against the initiating OIDC session": (
        ("GET", "/api/auth/oidc/callback"),
    ),
    "gmail_oauth_callback consumes one-time state to identify the initiating user": (
        ("GET", "/api/email/auth/gmail/callback"),
    ),
    "outlook_oauth_callback consumes one-time state to identify the initiating user": (
        ("GET", "/api/email/auth/outlook/callback"),
    ),
    "public or pre-login: served without a session (login, refresh, health, metrics)": (
        ("GET", "/"),
        ("GET", "/.well-known/agent-skills/index.json"),
        ("GET", "/api/auth/identity-providers"),
        ("GET", "/api/auth/oidc/enabled"),
        ("GET", "/api/auth/oidc/login"),
        ("GET", "/api/health"),
        ("GET", "/metrics"),
        ("POST", "/api/auth/login"),
        ("POST", "/api/auth/logout"),
        ("POST", "/api/auth/oidc/logout"),
        ("POST", "/api/auth/oidc/refresh"),
        ("POST", "/api/auth/refresh"),
        ("POST", "/api/auth/register"),
        ("POST", "/api/logs/frontend"),
    ),
    "caller's own account: rows are selected by the authenticated user's id": (
        ("DELETE", "/api/email/accounts/{account_id}"),
        ("DELETE", "/api/keys/{key_id}"),
        ("DELETE", "/api/llm-endpoints/{endpoint_id}"),
        ("GET", "/api/auth/me"),
        ("GET", "/api/email/accounts"),
        ("GET", "/api/email/auth/gmail/start"),
        ("GET", "/api/email/auth/outlook/start"),
        ("GET", "/api/keys"),
        ("GET", "/api/llm-endpoints"),
        ("GET", "/api/llm-endpoints/{endpoint_id}"),
        ("GET", "/api/notifications"),
        ("GET", "/api/notifications/unread-count"),
        ("POST", "/api/email/test/{account_id}"),
        ("POST", "/api/keys"),
        ("POST", "/api/llm-endpoints"),
        ("POST", "/api/llm-endpoints/{endpoint_id}/test"),
        ("POST", "/api/notifications/read-all"),
        ("POST", "/api/notifications/{notification_id}/read"),
        ("PUT", "/api/llm-endpoints/{endpoint_id}"),
    ),
    "org-scoped: uses the caller's org memberships or an org role; no project named": (
        ("DELETE", "/api/git-credentials/{cred_id}"),
        ("DELETE", "/api/orgs/{org_id}"),
        ("DELETE", "/api/orgs/{org_id}/members/{user_id}"),
        ("GET", "/api/admin/access-review"),
        ("GET", "/api/audit/export"),
        ("GET", "/api/git-credentials"),
        ("GET", "/api/orgs"),
        ("GET", "/api/orgs/{org_id}"),
        ("GET", "/api/orgs/{org_id}/audit"),
        ("GET", "/api/orgs/{org_id}/registry/conflicts"),
        ("POST", "/api/orgs/{org_id}/service-keys"),
        ("GET", "/api/orgs/{org_id}/service-keys"),
        ("DELETE", "/api/orgs/{org_id}/service-keys/{key_id}"),
        ("GET", "/api/orgs/{org_id}/members"),
        ("POST", "/api/git-credentials"),
        ("POST", "/api/orgs"),
        ("POST", "/api/orgs/{org_id}/members/invite"),
        ("PUT", "/api/orgs/{org_id}"),
        ("PUT", "/api/orgs/{org_id}/members/{user_id}"),
    ),
    "org registry and grant lookup require a service key for the requested org": (
        ("GET", "/api/orgs/{org_id}/registry"),
        ("POST", "/api/orgs/{org_id}/grants"),
    ),
    "erases one user's personal data; requires a user; names no project": (
        ("POST", "/api/users/{user_id}/gdpr-erasure"),
    ),
    "CFactory cockpit proxy using the deployment's read key; requires a user; no project filter": (
        ("GET", "/api/needs-you/count"),
        ("GET", "/api/search"),
    ),
    "server log files: lists, reads or clears the deployment's log files; no per-project filter": (
        ("DELETE", "/api/logs/"),
        ("DELETE", "/api/logs/{log_type}"),
        ("GET", "/api/logs/"),
        ("GET", "/api/logs/{log_type}"),
        ("GET", "/api/logs/{log_type}/download"),
        ("GET", "/api/logs/{log_type}/raw"),
    ),
    "not implemented: returns a fixed body and reads nothing": (
        ("POST", "/api/memory/test-connection"),
        ("POST", "/api/memory/test-graphiti"),
        ("POST", "/api/memory/validate-api-key"),
        ("GET", "/api/terminals/session-dates"),
        ("GET", "/api/terminals/sessions/{date}"),
        ("POST", "/api/terminals/restore"),
        ("POST", "/api/terminals/restore-date"),
        ("POST", "/api/terminals/{terminal_id}/invoke-claude"),
        ("POST", "/api/terminals/{terminal_id}/resume-claude"),
    ),
    "deployment settings and provider profiles: one store per deployment, not per project": (
        ("DELETE", "/api/settings/api-profiles/{profile_id}"),
        ("DELETE", "/api/settings/claude-profiles/{profile_id}"),
        ("DELETE", "/api/settings/cli-accounts/{cli}"),
        ("GET", "/api/mcp/detect"),
        ("GET", "/api/memory/databases"),
        ("GET", "/api/memory/infrastructure"),
        ("GET", "/api/ollama/embedding-models"),
        ("GET", "/api/ollama/installed"),
        ("GET", "/api/ollama/models"),
        ("GET", "/api/ollama/status"),
        ("GET", "/api/settings"),
        ("GET", "/api/settings/api-profiles"),
        ("GET", "/api/settings/auth-status"),
        ("GET", "/api/settings/auto-switch"),
        ("GET", "/api/settings/claude-credentials-exist"),
        ("GET", "/api/settings/claude-profiles"),
        ("GET", "/api/settings/claude-profiles/best"),
        ("GET", "/api/settings/cli-accounts/detect"),
        ("GET", "/api/settings/cli-accounts/{cli}/status"),
        ("GET", "/api/settings/local-llm/detect"),
        ("GET", "/api/settings/ollama/models"),
        ("GET", "/api/settings/openai-compat/models"),
        ("GET", "/api/settings/source-env"),
        ("GET", "/api/settings/source-token-check"),
        ("GET", "/api/settings/tab-state"),
        ("GET", "/api/settings/token"),
        ("PATCH", "/api/settings/auto-switch"),
        ("PATCH", "/api/settings/claude-profiles/{profile_id}"),
        ("PATCH", "/api/settings/source-env"),
        ("POST", "/api/mcp/health"),
        ("POST", "/api/mcp/test-connection"),
        ("POST", "/api/ollama/install"),
        ("POST", "/api/ollama/pull"),
        ("POST", "/api/settings/api-key"),
        ("POST", "/api/settings/api-profiles"),
        ("POST", "/api/settings/api-profiles/active"),
        ("POST", "/api/settings/api-profiles/discover-models"),
        ("POST", "/api/settings/api-profiles/test"),
        ("POST", "/api/settings/claude-profiles"),
        ("POST", "/api/settings/claude-profiles/active"),
        ("POST", "/api/settings/claude-profiles/{profile_id}/complete-oauth"),
        ("POST", "/api/settings/claude-profiles/{profile_id}/initialize"),
        ("POST", "/api/settings/claude-profiles/{profile_id}/start-oauth"),
        ("POST", "/api/settings/claude-profiles/{profile_id}/token"),
        ("POST", "/api/settings/cli-accounts/{cli}/api-key"),
        ("POST", "/api/settings/cli-accounts/{cli}/import"),
        ("POST", "/api/settings/cli-accounts/{cli}/install"),
        ("POST", "/api/settings/cli-accounts/{cli}/start-login"),
        ("POST", "/api/settings/cli-accounts/{cli}/start-login-terminal"),
        ("POST", "/api/settings/import-claude-credentials"),
        ("POST", "/api/settings/ollama/models"),
        ("POST", "/api/settings/ollama/pull"),
        ("POST", "/api/settings/ollama/test"),
        ("POST", "/api/settings/openai-compat/test"),
        ("POST", "/api/settings/reset"),
        ("POST", "/api/settings/retry-with-profile"),
        ("POST", "/api/settings/token/regenerate"),
        ("POST", "/api/settings/usage-update"),
        ("PUT", "/api/settings"),
        ("PUT", "/api/settings/api-profiles/{profile_id}"),
        ("PUT", "/api/settings/tab-state"),
    ),
    "reports deployment config or probes a URL given in the request; reads no stored row": (
        ("GET", "/api/email/credentials-status"),
        ("POST", "/api/llm-endpoints/test"),
    ),
    "host utility: server tools or static catalog data; no project data": (
        ("GET", "/api/capabilities"),
        ("GET", "/api/claude-code/version"),
        ("GET", "/api/github/auth/check"),
        ("GET", "/api/github/auth/status"),
        ("GET", "/api/github/features"),
        ("GET", "/api/github/models"),
        ("GET", "/api/github/orgs"),
        ("GET", "/api/github/token"),
        ("GET", "/api/github/user"),
        ("GET", "/api/projects/default-location"),
        ("GET", "/api/skills/categories"),
        ("GET", "/api/skills/list"),
        ("GET", "/api/skills/search"),
        ("GET", "/api/skills/suggest"),
        ("GET", "/api/skills/{category}/{skill_name}"),
        ("GET", "/api/updates/source/check"),
        ("GET", "/api/updates/source/version"),
        ("POST", "/api/claude-code/install"),
        ("POST", "/api/github/auth/start"),
        ("POST", "/api/github/cli/install"),
        ("POST", "/api/tasks/worktree/detect-tools"),
        ("POST", "/api/terminals/generate-name"),
        ("POST", "/api/updates/source/download"),
    ),
}
NON_PROJECT_ROUTES: dict[tuple[str, str], str] = {
    route: reason for reason, routes in _NON_PROJECT_GROUPS.items() for route in routes
}


_PROJECT_PARAMS = ("{project_id}", "{projectId}", "{task_id}")


def _dependency_guard(route: APIRoute | APIWebSocketRoute) -> bool:
    path_params = route.param_convertors.keys()
    # A route that names a project or task needs a guard for one of those;
    # a guard for any other parameter (a run token, say) does not count.
    required = path_params & {"project_id", "projectId", "task_id"} or path_params

    def walk(dependant: Dependant) -> bool:
        for dep in dependant.dependencies:
            authorized = project_authz.dependency_guard_params(dep.call)
            if path_params:
                if authorized & required:
                    return True
            elif any(
                field.alias in authorized
                for field in (*dep.query_params, *dep.body_params)
            ):
                return True
            if walk(dep):
                return True
        return False

    return walk(route.dependant)


def _route_is_guarded(route: APIRoute | APIWebSocketRoute) -> bool:
    return _dependency_guard(route) or route.endpoint in project_authz.ENDPOINT_GUARDS


def _needs_dependency_guard(route: APIRoute | APIWebSocketRoute) -> bool:
    return isinstance(route, APIRoute) and any(p in route.path for p in _PROJECT_PARAMS)


def _route_for(app: FastAPI, path: str) -> APIRoute | APIWebSocketRoute:
    return next(
        r
        for r in app.routes
        if isinstance(r, (APIRoute, APIWebSocketRoute)) and r.path == path
    )


def test_handlers_without_a_registered_guard_are_unguarded() -> None:
    app = FastAPI()

    @app.get("/projects/{project_id}/env")
    async def unguarded(project_id: str):
        return {"projectId": project_id}

    @app.get("/comment")
    async def comment_only():
        """Mentions ProjectAccessChecker without using it."""
        # mentions the guard name in a comment only
        return {}

    @app.get("/reference")
    async def bare_reference():
        _ = project_authz.require_project_role
        return {}

    @app.get("/resolver")
    async def resolver_only(request: Request):
        return await project_authz.resolve_owner_org_id(request, None)

    @app.websocket("/ws/x")
    async def socket(websocket: WebSocket):
        await websocket.close()

    paths = ("/projects/{project_id}/env", "/comment", "/reference", "/resolver")
    for path in paths:
        assert not _route_is_guarded(_route_for(app, path)), path
    ws_route = next(r for r in app.routes if isinstance(r, APIWebSocketRoute))
    assert not _route_is_guarded(ws_route)


def test_declaration_is_not_enough_for_a_path_parameter_rest_route() -> None:
    app = FastAPI()

    @app.get("/tasks/{task_id}/x")
    async def declared(task_id: str):
        return {"id": task_id}

    project_authz.guarded_by(project_authz.require_project_role)(declared)
    try:
        route = _route_for(app, "/tasks/{task_id}/x")
        assert _route_is_guarded(route)
        assert _needs_dependency_guard(route) and not _dependency_guard(route)
    finally:
        project_authz.ENDPOINT_GUARDS.pop(declared, None)


def test_guarded_by_rejects_unregistered_guards() -> None:
    with pytest.raises(ValueError):
        project_authz.guarded_by(lambda: None)
    with pytest.raises(ValueError):
        project_authz.guarded_by()
    with pytest.raises(ValueError):
        project_authz.guarded_by(project_authz.resolve_owner_org_id)


def test_declared_and_dependency_guards_are_guarded() -> None:
    app = FastAPI()

    @app.get("/x")
    @project_authz.guarded_by(project_authz.require_project_role)
    async def declared():
        return {}

    @app.get(
        "/y/{project_id}",
        dependencies=[Depends(project_authz.require_project_access())],
    )
    async def dependent():
        return {}

    try:
        assert _route_is_guarded(_route_for(app, "/x"))
        assert _dependency_guard(_route_for(app, "/y/{project_id}"))
    finally:
        project_authz.ENDPOINT_GUARDS.pop(declared, None)


@pytest.mark.parametrize(
    ("path", "guard"),
    [
        ("/tasks/{task_id}", project_authz.require_project_access()),
        ("/projects/{project_id}", project_authz.require_task_access()),
        ("/unscoped", project_authz.require_project_access()),
        # A guard for another parameter does not check the project (run token).
        ("/projects/{project_id}/x/{run_id}", investigations._pod_auth),
    ],
)
def test_dependency_must_authorize_route_parameter(path, guard) -> None:
    app = FastAPI()

    @app.get(path, dependencies=[Depends(guard)])
    async def endpoint():
        return {}

    assert not _dependency_guard(_route_for(app, path))


def test_query_project_guard_does_not_authorize_task_path() -> None:
    app = FastAPI()

    async def guard(project_id: str):
        pass

    project_authz.project_guard_for("project_id")(guard)

    @app.get("/tasks/{task_id}", dependencies=[Depends(guard)])
    async def endpoint(task_id: str):
        return {"id": task_id}

    assert not _dependency_guard(_route_for(app, "/tasks/{task_id}"))


def test_body_project_guard_authorizes_route_without_path_parameters() -> None:
    app = FastAPI()

    async def guard(project_id: str = Body(embed=True)):
        pass

    project_authz.project_guard_for("project_id")(guard)

    @app.post("/create", dependencies=[Depends(guard)])
    async def endpoint():
        return {}

    assert _dependency_guard(_route_for(app, "/create"))


def test_callback_reasons_identify_state_check() -> None:
    checks = {
        ("GET", "/api/auth/oidc/callback"): "authorize_access_token",
        ("GET", "/api/email/auth/gmail/callback"): "gmail_oauth_callback",
        ("GET", "/api/email/auth/outlook/callback"): "outlook_oauth_callback",
    }
    assert checks.keys() == {
        key for key in NON_PROJECT_ROUTES if key[1].endswith("/callback")
    }
    for key, checker in checks.items():
        reason = NON_PROJECT_ROUTES[key]
        assert "state" in reason and checker in reason, key


def test_guard_constructor_is_not_a_dependency_guard() -> None:
    app = FastAPI()

    @app.get(
        "/projects/{project_id}",
        dependencies=[Depends(project_authz.ProjectAccessChecker)],
    )
    async def project(project_id: str):
        return {"id": project_id}

    assert project_authz.is_project_guard(project_authz.ProjectAccessChecker)
    assert not _dependency_guard(_route_for(app, "/projects/{project_id}"))


def test_github_query_guard_does_not_cover_a_path_parameter() -> None:
    app = FastAPI()

    @app.get(
        "/projects/{project_id}",
        dependencies=[Depends(github._github_auto_detect_admin)],
    )
    async def project(project_id: str):
        return {"id": project_id}

    assert not _dependency_guard(_route_for(app, "/projects/{project_id}"))


def test_every_project_route_ws_and_mcp_tool_is_guarded() -> None:
    """Every route has a registered guard dependency, a guarded_by declaration
    or an allowlist reason; no source inspection."""
    app = create_app()
    app.include_router(investigations.router)
    app.include_router(investigation_router)
    app.include_router(console_router)
    # create_app() mounts this only when AIFACTORY_MCP_REMOTE_ENABLED is set.
    app.include_router(mcp_remote_router)

    seen_routes: set[tuple[str, str]] = set()
    no_dependency_guard: list[tuple[str, str]] = []
    unguarded: list[tuple[str, str, str]] = []

    for route in app.routes:
        if not isinstance(route, (APIRoute, APIWebSocketRoute)):
            continue
        methods = (
            sorted(route.methods - {"HEAD", "OPTIONS"})
            if isinstance(route, APIRoute)
            else ["WS"]
        )
        needs_dependency = _needs_dependency_guard(route) and not _dependency_guard(
            route
        )
        ep_name = f"{route.endpoint.__module__}.{route.endpoint.__name__}"
        for method in methods:
            key = (method, route.path)
            seen_routes.add(key)
            if needs_dependency:
                no_dependency_guard.append(key)
            if key in NON_PROJECT_ROUTES:
                continue
            if not _route_is_guarded(route):
                unguarded.append((method, route.path, ep_name))

    assert not (no_dependency_guard or unguarded), (
        f"no dependency guard: {no_dependency_guard}; unguarded: {unguarded}"
    )
    assert {
        ("GET", "/api/tasks/{task_id}/questions"),
        ("POST", "/api/tasks/{task_id}/questions/{qid}/answer"),
        ("GET", "/api/tasks/{task_id}/questions/{qid}/confirm-token"),
        ("GET", "/api/mcp-remote/sse"),
        ("POST", "/api/mcp-remote/messages/"),
    } <= seen_routes

    # Allowlist hygiene: every entry has a reason and sits in one group only.
    assert all(reason.strip() for reason in NON_PROJECT_ROUTES.values())
    assert sum(len(routes) for routes in _NON_PROJECT_GROUPS.values()) == len(
        NON_PROJECT_ROUTES
    )

    # No project-ID or task-ID parametrized route may be allowlisted.
    bad_allowlisted = [
        entry
        for entry in NON_PROJECT_ROUTES
        if any(p in entry[1] for p in _PROJECT_PARAMS)
    ]
    assert not bad_allowlisted, (
        f"Project/task routes in NON_PROJECT_ROUTES: {bad_allowlisted}"
    )

    stale_allowlist = set(NON_PROJECT_ROUTES) - seen_routes
    assert not stale_allowlist, (
        f"Stale NON_PROJECT_ROUTES entries: {sorted(stale_allowlist)}"
    )

    # Remote MCP tools: every tool must be scope-mapped and authorized in dispatch_tool_call.
    remote_defs = mcp_remote_tools.get_tool_definitions()
    assert len(remote_defs) >= 12
    for tool_def in remote_defs:
        tname = tool_def["name"]
        assert tname in mcp_remote_tools._SCOPE_FOR_TOOL, f"Unscoped MCP tool: {tname}"


@pytest.mark.asyncio
async def test_mcp_dispatchers_call_project_guards(monkeypatch):
    denied = AsyncMock(side_effect=mcp_remote_tools.MCPAuthError("denied"))
    loopback = AsyncMock()
    monkeypatch.setattr(mcp_remote_tools, "_authorize_call", denied)
    monkeypatch.setattr(mcp_remote_tools, "_call_internal", loopback)
    key = mcp_remote_tools.AuthenticatedKey(
        key_id="test",
        user_id="u",
        org_id="org",
        scopes=frozenset({"mcp:read", "mcp:write", "task:merge"}),
    )
    for tool in mcp_remote_tools.get_tool_definitions():
        before = denied.await_count
        result = await mcp_remote_tools.dispatch_tool_call(
            tool["name"], {"task_id": "p:001", "project_id": "p"}, key
        )
        assert result.get("isError") is True
        assert denied.await_count == before + 1
        assert loopback.await_count == 0

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

    monkeypatch.setattr(copilot_mcp.engine, "async_session_factory", Session)
    monkeypatch.setattr(copilot_mcp, "project_id_for_path", lambda _path: "p")
    monkeypatch.setattr(
        copilot_mcp,
        "_resolve_task",
        AsyncMock(return_value=(Path("/repo/.aifactory/specs/001"), {})),
    )
    project_guard = AsyncMock(side_effect=HTTPException(404, "Project not found"))
    monkeypatch.setattr(copilot_mcp, "require_project_role", project_guard)
    for tool in copilot_mcp.MCP_TOOLS:
        before = project_guard.await_count
        with pytest.raises(HTTPException):
            await copilot_mcp._dispatch_tool(tool["name"], {}, None, "001", {"id": "u"})
        assert project_guard.await_count == before + 1


def test_env_route_authorizes_path_project_before_query(monkeypatch):
    calls = []

    async def authorize(_user, project_id, _role, _db):
        calls.append(project_id)
        if project_id != "owned":
            raise HTTPException(status_code=404, detail="Project not found")

    async def db():
        yield object()

    monkeypatch.setattr(project_authz, "require_project_role", authorize)
    monkeypatch.setattr(project_authz, "_auth_disabled", lambda: False)
    app = FastAPI()
    app.include_router(context.project_router, prefix="/api/projects/{projectId}")
    app.dependency_overrides[get_db] = db

    @app.middleware("http")
    async def principal(request, call_next):
        request.state.user = {"id": "caller"}
        return await call_next(request)

    response = TestClient(app).get("/api/projects/hidden/env?project_id=owned")
    assert response.status_code == 404
    assert calls == ["hidden"]


@pytest.fixture
def authz_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Seeded SQLite session factory with two orgs and two teams in org-1."""
    monkeypatch.setattr(project_authz, "_auth_disabled", lambda: False)
    monkeypatch.setattr(project_authz, "_audit_authz_denial", AsyncMock())
    monkeypatch.setattr(
        "server.project_registry.aload_projects",
        AsyncMock(
            return_value={
                "p1": {"org_id": "org-1", "team_id": "team-1", "name": "p1"},
                "p_team2": {
                    "org_id": "org-1",
                    "team_id": "team-2",
                    "name": "p_team2",
                },
                "p_org2": {
                    "org_id": "org-2",
                    "team_id": "team-org2",
                    "name": "p_org2",
                },
            }
        ),
    )

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'matrix.db'}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def _seed() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with session_factory() as db:
            db.add_all(
                [
                    User(id="u-viewer", email="v@x.test", password_hash=_DUMMY_HASH),
                    User(id="u-member", email="m@x.test", password_hash=_DUMMY_HASH),
                    User(id="u-admin", email="a@x.test", password_hash=_DUMMY_HASH),
                    User(id="u-owner", email="o@x.test", password_hash=_DUMMY_HASH),
                    User(id="u-org2", email="o2@x.test", password_hash=_DUMMY_HASH),
                    Organization(
                        id="org-1", name="Org 1", slug="org-1", owner_id="u-owner"
                    ),
                    Organization(
                        id="org-2", name="Org 2", slug="org-2", owner_id="u-org2"
                    ),
                    Team(
                        id="team-1",
                        org_id="org-1",
                        name="Default",
                        slug="default",
                        is_default=True,
                    ),
                    Team(
                        id="team-2",
                        org_id="org-1",
                        name="Platform",
                        slug="platform",
                        is_default=False,
                    ),
                    Team(
                        id="team-org2",
                        org_id="org-2",
                        name="Default",
                        slug="default",
                        is_default=True,
                    ),
                    OrgMember(org_id="org-1", user_id="u-viewer", role="viewer"),
                    OrgMember(org_id="org-1", user_id="u-member", role="member"),
                    OrgMember(org_id="org-1", user_id="u-admin", role="admin"),
                    OrgMember(org_id="org-1", user_id="u-owner", role="owner"),
                    OrgMember(org_id="org-2", user_id="u-org2", role="owner"),
                    TeamMembership(team_id="team-1", user_id="u-viewer", role="viewer"),
                    TeamMembership(team_id="team-1", user_id="u-member", role="member"),
                    TeamMembership(team_id="team-1", user_id="u-admin", role="admin"),
                    TeamMembership(team_id="team-1", user_id="u-owner", role="owner"),
                    TeamMembership(team_id="team-2", user_id="u-admin", role="admin"),
                    TeamMembership(team_id="team-org2", user_id="u-org2", role="owner"),
                ]
            )
            await db.commit()

    asyncio.run(_seed())
    try:
        yield session_factory
    finally:
        asyncio.run(engine.dispose())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("principal", "project_id"),
    [
        ({"id": "u-owner"}, "unknown-project"),
        ({"id": "default", "is_legacy_shared_token": True}, "unknown-project"),
        ({"id": "u-owner"}, "p_org2"),  # cross-org -> 404
        ({"id": "u-member"}, "p_team2"),  # cross-team in same org -> 404
        ({"id": "u-owner", "scopes": []}, "p1"),  # empty scopes -> 404
        ({"id": "u-owner", "scopes": ["unrecognized:scope"]}, "p1"),
        ({"id": "u-owner", "org_id": "org-2", "scopes": ["api"]}, "p1"),
    ],
)
async def test_unknown_and_invisible_projects_return_404(
    authz_db: async_sessionmaker[AsyncSession],
    principal: dict[str, object],
    project_id: str,
) -> None:
    async with authz_db() as db:
        with pytest.raises(HTTPException) as exc:
            await project_authz.require_project_role(
                principal, project_id, "viewer", db
            )
        assert exc.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("principal", "min_role"),
    [
        ({"id": "u-viewer"}, "member"),
        ({"id": "u-viewer"}, "admin"),
        ({"id": "u-viewer"}, "owner"),
        ({"id": "u-member"}, "admin"),
        ({"id": "u-member"}, "owner"),
        ({"id": "u-admin"}, "owner"),
        ({"id": "u-owner", "scopes": ["mcp:read"]}, "member"),
        ({"id": "u-owner", "scopes": ["project:read"]}, "admin"),
        ({"id": "u-owner", "scopes": ["project:write"]}, "admin"),
        ({"id": "u-owner", "scopes": ["api"]}, "admin"),
        ({"id": "u-owner", "scopes": ["task:merge"]}, "owner"),
    ],
)
async def test_visible_project_with_low_role_or_scope_returns_403(
    authz_db: async_sessionmaker[AsyncSession],
    principal: dict[str, object],
    min_role: str,
) -> None:
    async with authz_db() as db:
        with pytest.raises(HTTPException) as exc:
            await project_authz.require_project_role(principal, "p1", min_role, db)
        assert exc.value.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user_id", "team_role"),
    [
        ("u-viewer", "viewer"),
        ("u-member", "member"),
        ("u-admin", "admin"),
        ("u-owner", "owner"),
    ],
)
@pytest.mark.parametrize(
    ("scopes", "ceiling"),
    [
        (None, "owner"),
        (["mcp:read"], "viewer"),
        (["*:read"], "viewer"),
        (["project:write"], "member"),
        (["task:write"], "member"),
        (["plan:write"], "member"),
        (["mcp:write"], "member"),
        (["api"], "member"),
        (["task:merge"], "admin"),
        (["project:admin"], "admin"),
        (["*:admin"], "admin"),
        (["admin"], "admin"),
    ],
)
async def test_team_grant_intersect_scope_ceiling_matrix(
    authz_db: async_sessionmaker[AsyncSession],
    user_id: str,
    team_role: str,
    scopes: list[str] | None,
    ceiling: str,
) -> None:
    principal: dict[str, object] = {"id": user_id}
    if scopes is not None:
        principal["scopes"] = scopes
    expected = min((team_role, ceiling), key=lambda r: ROLE_LEVELS[r])

    async with authz_db() as db:
        access = await project_authz.require_project_role(principal, "p1", expected, db)
        assert access.role == expected
        assert access.principal is principal

        higher_roles = [
            r for r, lvl in ROLE_LEVELS.items() if lvl > ROLE_LEVELS[expected]
        ]
        for higher in higher_roles:
            with pytest.raises(HTTPException) as exc:
                await project_authz.require_project_role(principal, "p1", higher, db)
            assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_cross_team_and_cross_org_service_key_denial(
    authz_db: async_sessionmaker[AsyncSession],
) -> None:
    service_merge = {
        "id": None,
        "org_id": "org-1",
        "scoped_service": True,
        "is_service": False,
        "scopes": ["task:merge"],
    }
    async with authz_db() as db:
        # Allowed on org-1 default team project up to admin ceiling.
        access = await project_authz.require_project_role(
            service_merge, "p1", "admin", db
        )
        assert access.role == "admin"

        # Owner requires > admin ceiling -> 403.
        with pytest.raises(HTTPException) as owner_exc:
            await project_authz.require_project_role(service_merge, "p1", "owner", db)
        assert owner_exc.value.status_code == 403

        # An org-scoped service key is limited to its default team.
        with pytest.raises(HTTPException) as cross_team:
            await project_authz.require_project_role(
                service_merge, "p_team2", "viewer", db
            )
        assert cross_team.value.status_code == 404

        # Other org -> 404.
        with pytest.raises(HTTPException) as cross_org:
            await project_authz.require_project_role(
                service_merge, "p_org2", "viewer", db
            )
        assert cross_org.value.status_code == 404

        req = SimpleNamespace(state=SimpleNamespace(user=service_merge))
        assert await project_authz.accessible_project_ids(req, db, "viewer") == {"p1"}


@pytest.mark.asyncio
async def test_legacy_shared_token_full_access_gate(
    authz_db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy_principal = {
        "id": "default",
        "role": "user",
        "is_service": False,
        "is_legacy_shared_token": True,
    }
    req = SimpleNamespace(state=SimpleNamespace(user=legacy_principal))

    async with authz_db() as db:
        monkeypatch.setattr(
            project_authz,
            "get_settings",
            lambda: SimpleNamespace(LEGACY_SHARED_TOKEN_FULL_ACCESS=True),
        )
        assert (
            await project_authz.require_project_role(
                legacy_principal, "p1", "owner", db
            )
        ).role == "owner"
        assert (
            await project_authz.require_project_role(
                legacy_principal, "p_team2", "owner", db
            )
        ).role == "owner"
        assert await project_authz.accessible_project_ids(req, db) == {
            "p1",
            "p_team2",
            "p_org2",
        }

        # Flip APP_LEGACY_SHARED_TOKEN_FULL_ACCESS=false: no bypass without a team grant.
        monkeypatch.setattr(
            project_authz,
            "get_settings",
            lambda: SimpleNamespace(LEGACY_SHARED_TOKEN_FULL_ACCESS=False),
        )
        with pytest.raises(HTTPException) as denied:
            await project_authz.require_project_role(
                legacy_principal, "p1", "viewer", db
            )
        assert denied.value.status_code == 404
        assert await project_authz.accessible_project_ids(req, db) == set()


# The eight routes whose guard is a dependency the walker cannot credit, so they
# are declared with guarded_by (#2183). Per route: caller, request, refusal
# status and the handler's first step, which a refused call must never reach.
# The GitHub routers also run project_github_token, so those requests pass it
# (own projectId) and only the route's guard can refuse them.
_REFUSALS = {
    "create-and-run": (
        "u-viewer",
        "POST",
        "/api/tasks/create-and-run?project_id=p1&title=t&description=d",
        {},
        403,
        (execution, "load_projects", Mock),
    ),
    "mcp-stdio create-and-run": (
        "u-viewer",
        "POST",
        "/api/mcp-stdio/tasks/create-and-run?project_id=p1&title=t&description=d",
        {},
        403,
        (execution, "create_and_run_task", AsyncMock),
    ),
    "open-in-ide": (
        "u-member",
        "POST",
        "/api/tasks/worktree/open-in-ide",
        {"worktreePath": "{p1}", "ide": "vscode"},
        403,
        (worktree_tools, "reject_custom_path", Mock),
    ),
    "open-in-terminal": (
        "u-member",
        "POST",
        "/api/tasks/worktree/open-in-terminal",
        {"worktreePath": "{p1}", "terminal": "system"},
        403,
        (worktree_tools, "reject_custom_path", Mock),
    ),
    "git init": (
        "u-viewer",
        "POST",
        "/api/git/init",
        {"path": "{p1}"},
        403,
        (git, "run_git_command", Mock),
    ),
    "github auto-detect": (
        "u-member",
        "GET",
        "/api/github/auto-detect?projectId=p1",
        None,
        403,
        (github.shutil, "which", Mock),
    ),
    "github persist-token": (
        "u-member",
        "POST",
        "/api/github/persist-token",
        {"projectId": "p1"},
        403,
        (github, "_persist_cli_token_to_project", AsyncMock),
    ),
    "github remote": (
        "u-member",
        "POST",
        "/api/github/remote",
        {"projectId": "p1", "projectPath": "{p_team2}", "repoFullName": "o/r"},
        404,
        (github, "_authorize_github_destination", AsyncMock),
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", _REFUSALS)
async def test_uncredited_route_refuses_caller(
    name: str,
    authz_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, method, url, body, status, (owner, attr, mock) = _REFUSALS[name]
    paths = {pid: str(tmp_path / pid) for pid in ("p1", "p_team2")}
    for path in paths.values():
        Path(path).mkdir()
    pid_for_path = {path: pid for pid, path in paths.items()}.get

    async def db():
        async with authz_db() as session:
            yield session

    for module in (git, github, project_github):
        monkeypatch.setattr(module, "get_db", db)
    for module in (git, github):
        monkeypatch.setattr(module, "browse_roots", lambda: [tmp_path.resolve()])
    for module in (git, worktree_tools):
        monkeypatch.setattr(module, "project_id_for_path", pid_for_path)
    monkeypatch.setattr("server.specpath.project_id_for_path", pid_for_path)
    monkeypatch.setattr(project_github, "load_projects", dict)

    async def authenticate(_header):
        return AuthenticatedKey(
            key_id="key",
            user_id=user,
            org_id="org-1",
            scopes=frozenset({"task:write"}),
        )

    monkeypatch.setattr(stdio_auth.mcp_remote_auth, "authenticate", authenticate)
    reached = mock(side_effect=HTTPException(418))
    monkeypatch.setattr(owner, attr, reached)

    app = FastAPI()
    app.include_router(execution.router, prefix="/api/tasks")
    app.include_router(worktree_tools.router, prefix="/api/tasks")
    app.include_router(git.router, prefix="/api/git")
    app.include_router(github.router, prefix="/api/github")
    app.include_router(router)
    app.dependency_overrides[get_db] = db

    @app.middleware("http")
    async def principal(request, call_next):
        request.state.user = {"id": user}
        return await call_next(request)

    if body is not None:
        body = {key: value.format(**paths) for key, value in body.items()}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.request(
            method, url, json=body, headers={"Authorization": "Bearer acw_test"}
        )

    assert response.status_code == status, response.text
    assert not reached.called
