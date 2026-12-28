"""Deployment secrets, settings and host operations need a deployment admin.

Every handler is replaced by a stub before any request, so nothing installs,
probes or writes on the host, even where a route is left unguarded.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import inspect
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException, Response
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "web-server"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "backend"))

from server import project_registry
from server.config import get_settings
from server.crypto.kms import reset_backend_cache
from server.crypto.secret_field import (
    APP_SETTINGS_SECRET_KEYS,
    is_sealed,
    seal_fields,
)
from server.database.engine import get_db
from server.database.models import (
    ApiKey,
    Base,
    LLMEndpoint,
    Organization,
    OrgMember,
    User,
)
from server.main import create_app
from server.mcp_remote import auth as mcp_auth
from server.pty import access
from server.pty import manager as pty_manager
from server.rmux import bridge
from server.routes import (
    api_keys,
    files,
    gdpr,
    git,
    github,
    llm_endpoints,
    project_authz,
    project_github,
    projects,
    settings,
    terminal,
)
from server.routes.auth_routes import create_access_token
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

S = "/api/settings"
LISTED = [
    ("GET", f"{S}/token"),
    ("GET", f"{S}/api-profiles"),
    ("GET", f"{S}/claude-profiles"),
    ("GET", f"{S}/claude-profiles/best"),
    ("GET", f"{S}/local-llm/detect"),
    ("GET", f"{S}/ollama/models"),
    ("GET", f"{S}/openai-compat/models"),
    ("PUT", S),
    ("PUT", f"{S}/tab-state"),
    ("PUT", f"{S}/api-profiles/{{profile_id}}"),
    ("PATCH", f"{S}/auto-switch"),
    ("PATCH", f"{S}/source-env"),
    ("PATCH", f"{S}/claude-profiles/{{profile_id}}"),
    *(
        ("POST", f"{S}/{p}")
        for p in (
            "reset",
            "token/regenerate",
            "api-key",
            "retry-with-profile",
            "usage-update",
            "import-claude-credentials",
            "claude-profiles",
            "claude-profiles/active",
            "claude-profiles/{profile_id}/initialize",
            "claude-profiles/{profile_id}/start-oauth",
            "claude-profiles/{profile_id}/complete-oauth",
            "claude-profiles/{profile_id}/token",
            "api-profiles",
            "api-profiles/active",
            "api-profiles/test",
            "api-profiles/discover-models",
            "openai-compat/test",
            "ollama/models",
            "ollama/test",
            "ollama/pull",
            "cli-accounts/{cli}/import",
            "cli-accounts/{cli}/api-key",
            "cli-accounts/{cli}/start-login",
            "cli-accounts/{cli}/start-login-terminal",
            "cli-accounts/{cli}/install",
        )
    ),
    ("DELETE", f"{S}/claude-profiles/{{profile_id}}"),
    ("DELETE", f"{S}/api-profiles/{{profile_id}}"),
    ("DELETE", f"{S}/cli-accounts/{{cli}}"),
    ("GET", "/api/github/auto-detect"),
    ("GET", "/api/github/auth/check"),
    ("GET", "/api/github/user"),
    ("GET", "/api/github/orgs"),
    ("POST", "/api/github/persist-token"),
    ("POST", "/api/github/repos"),
    ("GET", f"{S}/cli-accounts/detect"),
    ("GET", f"{S}/cli-accounts/{{cli}}/status"),
    ("POST", "/api/terminals"),
    ("POST", "/api/github/auth/start"),
    ("POST", "/api/github/cli/install"),
    ("GET", "/api/ollama/status"),
    ("GET", "/api/ollama/installed"),
    ("GET", "/api/ollama/models"),
    ("GET", "/api/ollama/embedding-models"),
    ("POST", "/api/ollama/install"),
    ("POST", "/api/ollama/pull"),
    ("POST", "/api/claude-code/install"),
    ("POST", "/api/updates/source/download"),
    ("POST", "/api/llm-endpoints/test"),
    ("POST", "/api/llm-endpoints/{endpoint_id}/test"),
    ("POST", "/api/mcp/health"),
    ("POST", "/api/mcp/test-connection"),
    ("GET", "/api/logs/"),
    ("GET", "/api/logs/{log_type}"),
    ("GET", "/api/logs/{log_type}/raw"),
    ("GET", "/api/logs/{log_type}/download"),
    ("DELETE", "/api/logs/"),
    ("DELETE", "/api/logs/{log_type}"),
    ("GET", "/api/search"),
    ("GET", "/api/needs-you/count"),
    ("GET", "/api/github/token"),
    ("GET", "/api/github/models"),
    ("GET", "/api/settings/claude-credentials-exist"),
    ("GET", "/api/mcp/detect"),
    ("POST", "/api/projects/scan"),
    ("GET", "/api/github/repos"),
    ("GET", "/api/github/branches"),
    ("GET", "/api/github/auth/status"),
    ("POST", "/api/tasks/worktree/open-in-ide"),
    ("POST", "/api/tasks/worktree/open-in-terminal"),
    ("POST", "/api/terminals/restore"),
    ("POST", "/api/terminals/restore-date"),
    ("POST", "/api/terminals/{terminal_id}/invoke-claude"),
    ("POST", "/api/terminals/{terminal_id}/resume-claude"),
]
SHARED = "test-shared-token"


def _stub(endpoint):
    async def run_async(*args, **kwargs):
        return Response(status_code=418)

    def run_sync(*args, **kwargs):
        return Response(status_code=418)

    return run_async if inspect.iscoroutinefunction(endpoint) else run_sync


async def _allow_any(*args, **kwargs):
    return None


async def _allow():
    return None


@pytest.fixture
async def env(tmp_path, monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "DISABLE_AUTH", False)
    monkeypatch.setattr(cfg, "API_TOKEN", SHARED)
    monkeypatch.setattr(cfg, "LEGACY_SHARED_TOKEN_FULL_ACCESS", True)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'admin.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    users = {
        name: User(
            id=name,
            email=f"{name}@example.invalid",
            name=name,
            password_hash="x",
            role=role,
            is_active=name != "inactive",
        )
        for name, role in (
            ("plain", "user"),
            ("member", "member"),
            ("admin", "admin"),
            ("owner", "owner"),
            ("inactive", "admin"),
        )
    }
    async with Session() as db:
        db.add_all(users.values())
        # A self-registered user owns their own org; that must not be enough.
        db.add(Organization(id="o", name="Personal", slug="p", owner_id="plain"))
        db.add(OrgMember(org_id="o", user_id="plain", role="owner"))
        await db.commit()

    async def override():
        async with Session() as db:
            yield db

    app = create_app()
    app.dependency_overrides[get_db] = override
    # The GitHub router's own project check is not under test, and it calls
    # get_db past the override.
    app.dependency_overrides[project_github.project_github_token] = _allow
    tokens = {name: create_access_token(u) for name, u in users.items()}
    tokens["shared"] = SHARED
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:

        async def call(who, method, path, **kwargs):
            headers = kwargs.pop(
                "headers", {"Authorization": f"Bearer {tokens[who]}"} if who else {}
            )
            return await client.request(method, path, headers=headers, **kwargs)

        yield app, call
    await engine.dispose()


def _stub_all(app):
    routes = {}
    for route in app.routes:
        if isinstance(route, APIRoute):
            for method in route.methods:
                routes[(method, route.path)] = route
    for key in LISTED:
        routes[key].dependant.call = _stub(routes[key].endpoint)
    return routes


def _url(path):
    return path.replace("{", "").replace("}", "")


@pytest.mark.parametrize("method,path", LISTED, ids=lambda v: v)
async def test_listed_route(env, method, path):
    app, call = env
    _stub_all(app)
    for who in ("plain", "member", "inactive"):
        assert (await call(who, method, _url(path))).status_code == 403, who
    admins = ["admin", "owner"]
    for who in (*admins, "shared"):
        # 418 is the stub; 422 is the empty body, checked after the guard.
        assert (await call(who, method, _url(path))).status_code in (418, 422), who
    assert (await call(None, method, _url(path))).status_code == 401


async def test_every_settings_write_is_listed(env):
    app, _ = env
    writes = {
        (m, r.path)
        for r in app.routes
        if isinstance(r, APIRoute) and r.path.startswith(S)
        for m in r.methods - {"GET", "HEAD"}
    }
    assert writes - set(LISTED) == set()


async def test_shared_token_follows_the_full_access_flag(env, monkeypatch):
    app, call = env
    _stub_all(app)
    monkeypatch.setattr(get_settings(), "LEGACY_SHARED_TOKEN_FULL_ACCESS", False)
    assert (await call("shared", "GET", f"{S}/token")).status_code == 403


async def test_token_claim_alone_is_not_enough(env):
    app, call = env
    _stub_all(app)
    forged = create_access_token(User(id="plain", email="p@x.invalid", role="admin"))
    got = await call(None, "GET", f"{S}/token", cookies={"access_token": forged})
    assert got.status_code == 403


async def test_secrets_are_masked(env, monkeypatch):
    _, call = env
    declared = [n for n, f in settings.AppSettings.model_fields.items() if not f.repr]
    assert {"globalGoogleApiKey", "memoryAzureApiKey"} <= set(declared)
    fake = {n: f"fake-{n}-1234" for n in [*declared, "someNewApiKey"]}
    shown = {n: f"...{v[-4:]}" for n, v in fake.items()}
    stored = settings.AppSettings(**fake, featureModels={"a": "b"})
    monkeypatch.setattr(settings, "load_app_settings", lambda: stored)
    plain = (await call("plain", "GET", S)).json()
    assert [n for n in declared if plain[n] is not None] == []
    assert "fake-" not in str(plain)
    assert "featureModels" not in plain and "someNewApiKey" not in plain
    admin = (await call("admin", "GET", S)).json()
    secretish = [n for n in fake if n.endswith(("Key", "Token", "Secret"))]
    assert {n: admin[n] for n in secretish} == {n: shown[n] for n in secretish}
    token = (await call("admin", "GET", f"{S}/token")).json()["token"]
    assert token == "...oken"


async def test_auth_status_email_is_admin_only(env, monkeypatch, tmp_path):
    _, call = env
    profiles = tmp_path / "claude-profiles.json"
    profiles.write_text('{"profiles": [{"oauthToken": "x", "email": "h@x.invalid"}]}')
    monkeypatch.setattr("server.paths.get_data_file", lambda name: profiles)
    for who, email in (("plain", None), ("admin", "h@x.invalid")):
        got = await call(who, "GET", f"{S}/auth-status")
        assert got.json()["email"] == email, who


@pytest.mark.parametrize(
    "principal,allowed",
    [
        ({"id": "admin", "api_key_id": "k", "scopes": ["api", "admin"]}, True),
        ({"id": "admin", "api_key_id": "k", "scopes": ["admin"]}, True),
        ({"id": "admin", "api_key_id": "k", "scopes": ["api"]}, False),
        ({"id": "admin", "api_key_id": "k", "scopes": ["task:merge"]}, False),
        ({"id": "admin", "api_key_id": "k"}, False),
        ({"id": "member", "api_key_id": "k", "scopes": ["admin"]}, False),
        ({"id": "inactive", "api_key_id": "k", "scopes": ["admin"]}, False),
        ({"id": None, "api_key_id": "k", "scopes": ["admin"]}, False),
        ({"is_service": True, "scopes": ["*"]}, False),
    ],
)
async def test_api_key_needs_an_admin_owner_and_a_scope(env, principal, allowed):
    app, _ = env
    async for db in app.dependency_overrides[get_db]():
        assert await project_authz.is_deployment_admin(principal, db) is allowed


async def test_local_host_path_needs_admin(env, tmp_path):
    _, call = env
    body = {"path": str(tmp_path)}
    for method, url in (("POST", "/api/projects"), ("PUT", "/api/projects/p")):
        got = await call("plain", method, url, json=body)
        assert got.status_code == 403, method
        assert "Administrator role required" in got.text, method
    # A clone does not name a host path, so this guard lets it through.
    got = await call("plain", "POST", "/api/projects", json={"gitUrl": "nonsense"})
    assert got.status_code == 422


async def test_plain_project_admin_cannot_take_the_host_token(env, monkeypatch):
    _, call = env
    stored = []

    async def persist(project_id):
        stored.append(project_id)
        return True

    # Let `plain` pass every project check, so only the new guard can refuse.
    monkeypatch.setattr(github, "_persist_cli_token_to_project", persist)
    monkeypatch.setattr(github, "_authorize_github_project_id", _allow_any)
    for method, url, body in (
        ("POST", "/api/github/persist-token", {"projectId": "mine"}),
        ("GET", "/api/github/auto-detect?projectId=mine", None),
    ):
        got = await call("plain", method, url, json=body)
        assert got.status_code == 403, url
    assert stored == []


async def test_admin_still_needs_the_project_for_auto_detect(env):
    _, call = env
    got = await call("admin", "GET", "/api/github/auto-detect?projectId=nobodys")
    assert got.status_code in (403, 404)


async def test_local_setup_registration_stays_open(env, monkeypatch):
    _, call = env
    monkeypatch.setattr(get_settings(), "DISABLE_AUTH", True)
    body = {"email": "new@example.com", "name": "New", "password": "Fake-pass-123!"}
    got = await call(None, "POST", "/api/auth/register", json=body)
    assert got.status_code == 201


async def test_gdpr_erasure_is_self_or_admin(env, monkeypatch):
    _, call = env
    erased = []

    async def fake_erase(db, user_id):
        erased.append(user_id)
        return {"audit_rows_anonymized": 0}

    monkeypatch.setattr(gdpr, "erase_user", fake_erase)
    url = "/api/users/{}/gdpr-erasure".format
    assert (await call("plain", "POST", url("admin"))).status_code == 403
    assert erased == []
    assert (await call("plain", "POST", url("plain"))).status_code == 200
    assert (await call("admin", "POST", url("member"))).status_code == 200
    assert (await call("shared", "POST", url("member"))).status_code == 200
    # The token's principal is named "default": it must not load that user row.
    assert (await call("shared", "POST", url("default"))).status_code == 200
    assert erased == ["plain", "member", "member", "default"]


async def test_registration_needs_the_shared_token(env, monkeypatch):
    _, call = env
    body = {"email": "new@example.com", "name": "New", "password": "Fake-pass-123!"}
    for who in (None, "plain", "admin"):
        got = await call(who, "POST", "/api/auth/register", json=body)
        assert got.status_code == 403, who
    got = await call("shared", "POST", "/api/auth/register", json=body)
    assert got.status_code == 201
    monkeypatch.setattr(get_settings(), "LEGACY_SHARED_TOKEN_FULL_ACCESS", False)
    body["email"] = "other@example.com"
    got = await call("shared", "POST", "/api/auth/register", json=body)
    assert got.status_code == 403


async def test_shared_token_may_test_a_stored_endpoint(env, monkeypatch):
    app, call = env
    async for db in app.dependency_overrides[get_db]():
        db.add(
            LLMEndpoint(
                id="e",
                user_id="plain",
                label="e",
                base_url="http://llm.invalid",
                default_model="m",
            )
        )
        await db.commit()
    monkeypatch.setattr(llm_endpoints, "_probe_models", lambda *a: {"ok": True})
    got = await call("shared", "POST", "/api/llm-endpoints/e/test")
    assert got.status_code == 200
    got = await call("shared", "POST", "/api/llm-endpoints/none/test")
    assert got.status_code == 404
    # An administrator's own account still reaches only its own endpoints.
    assert (await call("admin", "POST", "/api/llm-endpoints/e/test")).status_code == 404


def _host_folders(app, monkeypatch, root):
    """Point the helpers that call ``get_db`` themselves at the test database."""
    for module in (github, git, project_github):
        monkeypatch.setattr(module, "get_db", app.dependency_overrides[get_db])
        monkeypatch.setattr(module, "browse_roots", lambda: [root])
    monkeypatch.setattr(files, "browse_roots", lambda: [root])


@pytest.mark.parametrize(
    "method,url,body",
    [
        ("POST", "/api/github/remote", {"projectPath": "DIR", "repoFullName": "a/b"}),
        ("GET", "/api/git/status?path=DIR", None),
        ("POST", "/api/git/init", {"path": "DIR"}),
        ("GET", "/api/files/list?path=DIR", None),
        ("GET", "/api/files/discover?base_path=DIR", None),
    ],
)
async def test_host_folder_outside_a_project_needs_admin(
    env, monkeypatch, tmp_path, method, url, body
):
    app, call = env
    _host_folders(app, monkeypatch, tmp_path)
    url = url.replace("DIR", str(tmp_path))
    body = body and {k: v.replace("DIR", str(tmp_path)) for k, v in body.items()}
    got = await call("plain", method, url, json=body)
    assert got.status_code == 403, got.text
    assert "Administrator role required" in got.text
    assert not (tmp_path / ".git").exists()


async def test_admin_may_list_a_host_folder(env, monkeypatch, tmp_path):
    app, call = env
    _host_folders(app, monkeypatch, tmp_path)
    for who in ("admin", "shared"):
        got = await call(who, "GET", f"/api/files/list?path={tmp_path}")
        assert got.status_code == 200, who


async def test_the_project_handler_itself_refuses_a_host_path(env, tmp_path):
    """The stdio-MCP proxy calls ``add_project`` directly, past route guards."""
    app, _ = env
    user = {"id": "plain", "api_key_id": "k", "scopes": ["project:write"]}
    request = SimpleNamespace(state=SimpleNamespace(user=user))
    async for db in app.dependency_overrides[get_db]():
        with pytest.raises(HTTPException) as refused:
            await projects.add_project(
                projects.ProjectCreate(path=str(tmp_path)), request=request, db=db
            )
        assert refused.value.detail == "Administrator role required"


async def test_driving_a_shell_needs_admin_on_every_check(env, monkeypatch):
    """REST and the terminal socket (also on its recheck) both ask ``may_use``."""
    app, _ = env
    sessions = app.dependency_overrides[get_db]

    async def held(*args, **kwargs):
        return True

    monkeypatch.setattr(
        access.engine,
        "async_session_factory",
        lambda: contextlib.asynccontextmanager(sessions)(),
    )
    monkeypatch.setattr(access, "project_ok", held)
    session = SimpleNamespace(owner_id="admin", project_id="p", tenant_id=None)
    user = {"id": "admin"}
    assert await access.may_use(user, session, "admin")
    async for db in sessions():
        (await db.get(User, "admin")).role = "user"
        await db.commit()
    assert not await access.may_use(user, session, "admin")
    assert await access.may_use(user, session, "viewer")


async def test_console_attach_needs_admin(env):
    app, _ = env
    console = FastAPI()
    console.include_router(bridge.router)
    console.dependency_overrides[get_db] = app.dependency_overrides[get_db]

    @console.middleware("http")
    async def as_plain(request, call_next):
        request.state.user = {"id": "plain"}
        return await call_next(request)

    path = next(r.path for r in bridge.router.routes if r.path.endswith("/attach"))
    async with AsyncClient(
        transport=ASGITransport(app=console), base_url="http://test"
    ) as client:
        got = await client.post(
            path.replace("{spec_id}", "s"), json={"connection_id": "c"}
        )
    assert got.status_code == 403, got.text


def _console(monkeypatch, role, authenticate, again=None):
    """The real socket with a fake console behind it: what reached the shell."""
    sent: list[str] = []
    state = SimpleNamespace(
        attached_connection_id=None,
        lock=asyncio.Lock(),
        session_name="s",
        spec_id="s",
        fifo_path=None,
    )

    async def send_keys(name, payload):
        sent.append(payload)

    async def viewer(*args, **kwargs):
        return "org"

    async def silent(path):
        await asyncio.Event().wait()
        yield b""

    class Rows:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, model, ident):
            return User(id=ident, role=role, is_active=ident != "default")

    monkeypatch.setattr(get_settings(), "DISABLE_AUTH", False)
    monkeypatch.setattr(bridge, "authenticate_websocket", authenticate)
    if again:
        monkeypatch.setattr(bridge, "_ws_acw_principal", again, raising=False)
    monkeypatch.setattr(bridge, "_authorize_console", viewer)
    monkeypatch.setattr(bridge, "_local_state", lambda spec_id: state)
    monkeypatch.setattr(bridge, "_read_fifo_chunks", silent)
    monkeypatch.setattr(bridge._db_engine, "async_session_factory", Rows)
    wrapper = SimpleNamespace(send_keys=send_keys)
    monkeypatch.setattr(
        bridge, "get_registry", lambda: SimpleNamespace(wrapper=wrapper)
    )
    console = FastAPI()
    console.include_router(bridge.router)
    path = next(r.path for r in bridge.router.routes if r.path.endswith("/ws"))
    with TestClient(console).websocket_connect(path.replace("{spec_id}", "s")) as ws:
        # Attached before the demotion: the socket still holds the attach.
        state.attached_connection_id = ws.receive_json()["connection_id"]
        ws.send_text("ls")
    return sent


@pytest.mark.parametrize("role,typed", [("admin", ["ls"]), ("user", [])])
def test_console_typing_is_checked_on_the_running_socket(monkeypatch, role, typed):
    async def authenticate(websocket):
        return {"id": "u"}

    assert _console(monkeypatch, role, authenticate) == typed


def test_project_responses_carry_no_saved_git_token(tmp_path):
    stored = {"path": str(tmp_path), "settings": {"gitToken": "fake", "model": "m"}}
    assert "gitToken" not in projects.project_to_response("p", stored)["settings"]


# -- API keys on real routes --------------------------------------------------

GUARDED = "/api/settings/token"


async def _api_key(app, monkeypatch, user, scopes):
    """A real ``acw_`` row, read by the real auth middleware."""
    monkeypatch.setattr(mcp_auth, "get_db", app.dependency_overrides[get_db])
    raw = f"acw_{user}-{scopes}"
    async for db in app.dependency_overrides[get_db]():
        member = select(OrgMember).where(OrgMember.user_id == user)
        if (await db.execute(member)).first() is None:
            db.add(OrgMember(org_id="o", user_id=user, role="member"))
        db.add(
            ApiKey(
                user_id=user,
                org_id="o",
                key_hash=api_keys._store_key_hash(raw),
                name=raw,
                scopes=scopes,
            )
        )
        await db.commit()
    return {"Authorization": f"Bearer {raw}"}


@pytest.mark.parametrize(
    "user,scopes,status",
    [
        ("admin", "api", 403),
        ("admin", "api,task:merge", 403),
        ("admin", "api,admin", 200),
        ("plain", "api,admin", 403),
    ],
)
async def test_api_key_on_a_real_route(env, monkeypatch, user, scopes, status):
    app, call = env
    headers = await _api_key(app, monkeypatch, user, scopes)
    got = await call(None, "GET", GUARDED, headers=headers)
    assert got.status_code == status, got.text


async def test_a_demoted_admins_key_is_refused(env, monkeypatch):
    app, call = env
    headers = await _api_key(app, monkeypatch, "admin", "api,admin")
    assert (await call(None, "GET", GUARDED, headers=headers)).status_code == 200
    async for db in app.dependency_overrides[get_db]():
        (await db.get(User, "admin")).role = "user"
        await db.commit()
    got = await call(None, "GET", GUARDED, headers=headers)
    assert got.status_code == 403, got.text


@pytest.mark.parametrize("scopes", [["api", "admin"], ["api,admin"], ["api, admin "]])
async def test_only_an_admin_mints_the_admin_scope(env, scopes):
    app, call = env
    async for db in app.dependency_overrides[get_db]():
        db.add(OrgMember(org_id="o", user_id="admin", role="member"))
        await db.commit()
    body = {"name": "k", "org_id": "o", "scopes": scopes}
    got = await call("plain", "POST", "/api/keys", json=body)
    assert got.status_code == 403, got.text
    assert "Administrator role required" in got.text
    got = await call("admin", "POST", "/api/keys", json=body)
    assert got.status_code == 201, got.text


# -- settings keys --------------------------------------------------------------


async def test_admin_sees_secret_names_masked_and_a_save_keeps_them(env):
    _, call = env
    real = {"globalOpenAIApiKey": "sk-fake-abcd", "someNewSecret": "fake-wxyz"}
    settings.save_app_settings(
        settings.AppSettings(**real, notifications={"x": "fake-hook"})
    )
    shown = (await call("admin", "GET", "/api/settings")).json()
    assert shown["globalOpenAIApiKey"] == "...abcd"
    assert shown["someNewSecret"] == "...wxyz"
    plain = (await call("plain", "GET", "/api/settings")).json()
    assert "someNewSecret" not in plain and "notifications" not in plain
    put = await call("admin", "PUT", "/api/settings", json=shown)
    assert put.status_code == 200, put.text
    assert put.json()["someNewSecret"] == "...wxyz"
    kept = settings.load_app_settings().model_dump()
    assert {name: kept[name] for name in real} == real
    await call("admin", "PUT", "/api/settings", json={"someNewSecret": "new-1234"})
    assert settings.load_app_settings().model_dump()["someNewSecret"] == "new-1234"


# -- administrators can use what is theirs --------------------------------------


@pytest.mark.parametrize("who,drives", [("admin", True), ("plain", False)])
async def test_admin_drives_a_terminal_without_a_project(env, monkeypatch, who, drives):
    app, _ = env
    sessions = app.dependency_overrides[get_db]
    monkeypatch.setattr(
        access.engine,
        "async_session_factory",
        lambda: contextlib.asynccontextmanager(sessions)(),
    )
    own = SimpleNamespace(owner_id=who, project_id=None, tenant_id=None)
    assert await access.may_use({"id": who}, own, "admin") is drives
    assert await access.may_use({"id": who}, own, "viewer")
    other = SimpleNamespace(owner_id="owner", project_id=None, tenant_id=None)
    assert not await access.may_use({"id": who}, other, "viewer")


async def test_cli_login_terminal_works_for_an_admin(env, monkeypatch):
    """Real handler and ``may_use``; only the terminal back end is fake."""
    from server.routes import cli_accounts  # noqa: PLC0415

    app, call = env
    sessions = app.dependency_overrides[get_db]
    monkeypatch.setattr(
        access.engine,
        "async_session_factory",
        lambda: contextlib.asynccontextmanager(sessions)(),
    )
    monkeypatch.setattr(cli_accounts, "_detect_cli_version", lambda cli: "1.0")
    made: dict[str, SimpleNamespace] = {}

    class FakeTerminals:
        def create_session(self, session_id=None, **kwargs):
            made["s"] = SimpleNamespace(
                id=session_id or "t",
                owner_id=kwargs.get("owner_id"),
                project_id=kwargs.get("project_id"),
                tenant_id=None,
                write=lambda data: None,
                start=lambda: True,
                to_dict=dict,
            )
            return made["s"]

        def get_session(self, session_id):
            return made.get("s")

        def __getattr__(self, name):
            return lambda *args, **kwargs: True

    monkeypatch.setattr(pty_manager, "get_pty_manager", FakeTerminals)
    path = "/api/settings/cli-accounts/codex/start-login-terminal"
    got = await call("admin", "POST", path, json={})
    assert got.status_code == 200, got.text
    assert made, got.text
    assert await access.may_use({"id": "admin"}, made["s"], "admin")


@pytest.mark.parametrize("who,status", [("admin", 200), ("plain", 403)])
async def test_github_routes_need_no_org_for_an_admin(env, monkeypatch, who, status):
    """The router's token dependency runs for real."""
    app, call = env
    sessions = app.dependency_overrides[get_db]
    monkeypatch.setattr(project_github, "get_db", sessions)
    del app.dependency_overrides[project_github.project_github_token]
    async for db in sessions():
        await db.execute(delete(OrgMember))
        await db.commit()
    route = next(
        r
        for r in app.routes
        if isinstance(r, APIRoute)
        and r.path == "/api/github/branches"
        and "GET" in r.methods
    )
    route.dependant.call = _stub(route.endpoint)
    got = await call(who, "GET", "/api/github/branches?repo=a/b")
    assert got.status_code == (418 if status == 200 else status), got.text


async def test_admins_key_opens_a_project_terminal(env, monkeypatch):
    app, _ = env
    sessions = app.dependency_overrides[get_db]
    monkeypatch.setattr(
        access.engine,
        "async_session_factory",
        lambda: contextlib.asynccontextmanager(sessions)(),
    )
    projects_now = {"p": {"path": "/nowhere", "org_id": "o"}}

    async def team_admin(*args, **kwargs):
        return "admin", None

    monkeypatch.setattr(project_authz, "_team_grant", team_admin)

    async def aload():
        return projects_now

    monkeypatch.setattr(project_registry, "load_projects", lambda: projects_now)
    monkeypatch.setattr(project_registry, "aload_projects", aload)
    session = SimpleNamespace(owner_id="admin", project_id="p", tenant_id=None)
    key = {"id": "admin", "api_key_id": "k", "scopes": ["api", "admin"]}
    assert await access.may_use(key, session, "admin")
    assert not await access.may_use({**key, "scopes": ["api"]}, session, "admin")


# -- A personal key without ``admin`` changes no account state ----------------

NEEDS_ADMIN_SCOPE = "This API key needs the admin scope"
ACCOUNT_CHANGES = [
    ("PUT", "/api/orgs/o"),
    ("DELETE", "/api/orgs/o"),
    ("POST", "/api/orgs/o/members/invite"),
    ("PUT", "/api/orgs/o/members/member"),
    ("DELETE", "/api/orgs/o/members/member"),
    ("DELETE", "/api/keys/k"),
    ("POST", "/api/git-credentials"),
    ("DELETE", "/api/git-credentials/x"),
    ("POST", "/api/llm-endpoints"),
    ("PUT", "/api/llm-endpoints/x"),
    ("DELETE", "/api/llm-endpoints/x"),
    ("POST", "/api/users/owner/gdpr-erasure"),
    ("DELETE", "/api/email/accounts/x"),
    ("POST", "/api/email/test/x"),
]


@pytest.mark.parametrize("method,path", ACCOUNT_CHANGES)
async def test_a_key_without_admin_changes_no_account(env, monkeypatch, method, path):
    app, call = env
    headers = await _api_key(app, monkeypatch, "owner", "api")
    got = await call(None, method, path, headers=headers, json={})
    assert got.status_code == 403, got.text
    assert got.json()["detail"] == NEEDS_ADMIN_SCOPE


async def test_no_key_creates_an_organisation(env, monkeypatch):
    """A key is bound to one org; a new one would be another org."""
    app, call = env
    body = {"name": "second"}
    for scopes in ("api", "api,admin"):
        headers = await _api_key(app, monkeypatch, "owner", scopes)
        got = await call(None, "POST", "/api/orgs", headers=headers, json=body)
        assert got.status_code == 403, got.text
    assert (await call("plain", "POST", "/api/orgs", json=body)).status_code == 201


@pytest.mark.parametrize(
    "who,scopes,status",
    [
        ("plain", "api", 403),
        ("plain", "api,admin", 201),
        ("plain", None, 201),
    ],
)
async def test_the_chain_from_a_low_key_to_org_administrator(
    env, monkeypatch, who, scopes, status
):
    """The key invites a second account as admin; that account then acts."""
    app, call = env
    kwargs = {"json": {"email": "member@example.com", "role": "admin"}}
    async for db in app.dependency_overrides[get_db]():
        (await db.get(User, "member")).email = "member@example.com"
        await db.commit()
    if scopes:
        kwargs["headers"] = await _api_key(app, monkeypatch, who, scopes)
    keys = "/api/orgs/o/service-keys"
    assert (await call("member", "GET", keys)).status_code == 403
    got = await call(who, "POST", "/api/orgs/o/members/invite", **kwargs)
    assert got.status_code == status, got.text
    after = await call("member", "GET", keys)
    assert after.status_code == (200 if status == 201 else 403), after.text


async def test_a_key_sees_and_revokes_only_its_own_org(env, monkeypatch):
    app, call = env
    async for db in app.dependency_overrides[get_db]():
        db.add(Organization(id="o2", name="Other", slug="o2", owner_id="plain"))
        db.add(OrgMember(org_id="o2", user_id="plain", role="owner"))
        db.add(ApiKey(id="far", user_id="plain", org_id="o2", key_hash="h", name="n"))
        await db.commit()
    for scopes in ("api", "api,admin"):
        headers = await _api_key(app, monkeypatch, "plain", scopes)
        orgs = await call(None, "GET", "/api/orgs", headers=headers)
        assert [o["id"] for o in orgs.json()] == ["o"], orgs.text
        keys = await call(None, "GET", "/api/keys", headers=headers)
        assert {k["org_id"] for k in keys.json()} == {"o"}, keys.text
    gone = await call(None, "DELETE", "/api/keys/far", headers=headers)
    assert gone.status_code == 404, gone.text
    other = await call(None, "PUT", "/api/orgs/o2", headers=headers, json={})
    assert other.status_code == 403, other.text
    both = await call("plain", "GET", "/api/orgs")
    assert {o["id"] for o in both.json()} == {"o", "o2"}


# -- Administrators on the real terminal and console handlers -----------------


def _use_env_db(app, monkeypatch):
    sessions = app.dependency_overrides[get_db]
    monkeypatch.setattr(
        access.engine,
        "async_session_factory",
        lambda: contextlib.asynccontextmanager(sessions)(),
    )


async def test_admin_creates_and_cleans_terminals_without_a_project(
    env, monkeypatch, tmp_path
):
    app, call = env
    _use_env_db(app, monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path))
    made = []

    class Fake:
        def get_session(self, ident):
            return None

        def cleanup_dead_sessions(self):
            return 0

        def __getattr__(self, name):
            def use(*args, **kwargs):
                made.append(name)
                raise RuntimeError("fake back end")

            return use

    monkeypatch.setattr(terminal, "get_pty_manager", lambda: Fake())
    with contextlib.suppress(RuntimeError):
        got = await call("admin", "POST", "/api/terminals", json={"cwd": str(tmp_path)})
        assert got.status_code not in (401, 403, 404), got.text
    assert made, "the handler never reached the terminal back end"
    cleaned = await call("admin", "POST", "/api/terminals/cleanup")
    assert cleaned.status_code == 200, cleaned.text
    cleared = await call("admin", "DELETE", "/api/terminals/sessions")
    assert cleared.status_code == 200, cleared.text


@pytest.mark.parametrize(
    "principal,allowed",
    [
        ({"id": "admin"}, True),
        ({"id": "default", "is_legacy_shared_token": True}, True),
        ({"id": "plain"}, False),
    ],
)
async def test_console_without_a_project_is_for_administrators(
    env, monkeypatch, principal, allowed
):
    app, _ = env
    _use_env_db(app, monkeypatch)
    state = SimpleNamespace(project_id=None, tenant_id=None)
    async for db in app.dependency_overrides[get_db]():
        try:
            await bridge._authorize_console(principal, state, db)
            got = True
        except HTTPException:
            got = False
        assert got is allowed


@pytest.mark.parametrize(
    "who,revoked,typed",
    [
        ("shared", False, ["ls"]),
        ("key", False, ["ls"]),
        ("key", True, []),
    ],
)
def test_console_socket_rechecks_the_token_and_the_key(
    monkeypatch, who, revoked, typed
):
    """The shared token may type; a key revoked while attached may not."""
    key = {"id": "u", "api_key_id": "k", "scopes": ["admin", "api"]}

    async def authenticate(websocket):
        return None if who == "shared" else dict(key)

    async def again(token, **kwargs):
        return None if revoked else dict(key)

    sent = _console(monkeypatch, "admin", authenticate, again)
    assert sent == typed


@pytest.fixture
def kms_key(monkeypatch):
    monkeypatch.setenv("KMS_FERNET_KEY", base64.urlsafe_b64encode(b"k" * 32).decode())
    reset_backend_cache()
    yield
    reset_backend_cache()


def test_every_saved_provider_key_is_sealed(kms_key):
    """With a KMS key set, no key the portal saves stays readable in the file."""
    names = [n for n in settings.AppSettings.model_fields if "ApiKey" in n]
    sealed = seal_fields(dict.fromkeys(names, "fake-value"), APP_SETTINGS_SECRET_KEYS)
    assert [n for n in names if not is_sealed(sealed[n])] == []


@pytest.mark.parametrize(
    ("user", "found"),
    [
        ({"id": "plain"}, True),
        ({"id": "member"}, False),
        (
            {"id": "plain", "api_key_id": "k", "org_id": "other", "scopes": ["api"]},
            False,
        ),
        ({"id": "admin"}, True),
        ({}, False),
    ],
)
async def test_a_clone_uses_only_a_credential_of_the_callers_orgs(
    env, kms_key, monkeypatch, user, found
):
    """Naming another organisation's credential must not lend its token."""
    from server.database import GitCredential, engine
    from server.routes.projects import _resolve_git_credential

    app, _ = env
    db_of = app.dependency_overrides[get_db]
    async for db in db_of():
        db.add(GitCredential(id="c", org_id="o", name="n", token="hidden"))
        await db.commit()
    monkeypatch.setattr(engine, "get_db", db_of)

    got = await _resolve_git_credential("c", user)

    assert got == (("oauth2", "hidden") if found else None)
