"""Project authorization follows the tenant on HTTP, MCP and WebSocket requests."""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import anyio
import httpx
import pytest
import server.auth as web_auth
import server.websockets.terminal as terminal_socket
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from mcp.types import LATEST_PROTOCOL_VERSION
from server import project_registry, tenancy
from server.config import get_settings
from server.database import engine
from server.database.models import (
    Base,
    Organization,
    OrgMember,
    Team,
    TeamMembership,
    User,
)
from server.main import create_app
from server.mcp_remote import auth, server, tools
from server.pty import access
from server.pty.manager import PTYManager
from server.pty.session import PTYSession
from server.routes import execution, project_authz, tasks, terminal
from server.services import agent_service, task_control
from server.websockets import event_bus, events, progress
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import WebSocketTestSession
from starlette.types import Message, Scope
from starlette.websockets import WebSocketDisconnect

PROJECT_A = "project-a"
PROJECT_B = "project-b"
TASK_A = f"{PROJECT_A}:001-task"
TASK_B = f"{PROJECT_B}:001-task"
PROJECT_URL = f"/api/projects/{PROJECT_A}"
MCP_STDIO = "/api/mcp-stdio"


def headers(tenant: str, bearer: str = "member") -> dict[str, str]:
    return {"X-Tenant-Id": tenant, "Authorization": f"Bearer {bearer}"}


def ping_events(socket: WebSocketTestSession) -> None:
    socket.send_text("ping")
    message = socket.receive_text()
    assert message == "pong"


@pytest.mark.usefixtures("tenant_app")
@pytest.mark.parametrize("multi_tenant", [True, False])
def test_event_socket_filters_project_events_by_handshake_tenant(
    monkeypatch: pytest.MonkeyPatch, multi_tenant: bool
) -> None:
    if not multi_tenant:
        monkeypatch.delenv("AIFACTORY_MULTI_TENANT")
    monkeypatch.setattr(event_bus, "_get_redis_publisher", lambda: None)
    app = FastAPI()
    app.add_middleware(tenancy.RequestTenantMiddleware)
    app.include_router(events.router)

    async def emit() -> None:
        token = tenancy._request_tenant.set("B" if multi_tenant else None)
        try:
            await events.broadcast_event("project", {"taskId": TASK_A})
            await events.send_to_user(
                "member", "notification", {"data": {"project_id": PROJECT_A}}
            )
            await events.send_to_user("member", "personal", {})
        finally:
            tenancy._request_tenant.reset(token)

    with (
        TestClient(app) as client,
        client.websocket_connect("/ws/events", headers=headers("A")) as member_a,
        client.websocket_connect("/ws/events", headers=headers("B")) as member_b,
        client.websocket_connect(
            "/ws/events", headers=headers("B", "legacy")
        ) as legacy,
    ):
        for socket in (member_a, member_b, legacy):
            ping_events(socket)
        portal = client.portal
        assert portal is not None
        portal.call(emit)
        for socket in (member_a,) if multi_tenant else (member_a, member_b, legacy):
            message = socket.receive_json()
            assert message == {"type": "project", "payload": {"taskId": TASK_A}}
        for socket in (member_a,) if multi_tenant else (member_a, member_b):
            message = socket.receive_json()
            assert message == {
                "type": "notification",
                "payload": {"data": {"project_id": PROJECT_A}},
            }
        for socket in (member_a, member_b):
            message = socket.receive_json()
            assert message == {"type": "personal", "payload": {}}
        ping_events(legacy)


@pytest.fixture
async def tenant_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[FastAPI]:
    from agents.questions import write_question  # noqa: PLC0415

    monkeypatch.setenv("AIFACTORY_MULTI_TENANT", "1")
    monkeypatch.setenv("AIFACTORY_MCP_REMOTE_ENABLED", "1")
    monkeypatch.setenv("APP_FILE_BROWSE_ROOTS", str(tmp_path))
    monkeypatch.setattr(get_settings(), "DISABLE_AUTH", False)
    monkeypatch.setattr(get_settings(), "LEGACY_SHARED_TOKEN_FULL_ACCESS", True)
    monkeypatch.setattr(
        web_auth, "_is_legacy_api_token", lambda candidate: candidate == "legacy"
    )
    monkeypatch.setattr(
        web_auth,
        "_try_decode_jwt",
        lambda candidate: {"sub": candidate} if candidate == "member" else None,
    )
    monkeypatch.setattr(tasks, "overlay_durable_status", AsyncMock())
    database = create_async_engine(
        os.environ["AIFACTORY_REGISTRY_URL"], poolclass=NullPool
    )
    sessions = async_sessionmaker(database, expire_on_commit=False)
    monkeypatch.setattr(engine, "async_session_factory", sessions)

    try:
        async with database.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add_all(
                User(id=uid, email=f"{uid}@example.test", password_hash="unused")  # noqa: S106 - non-credential fixture
                for uid in ("member", "org-only")
            )
            await db.flush()
            db.add(Organization(id="org", name="Org", slug="org", owner_id="member"))
            await db.flush()
            db.add(Team(id="team", org_id="org", name="Team", slug="team"))
            db.add_all(
                OrgMember(org_id="org", user_id=uid, role="admin")
                for uid in ("member", "org-only")
            )
            await db.flush()
            db.add(TeamMembership(team_id="team", user_id="member", role="admin"))
            await db.commit()

        projects = {}
        for project_id, tenant in ((PROJECT_A, "A"), (PROJECT_B, "B")):
            path = tmp_path / project_id
            spec = path / ".aifactory" / "specs" / "001-task"
            spec.mkdir(parents=True)
            (spec / "requirements.json").write_text(
                json.dumps({"title": tenant, "description": "Task"})
            )
            tenancy.stamp_spec_tenant(spec, tenant)
            task_control.write_control(
                spec, status="human_review", review_reason="needs_input"
            )
            write_question(
                spec,
                question=f"Question for {tenant}?",
                run_id="a" * 32,
                asked_by_model="test",
            )
            projects[project_id] = {
                "name": project_id,
                "org_id": "org",
                "team_id": "team",
                "tenant_id": tenant,
                "path": str(path),
            }
        await project_registry.asave_projects(projects)

        async def authenticate(header: str | None) -> auth.AuthenticatedKey:
            token = (header or "").removeprefix("Bearer ")
            return auth.AuthenticatedKey(
                token,
                frozenset({"mcp:read"}),
                token.removeprefix("acw_"),
                org_id="org",
                raw_token=token,
            )

        monkeypatch.setattr(auth, "authenticate", authenticate)
        monkeypatch.setattr(server, "authenticate", authenticate)
        service = SimpleNamespace(
            get_running_task_ids=lambda: [TASK_A, TASK_B],
            get_running_tasks=lambda: [TASK_A, TASK_B],
            is_running=lambda _task: True,
            register_progress_callback=lambda *_args: lambda: None,
        )
        monkeypatch.setattr(execution, "get_agent_service", lambda: service)
        monkeypatch.setattr(progress, "get_agent_service", lambda: service)
        monkeypatch.setattr(
            agent_service,
            "get_agent_service",
            lambda: SimpleNamespace(get_running_task_ids=list),
        )
        yield create_app()
    finally:
        await database.dispose()


@pytest.mark.parametrize("multi_tenant", [True, False])
async def test_project_routes(
    tenant_app: FastAPI, monkeypatch: pytest.MonkeyPatch, multi_tenant: bool
) -> None:
    if not multi_tenant:
        monkeypatch.delenv("AIFACTORY_MULTI_TENANT")
    service = SimpleNamespace(
        get_running_task_ids=list, admitted_task_ids=AsyncMock(return_value=set())
    )
    monkeypatch.setattr(
        "server.services.agent_service.get_agent_service", lambda: service
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=tenant_app), base_url="http://test"
    ) as client:
        original = await project_registry.aload_projects()
        denied_or_allowed = 404 if multi_tenant else 200
        for method, url, body in (
            ("GET", PROJECT_URL, None),
            ("POST", f"{PROJECT_URL}/changelog/done-tasks", {"tasks": []}),
            ("GET", f"/api/tasks/{TASK_A}", None),
            ("GET", f"/api/tasks?project_id={PROJECT_A}", None),
        ):
            seen = await client.request(method, url, headers=headers("B"), json=body)
            assert seen.status_code == denied_or_allowed, seen.text
            if multi_tenant:
                assert seen.json() == {"detail": "Project not found"}
            allowed = await client.request(method, url, headers=headers("A"), json=body)
            assert allowed.status_code == 200, allowed.text

        updated = await client.put(
            PROJECT_URL, headers=headers("B"), json={"name": "Updated by B"}
        )
        assert updated.status_code == denied_or_allowed, updated.text
        deleted = await client.delete(PROJECT_URL, headers=headers("B"))
        assert deleted.status_code == (404 if multi_tenant else 204), deleted.text
        projects = await project_registry.aload_projects()
        if multi_tenant:
            assert updated.json() == deleted.json() == {"detail": "Project not found"}
            assert projects == original
            updated = await client.put(
                PROJECT_URL, headers=headers("A"), json={"name": "Updated by A"}
            )
            assert updated.status_code == 200, updated.text
            assert updated.json()["name"] == "Updated by A"
            deleted = await client.delete(PROJECT_URL, headers=headers("A"))
            assert deleted.status_code == 204, deleted.text
            projects = await project_registry.aload_projects()
        assert PROJECT_A not in projects


@pytest.mark.parametrize("token", ["member", "legacy"])
async def test_accessible_project_ids(tenant_app: FastAPI, token: str) -> None:
    @tenant_app.get("/api/test-accessible-projects")
    async def visible(request: Request) -> list[str]:
        async with engine.async_session_factory() as db:
            return sorted(await project_authz.accessible_project_ids(request, db))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=tenant_app), base_url="http://test"
    ) as client:
        for tenant, expected in ((" A ", PROJECT_A), ("B", PROJECT_B)):
            response = await client.get(
                "/api/test-accessible-projects", headers=headers(tenant, token)
            )
            assert response.status_code == 200
            assert response.json() == [expected]


async def test_unstamped_project_for_headerless_request(
    tenant_app: FastAPI, tmp_path: Path
) -> None:
    path = tmp_path / "unstamped"
    path.mkdir()
    await project_registry.asave_projects(
        {"unstamped": {"org_id": "org", "team_id": "team", "path": str(path)}}
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=tenant_app), base_url="http://test"
    ) as client:
        allowed = await client.get(
            "/api/projects/unstamped", headers={"Authorization": "Bearer member"}
        )
        denied = await client.get("/api/projects/unstamped", headers=headers("A"))
    assert allowed.status_code == 200
    assert denied.status_code == 404


@pytest.mark.usefixtures("tenant_app")
async def test_require_project_role_context_default() -> None:
    async with engine.async_session_factory() as db:
        principal = {"id": "member"}
        assert tenancy.current_request_tenant() is None
        outside = await project_authz.require_project_role(principal, PROJECT_A, db=db)
        assert outside.project_id == PROJECT_A
        token = tenancy._request_tenant.set("B")
        try:
            with pytest.raises(HTTPException) as denied:
                await project_authz.require_project_role(principal, PROJECT_A, db=db)
            assert denied.value.status_code == 404
            explicit = await project_authz.require_project_role(
                principal, PROJECT_A, db=db, tenant="A"
            )
            assert explicit.project_id == PROJECT_A
        finally:
            tenancy._request_tenant.reset(token)


@pytest.mark.parametrize("multi_tenant", [True, False])
async def test_stdio_running_tasks_for_org_member(
    tenant_app: FastAPI, monkeypatch: pytest.MonkeyPatch, multi_tenant: bool
) -> None:
    if not multi_tenant:
        monkeypatch.delenv("AIFACTORY_MULTI_TENANT")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=tenant_app), base_url="http://test"
    ) as client:
        response = await client.get(
            f"{MCP_STDIO}/tasks/running", headers=headers("B", "acw_org-only")
        )
        assert response.status_code == 200, response.text
        expected = [] if multi_tenant else [TASK_A, TASK_B]
        assert response.json() == {"tasks": expected, "count": len(expected)}
        scoped = await client.get(
            f"{MCP_STDIO}/tasks/running", headers=headers("B", "acw_member")
        )
        assert scoped.status_code == 200, scoped.text
        expected = [TASK_B] if multi_tenant else [TASK_A, TASK_B]
        assert scoped.json() == {"tasks": expected, "count": len(expected)}


@pytest.fixture
def pty_manager(monkeypatch: pytest.MonkeyPatch) -> PTYManager:
    manager = PTYManager()
    monkeypatch.setattr(terminal, "get_pty_manager", lambda: manager)
    monkeypatch.setattr(terminal_socket, "get_pty_manager", lambda: manager)
    monkeypatch.setattr(manager, "_resolve_claude_token", lambda: (None, None, None))
    monkeypatch.setattr(PTYSession, "start", Mock())
    monkeypatch.setattr(PTYSession, "is_alive", lambda _self: True)
    monkeypatch.setattr(terminal_socket, "create_pty_reader", AsyncMock())
    return manager


def check_attachment(
    client: TestClient, session_id: str, handshake: dict[str, str], *, allowed: bool
) -> None:
    with client.websocket_connect(
        f"/ws/terminal/{session_id}", headers=handshake
    ) as socket:
        message = socket.receive_json()
        assert message["type"] == ("connected" if allowed else "error")
        if not allowed:
            with pytest.raises(WebSocketDisconnect) as denied:
                socket.receive_json()
            assert denied.value.code == 4404


@pytest.mark.parametrize("principal", ["member", "legacy", "service"])
@pytest.mark.parametrize("multi_tenant", [True, False])
def test_project_websockets(
    tenant_app: FastAPI,
    pty_manager: PTYManager,
    monkeypatch: pytest.MonkeyPatch,
    principal: str,
    multi_tenant: bool,
) -> None:
    monkeypatch.setattr(get_settings(), "DISABLE_AUTH", principal == "service")
    if not multi_tenant:
        monkeypatch.delenv("AIFACTORY_MULTI_TENANT")

    async def allow(_user):
        return True

    # Tenant rules are under test; the deployment-admin rule for shells is
    # covered by tests/test_deployment_admin_routes.py.
    monkeypatch.setattr(access, "_deployment_admin", allow)
    session = pty_manager.create_session(project_id=PROJECT_A, owner_id="member")
    client = TestClient(tenant_app)
    for tenant in ("A", "B"):
        handshake = headers(tenant, principal)
        allowed = tenant == "A" or not multi_tenant
        check_attachment(client, session.id, handshake, allowed=allowed)
        url = f"/ws/tasks/{TASK_A}/progress"
        if allowed:
            with client.websocket_connect(url, headers=handshake) as socket:
                message = socket.receive_json()
                assert message["task_id"] == TASK_A
        else:
            with (
                pytest.raises(WebSocketDisconnect) as denied,
                client.websocket_connect(url, headers=handshake),
            ):
                pytest.fail("Opened another tenant's task stream")
            assert denied.value.code == 4403
        with client.websocket_connect("/ws/progress", headers=handshake) as socket:
            message = socket.receive_json()
            expected = (
                [TASK_A if tenant == "A" else TASK_B]
                if multi_tenant
                else [TASK_A, TASK_B]
            )
            assert message["running_tasks"] == expected


@pytest.mark.parametrize("principal", ["legacy", "service"])
@pytest.mark.parametrize("multi_tenant", [True, False])
def test_projectless_terminal(  # noqa: PLR0913 - integration fixtures and compatibility matrix
    tenant_app: FastAPI,
    pty_manager: PTYManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    principal: str,
    multi_tenant: bool,
) -> None:
    monkeypatch.setattr(get_settings(), "DISABLE_AUTH", principal == "service")
    if not multi_tenant:
        monkeypatch.delenv("AIFACTORY_MULTI_TENANT")
    client = TestClient(tenant_app)
    response = client.post(
        "/api/terminals", json={"cwd": str(tmp_path)}, headers=headers("A", principal)
    )
    assert response.status_code == 201, response.text
    session_id = response.json()["id"]
    session = pty_manager.get_session(session_id)
    assert session is not None
    assert session.project_id is None
    assert session.tenant_id == ("A" if multi_tenant else None)
    check_attachment(client, session_id, headers("A", principal), allowed=True)
    check_attachment(
        client, session_id, headers("B", principal), allowed=not multi_tenant
    )


async def sse_data(events: anyio.abc.ObjectReceiveStream[bytes], event: bytes) -> bytes:
    with anyio.fail_after(5):
        async for body in events:
            for line in body.splitlines() if body.startswith(event) else []:
                if line.startswith(b"data: "):
                    return line.removeprefix(b"data: ")
    pytest.fail(f"SSE stream ended before {event!r}")


@pytest.mark.parametrize("multi_tenant", [True, False])
async def test_mcp_sse_and_loopback(
    tenant_app: FastAPI, monkeypatch: pytest.MonkeyPatch, multi_tenant: bool
) -> None:
    if not multi_tenant:
        monkeypatch.delenv("AIFACTORY_MULTI_TENANT")
    requests: list[tuple[str, str | None]] = []

    async def observe(request: httpx.Request) -> None:
        requests.append((request.url.path, request.headers.get("X-Tenant-Id")))

    def loopback(base_url: str, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=base_url,
            timeout=timeout,
            transport=httpx.ASGITransport(app=tenant_app),
            event_hooks={"request": [observe]},
        )

    monkeypatch.setattr(
        tools,
        "httpx",
        SimpleNamespace(AsyncClient=loopback, HTTPStatusError=httpx.HTTPStatusError),
    )
    dispatch = AsyncMock(wraps=tools.dispatch_tool_call)
    monkeypatch.setattr(server, "dispatch_tool_call", dispatch)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=tenant_app), base_url="http://test"
    ) as client:
        for tenant in ("A", "B"):
            dispatch.reset_mock()
            requests.clear()
            await check_mcp_session(
                tenant_app, client, tenant, multi_tenant, dispatch, requests
            )


async def check_mcp_session(  # noqa: PLR0913 - explicit integration fixtures and observations
    app: FastAPI,
    client: httpx.AsyncClient,
    tenant: str,
    multi_tenant: bool,
    dispatch: AsyncMock,
    requests: list[tuple[str, str | None]],
) -> None:
    disconnected = anyio.Event()
    outgoing, events = anyio.create_memory_object_stream[bytes](20)
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "scheme": "http",
        "method": "GET",
        "path": "/api/mcp-remote/sse",
        "query_string": b"",
        "headers": [
            (key.lower().encode(), value.encode())
            for key, value in headers(tenant, "acw_member").items()
        ],
    }

    async def receive() -> Message:
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if body := message.get("body"):
            await outgoing.send(body)

    async with outgoing, events, anyio.create_task_group() as group:
        group.start_soon(app, scope, receive, send)
        try:
            endpoint = (await sse_data(events, b"event: endpoint")).decode()

            async def post(
                message: dict[str, object], posting_tenant: str = tenant
            ) -> httpx.Response:
                return await client.post(
                    endpoint,
                    headers=headers(posting_tenant, "acw_member"),
                    json={"jsonrpc": "2.0", **message},
                )

            initialized = await post(
                {
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": LATEST_PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "tenant-test", "version": "1"},
                    },
                }
            )
            assert initialized.status_code == 202
            await sse_data(events, b"event: message")
            notified = await post({"method": "notifications/initialized"})
            assert notified.status_code == 202

            async def call(
                name: str, arguments: dict[str, str], message_id: int
            ) -> dict[str, Any]:
                accepted = await post(
                    {
                        "id": message_id,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments},
                    }
                )
                assert accepted.status_code == 202
                message = json.loads(await sse_data(events, b"event: message"))
                assert message["id"] == message_id
                result = message["result"]
                assert isinstance(result, dict)
                return result

            if tenant == "A" and multi_tenant:
                wrong_tenant = await post(
                    {
                        "id": 99,
                        "method": "tools/call",
                        "params": {
                            "name": "aifactory.list_tasks",
                            "arguments": {"project_id": PROJECT_A},
                        },
                    },
                    "B",
                )
                assert wrong_tenant.status_code == 403
                assert wrong_tenant.json() == {"detail": "MCP session access denied"}
                dispatch.assert_not_awaited()
                assert requests == []

            tasks_result = await call(
                "aifactory.list_tasks", {"project_id": PROJECT_A}, 2
            )
            tasks_text = tasks_result["content"][0]["text"]
            if multi_tenant and tenant == "B":
                assert tasks_result["isError"]
                assert "Project not found" in tasks_text
                assert requests == []
            else:
                assert [task["id"] for task in json.loads(tasks_text)] == [TASK_A]

            listed = await call("aifactory.list_projects", {}, 3)
            pending = await call("aifactory.questions_pending", {}, 4)
            visible_projects = (
                [PROJECT_A if tenant == "A" else PROJECT_B]
                if multi_tenant
                else [PROJECT_A, PROJECT_B]
            )
            visible_tasks = [f"{project}:001-task" for project in visible_projects]
            assert (
                sorted(
                    project["id"]
                    for project in json.loads(listed["content"][0]["text"])
                )
                == visible_projects
            )
            assert [
                question["task_id"]
                for question in json.loads(pending["content"][0]["text"])["questions"]
            ] == visible_tasks
            assert requests[-2:] == [
                (f"{MCP_STDIO}/projects", tenant if multi_tenant else None),
                (f"{MCP_STDIO}/questions/pending", tenant if multi_tenant else None),
            ]
            assert dispatch.await_count == 3
        finally:
            disconnected.set()
