"""Service keys and the registry read (#2194), against the real app."""
# mypy: ignore-errors

# ruff: noqa: S105, S106, PLC0415 - fake credentials and lazy imports in test setup

from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from server import project_store
from server.config import get_settings
from server.database import engine as db_engine
from server.database.models import (
    ApiKey,
    AuditLog,
    Base,
    Organization,
    OrgMember,
    Team,
    User,
)
from server.mcp_remote import auth as key_auth
from server.routes import project_authz
from server.routes.api_keys import _store_key_hash
from server.routes.auth_routes import create_access_token
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

LEGACY = "legacy-shared-token"
USER_KEY = "acw_user_key_of_alice"
OWNERLESS_TOKEN = "acw_ownerless_api_key"
MANAGED_BY_USERS = "Service keys are managed by signed-in users only"
DEADLINE = 5  # seconds: a stream that opens for a refused key fails the test


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def within_deadline(call):
    """Run ``call`` with a deadline, so an open stream cannot hang the suite."""
    return ThreadPoolExecutor(1).submit(call).result(timeout=DEADLINE)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """The real app on a per-test database: org-a (alice admin, mel member), org-b (bob)."""
    url = f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    engine = create_async_engine(url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    users = {}

    async def seed():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as s:
            for uid in ("alice", "mel", "bob"):
                users[uid] = User(id=uid, email=f"{uid}@x.test", password_hash="x")
                s.add(users[uid])
            await s.flush()
            for org, owner in (("org-a", "alice"), ("org-b", "bob")):
                s.add(Organization(id=org, name=org, slug=org, owner_id=owner))
                await s.flush()
                s.add(
                    Team(
                        id=f"team-{org}",
                        org_id=org,
                        name="Default",
                        slug="default",
                        is_default=True,
                    )
                )
            s.add(Team(id="team-x", org_id="org-a", name="X", slug="x"))
            s.add(OrgMember(org_id="org-a", user_id="alice", role="admin"))
            s.add(OrgMember(org_id="org-a", user_id="mel", role="member"))
            s.add(OrgMember(org_id="org-b", user_id="bob", role="owner"))
            s.add(
                ApiKey(
                    id="user-key",
                    user_id="alice",
                    org_id="org-a",
                    key_hash=_store_key_hash(USER_KEY),
                    name="alice",
                    scopes="api",
                )
            )
            s.add(
                ApiKey(
                    id="ownerless-api",
                    user_id=None,
                    org_id="org-a",
                    key_hash=_store_key_hash(OWNERLESS_TOKEN),
                    name="legacy m2m",
                    scopes="api",
                )
            )
            await s.commit()

    asyncio.run(seed())
    monkeypatch.setattr(db_engine, "async_session_factory", sessions)
    project_store.configure(url, create_schema=True, data_dir=tmp_path / "registry")
    settings = get_settings()
    monkeypatch.setattr(settings, "DISABLE_AUTH", False)
    monkeypatch.setattr(settings, "API_TOKEN", LEGACY)
    monkeypatch.setattr(settings, "LEGACY_SHARED_TOKEN_FULL_ACCESS", False)
    monkeypatch.setenv("AIFACTORY_MCP_REMOTE_ENABLED", "true")
    monkeypatch.setenv("AIFACTORY_MCP_SECRET", "copilot-mcp-secret")

    from server.main import create_app

    app = create_app()
    client = TestClient(app, raise_server_exceptions=False)

    def db(work):
        async def go():
            async with sessions() as s:
                result = await work(s)
                await s.commit()
                return result

        return asyncio.run(go())

    def mint(org: str = "org-a", who: str = "alice", *, tenant=None, **body) -> dict:
        payload = {
            "name": "cfactory",
            "scopes": ["registry:read"],
            "expires_in_days": 30,
            **body,
        }
        headers = _bearer(create_access_token(users[who]))
        if tenant is not None:
            headers["X-Tenant-Id"] = tenant
        r = client.post(
            f"/api/orgs/{org}/service-keys",
            json=payload,
            headers=headers,
        )
        assert r.status_code == 201, r.text
        return r.json()

    return SimpleNamespace(
        app=app,
        client=client,
        db=db,
        mint=mint,
        jwt=lambda who: _bearer(create_access_token(users[who])),
    )


def _audit_actions(world, prefix: str) -> list[str]:
    async def work(s):
        rows = await s.execute(select(AuditLog.action).order_by(AuditLog.created_at))
        return [a for a in rows.scalars() if a.startswith(prefix)]

    return world.db(work)


# -- step 5: minting, listing, revoking ---------------------------------------


def test_minting_needs_an_org_admin_and_a_service_scope(world):
    url = "/api/orgs/org-a/service-keys"
    good = {"name": "cf", "scopes": ["registry:read"], "expires_in_days": 30}
    post = world.client.post

    assert post(url, json=good, headers=world.jwt("mel")).status_code == 403
    assert post(url, json=good, headers=world.jwt("bob")).status_code == 403
    for bad in (
        {**good, "scopes": ["api"]},
        {**good, "scopes": ["registry:read", "mcp:write"]},
        {**good, "scopes": []},
        {"name": "cf", "scopes": ["registry:read"]},  # an expiry is required
        {**good, "expires_in_days": 366},
        {**good, "user_id": "alice"},
    ):
        assert post(url, json=bad, headers=world.jwt("alice")).status_code == 422, bad

    minted = world.mint()
    assert minted["key"].startswith("acw_") and minted["scopes"] == ["registry:read"]
    assert minted["key_preview"] == minted["key"][:8] and minted["expires_at"]

    row = world.db(lambda s: s.get(ApiKey, minted["id"]))
    assert (row.user_id, row.created_by, row.org_id, row.tenant_id) == (
        None,
        "alice",
        "org-a",
        None,
    )
    assert minted["key"] not in row.key_hash and "key_hash" not in minted
    assert _audit_actions(world, "service_key.") == ["service_key.create"]


def test_an_api_key_cannot_manage_service_keys(world):
    minted = world.mint()
    url = "/api/orgs/org-a/service-keys"
    body = {"name": "cf", "scopes": ["registry:read"], "expires_in_days": 30}
    for key in (USER_KEY, OWNERLESS_TOKEN):
        for response in (
            world.client.post(url, json=body, headers=_bearer(key)),
            world.client.get(url, headers=_bearer(key)),
            world.client.delete(f"{url}/{minted['id']}", headers=_bearer(key)),
        ):
            assert response.status_code in (401, 403), response.text
    # the org admin's own user key passes the role check and is refused by name
    r = world.client.get(url, headers=_bearer(USER_KEY))
    assert (r.status_code, r.json()["detail"]) == (403, MANAGED_BY_USERS)
    assert world.db(lambda s: s.get(ApiKey, minted["id"])) is not None


def test_list_and_revoke_only_touch_service_keys(world):
    minted = world.mint()
    url = "/api/orgs/org-a/service-keys"
    admin = world.jwt("alice")

    listed = world.client.get(url, headers=admin).json()
    assert [k["id"] for k in listed] == [minted["id"]]
    assert set(listed[0]) == {
        "id",
        "name",
        "scopes",
        "key_preview",
        "created_by",
        "created_at",
        "expires_at",
        "last_used_at",
    }
    assert world.client.get(url, headers=world.jwt("mel")).status_code == 403
    assert (
        world.client.get("/api/orgs/org-b/service-keys", headers=admin).status_code
        == 403
    )

    # /api/keys shows a user their own keys, never a service key
    mine = world.client.get("/api/keys", headers=admin)
    assert mine.status_code == 200 and minted["id"] not in mine.text

    # an ownerless `api` key is not a service key: not listed, not revocable here
    for other in ("ownerless-api", "user-key", "nope"):
        refused = world.client.delete(f"{url}/{other}", headers=admin)
        assert refused.status_code == 404
    assert (
        world.client.get("/api/projects", headers=_bearer(OWNERLESS_TOKEN)).status_code
        == 200
    )

    registry = "/api/orgs/org-a/registry"
    assert world.client.get(registry, headers=_bearer(minted["key"])).status_code == 200
    revoked = world.client.delete(f"{url}/{minted['id']}", headers=admin)
    assert revoked.status_code == 204
    assert world.client.get(registry, headers=_bearer(minted["key"])).status_code == 401
    assert world.client.get(url, headers=admin).json() == []
    assert _audit_actions(world, "service_key.") == [
        "service_key.create",
        "service_key.revoke",
    ]


@pytest.mark.parametrize("header", [{}, {"X-Tenant-Id": " \t "}])
def test_mint_requires_a_tenant_when_enabled(world, monkeypatch, header):
    monkeypatch.setenv("AIFACTORY_MULTI_TENANT", "1")
    response = world.client.post(
        "/api/orgs/org-a/service-keys",
        json={"name": "tenant key", "scopes": ["registry:read"], "expires_in_days": 1},
        headers={**world.jwt("alice"), **header},
    )
    assert (response.status_code, response.json()) == (
        422,
        {"detail": "Tenant required"},
    )
    assert _audit_actions(world, "service_key.") == []


def test_service_key_management_is_tenant_scoped(world, monkeypatch):
    monkeypatch.setenv("AIFACTORY_MULTI_TENANT", "1")
    minted = world.mint(tenant=" t1 ")
    url = "/api/orgs/org-a/service-keys"
    tenant_a = {**world.jwt("alice"), "X-Tenant-Id": "t1"}
    tenant_b = {**world.jwt("alice"), "X-Tenant-Id": "t2"}

    assert [k["id"] for k in world.client.get(url, headers=tenant_a).json()] == [
        minted["id"]
    ]
    response = world.client.get(url, headers=tenant_b)
    assert (response.status_code, response.json()) == (200, [])
    response = world.client.delete(f"{url}/{minted['id']}", headers=tenant_b)
    assert (response.status_code, response.json()) == (
        404,
        {"detail": "Service key not found"},
    )
    assert world.db(lambda s: s.get(ApiKey, minted["id"])).tenant_id == "t1"


# -- step 5: what a service key cannot reach ----------------------------------


def test_only_the_rest_middleware_accepts_a_service_key(world):
    key = world.mint()["key"]

    async def check():
        with pytest.raises(key_auth.MCPAuthError, match="not valid for this endpoint"):
            await key_auth.authenticate(f"Bearer {key}")
        with pytest.raises(key_auth.MCPAuthError):
            await key_auth.authenticate_rest(f"Bearer {key}")
        allowed = await key_auth.authenticate_rest_or_service_key(f"Bearer {key}")
        assert allowed.is_service_key and allowed.user_id is None
        ownerless = await key_auth.authenticate(f"Bearer {OWNERLESS_TOKEN}")
        assert not ownerless.is_service_key

    asyncio.run(check())

    from server import auth

    assert asyncio.run(auth._ws_acw_principal(key)) is None


def test_remote_mcp_refuses_a_service_key_before_any_stream_opens(world):
    key = world.mint()["key"]
    r = within_deadline(
        lambda: world.client.get("/api/mcp-remote/sse", headers=_bearer(key))
    )
    assert r.status_code == 401, r.text


def test_the_middleware_limits_a_service_key_to_the_registry_read(world):
    key = _bearer(world.mint()["key"])
    for method, path in (
        ("GET", "/api/projects"),
        ("POST", "/api/orgs/org-a/registry"),
        ("GET", "/api/orgs/org-a/grants"),
        ("POST", "/api/orgs/org-a/grants/"),
        ("GET", "/api/orgs/org-a/registry/conflicts"),
        ("GET", "/api/orgs/org-a/registry/"),
        ("GET", "/api/orgs/org-a"),
        ("GET", "/api/keys"),
    ):
        r = world.client.request(method, path, headers=key)
        assert (r.status_code, r.json()) == (403, {"error": "Forbidden"}), path
    # user keys and ownerless `api` keys are not limited
    for other in (USER_KEY, OWNERLESS_TOKEN):
        assert (
            world.client.get("/api/projects", headers=_bearer(other)).status_code == 200
        )


def test_a_registry_scope_gives_no_project_role(world):
    project = {"org_id": "org-a", "team_id": None}

    def grant(scopes):
        principal = {
            "id": None,
            "org_id": "org-a",
            "scoped_service": True,
            "scopes": scopes,
        }
        return world.db(lambda s: project_authz._team_grant(principal, project, s))

    assert grant(["registry:read"]) == (None, "team-org-a")
    assert grant(["api"]) == ("admin", "team-org-a")


# -- step 6: the registry read -------------------------------------------------

NOT_FOUND = b'{"detail":"Not found"}'
REGISTRY = "/api/orgs/org-a/registry"


def _projects(**tenants) -> None:
    """Four projects in org-a (one in another team, one archived), one in org-b."""
    from server import project_registry

    def entry(name, org="org-a", **extra):
        return {
            "path": f"/srv/secret-path/{name}",
            "name": name,
            "org_id": org,
            "settings": {"githubToken": "ghp_secret"},
            **extra,
        }

    project_registry.save_projects(
        {
            "p-beta": entry(
                "beta",
                clonedFrom="https://github.com/Owner/Beta.git",
                clonedBranch="main",
                tenant_id=tenants.get("beta"),
            ),
            "p-alpha": entry("alpha", team_id="team-x", tenant_id=tenants.get("alpha")),
            "p-gone": entry("gone", clonedFrom="https://gitlab.com/g/sub/gone"),
            "p-other": entry(
                "other", org="org-b", clonedFrom="https://github.com/Owner/Beta"
            ),
        }
    )
    gone = project_registry.load_projects()["p-gone"]
    scope = project_store.ProjectScope(gone["org_id"], gone["team_id"], None)
    project_store.archive_project("p-gone", scope=scope)


def test_a_service_key_reads_the_registry_of_its_org(world):
    _projects()
    key = _bearer(world.mint()["key"])
    r = world.client.get(REGISTRY, headers=key)
    assert r.status_code == 200, r.text
    body = r.json()
    (repo,) = body["projects"][1]["repositories"]
    assert body == {
        "org_id": "org-a",
        "projects": [
            {
                "id": "p-alpha",
                "name": "alpha",
                "slug": "alpha",
                "team_id": "team-x",  # not the default team: still included
                "archived": False,
                "repositories": [],
            },
            {
                "id": "p-beta",
                "name": "beta",
                "slug": "beta",
                "team_id": "team-org-a",
                "archived": False,
                "repositories": [
                    {
                        "id": repo["id"],
                        "provider": "github",
                        "instance": "github.com",
                        "namespace": "Owner/Beta",
                        "default_branch": "main",
                        "role": "primary",
                        "primary": True,
                        "status": "ok",
                    }
                ],
            },
        ],
    }
    for leak in ("secret-path", "ghp_secret", "settings", "tenant_id", '"path"'):
        assert leak not in r.text

    everything = world.client.get(f"{REGISTRY}?include_archived=true", headers=key)
    assert [(p["slug"], p["archived"]) for p in everything.json()["projects"]] == [
        ("alpha", False),
        ("beta", False),
        ("gone", True),
    ]


def test_everyone_else_gets_the_same_404(world, monkeypatch):
    _projects()
    key_a = _bearer(world.mint()["key"])
    key_b = _bearer(world.mint(org="org-b", who="bob")["key"])
    settings = get_settings()

    def refused(path: str, headers: dict) -> None:
        r = world.client.get(path, headers=headers)
        assert (r.status_code, r.content) == (404, NOT_FOUND), (path, headers)

    refused(REGISTRY, world.jwt("alice"))  # an org admin
    # a malformed query is not validated before the caller is refused
    refused(f"{REGISTRY}?include_archived=invalid", world.jwt("alice"))
    refused("/api/orgs/org-b/registry", world.jwt("bob"))  # an org owner
    refused(REGISTRY, _bearer(USER_KEY))
    refused(REGISTRY, _bearer(OWNERLESS_TOKEN))
    refused(REGISTRY, _bearer(LEGACY))
    monkeypatch.setattr(settings, "LEGACY_SHARED_TOKEN_FULL_ACCESS", True)
    refused(REGISTRY, _bearer(LEGACY))
    refused(REGISTRY, key_b)  # a service key of another org
    refused("/api/orgs/no-such-org/registry", key_a)
    monkeypatch.setattr(settings, "DISABLE_AUTH", True)
    refused(REGISTRY, {})

    async def denied(s):
        rows = await s.execute(
            select(AuditLog).where(AuditLog.action == "registry.read")
        )
        return [(a.org_id, json.loads(a.details_json)) for a in rows.scalars()]

    # each refused API key left a row; org_id stays NULL (the org may not exist)
    rows = world.db(denied)
    assert {org for org, _ in rows} == {None}
    assert sorted(d["org_id"] for _, d in rows) == ["no-such-org"] + ["org-a"] * 3
    assert {d["outcome"] for _, d in rows} == {"denied"}


def test_the_tenant_comes_from_the_key_not_from_a_header(world, monkeypatch):
    monkeypatch.delenv("AIFACTORY_MULTI_TENANT", raising=False)
    untenanted = world.mint(tenant="t1")
    assert world.db(lambda s: s.get(ApiKey, untenanted["id"])).tenant_id is None
    monkeypatch.setenv("AIFACTORY_MULTI_TENANT", "true")
    _projects(beta="t1", alpha="t2")
    r = world.client.post(
        "/api/orgs/org-a/service-keys",
        json={"name": "t1", "scopes": ["registry:read"], "expires_in_days": 1},
        headers={**world.jwt("alice"), "X-Tenant-Id": "t1"},
    )
    key = _bearer(r.json()["key"])

    for headers in (
        key,
        {**key, "X-Tenant-Id": "t2"},
        {**key, "X-Tenant-Id": "default"},
    ):
        got = world.client.get(REGISTRY, headers=headers).json()["projects"]
        assert [p["slug"] for p in got] == ["beta"]
    # a key minted without a tenant reads nothing once tenants are on
    r = world.client.get(REGISTRY, headers=_bearer(untenanted["key"]))
    assert (r.status_code, r.content) == (404, NOT_FOUND)


def test_a_read_is_audited_and_stamps_last_used_once_a_minute(world):
    minted = world.mint()
    key = _bearer(minted["key"])

    def last_used():
        return world.db(lambda s: s.get(ApiKey, minted["id"])).last_used_at

    assert last_used() is None
    assert world.client.get(REGISTRY, headers=key).status_code == 200
    first = last_used()
    assert first is not None
    assert world.client.get(REGISTRY, headers=key).status_code == 200
    assert last_used() == first

    async def reads(s):
        rows = await s.execute(
            select(AuditLog).where(AuditLog.action == "registry.read")
        )
        return [(a.org_id, a.resource_type, a.details_json) for a in rows.scalars()]

    rows = world.db(reads)
    assert [(r[0], r[1]) for r in rows] == [("org-a", "organization")] * 2
    assert minted["id"] in rows[0][2] and '"outcome": "ok"' in rows[0][2]
    assert minted["key"] not in str(rows)


def test_the_conflict_report_needs_an_org_admin(world):
    _projects()
    from server import project_registry

    project_registry.save_projects(
        {
            "p-dup": {
                "path": "/srv/dup",
                "name": "dup",
                "org_id": "org-a",
                "clonedFrom": "git@github.com:owner/beta.git",
            }
        }
    )
    url = f"{REGISTRY}/conflicts"
    assert world.client.get(url, headers=world.jwt("mel")).status_code == 403
    assert world.client.get(url, headers=world.jwt("bob")).status_code == 403
    r = world.client.get(url, headers=world.jwt("alice"))
    assert r.status_code == 200, r.text
    assert [(c["project_id"], c["status"]) for c in r.json()] == [("p-dup", "conflict")]


def test_the_conflict_report_is_tenant_scoped(world, monkeypatch):
    from server import project_registry

    monkeypatch.setenv("AIFACTORY_MULTI_TENANT", "1")
    _projects(beta="t2")
    project_registry.save_projects(
        {
            "p-dup": {
                "path": "/srv/dup",
                "name": "dup",
                "org_id": "org-a",
                "tenant_id": "t1",
                "clonedFrom": "git@github.com:owner/beta.git",
            }
        }
    )
    url = f"{REGISTRY}/conflicts"
    tenant_a = {**world.jwt("alice"), "X-Tenant-Id": "t1"}
    tenant_b = {**world.jwt("alice"), "X-Tenant-Id": "t2"}

    response = world.client.get(url, headers=tenant_a)
    assert response.status_code == 200
    (conflict,) = response.json()
    assert (conflict["project_id"], conflict["status"]) == ("p-dup", "conflict")
    assert "tenant_id" not in conflict
    response = world.client.get(url, headers=tenant_b)
    assert (response.status_code, response.json()) == (200, [])


# -- step 7: a service key reaches only the read allowed by its scope ---------

# Routes that ask for no credential at all (auth.py PUBLIC_PATHS and
# PUBLIC_PREFIXES, and everything outside /api, which the middleware never
# authenticates). A service key adds nothing there, so the sweep skips them,
# each for the reason given. The MCP prefixes are public to the middleware
# too, but validate keys themselves: they stay in the sweep.
PUBLIC = {
    "/": "the SPA shell",
    "/metrics": "outside /api; Prometheus scrape",
    "/.well-known/agent-skills/index.json": "outside /api; public discovery document",
    "/api/health": "PUBLIC_PATHS",
    "/api/logs/frontend": "PUBLIC_PATHS: frontend error logs",
    "/api/intake/webhook/github": "PUBLIC_PATHS: HMAC webhook",
}
PUBLIC_PREFIXES = {
    "/api/auth/": "login, refresh and SSO callbacks: JWT or no credential, never a key",
    "/api/email/auth/": "OAuth callbacks",
}
PLACEHOLDER = "00000000-0000-0000-0000-000000000000"


@pytest.mark.parametrize(
    ("scope", "allowed_route"),
    [
        ("registry:read", ("GET", "/api/orgs/{org_id}/registry")),
        ("grants:read", ("POST", "/api/orgs/{org_id}/grants")),
    ],
)
def test_a_service_key_reaches_no_other_route(world, scope, allowed_route):
    import re

    from fastapi.routing import APIRoute
    from server import auth

    minted = world.mint(scopes=[scope])
    key = _bearer(minted["key"])
    routes = [r for r in world.app.routes if isinstance(r, APIRoute)]
    paths = {r.path for r in routes}
    # the sweep must not pass because the MCP surfaces were not mounted
    assert {"/api/mcp-remote/sse", "/api/mcp-remote/messages/"} <= paths
    assert any(p.startswith("/api/mcp-stdio/") for p in paths)
    assert "/mcp" in paths and set(PUBLIC) <= paths
    outside_api = {p for p in paths if not p.startswith("/api")}
    assert outside_api == {p for p in PUBLIC if not p.startswith("/api")} | {"/mcp"}

    reached = []
    for route in routes:
        if route.path in PUBLIC or route.path.startswith(tuple(PUBLIC_PREFIXES)):
            continue
        path = re.sub(
            r"\{[^}]+\}", PLACEHOLDER, route.path.replace("{org_id}", "org-a")
        )
        for method in sorted(route.methods):
            body = {"email": "alice@x.test"} if route.path.endswith("/grants") else {}
            r = within_deadline(
                lambda m=method, p=path, b=body: world.client.request(
                    m, p, headers=key, json=None if m == "GET" else b
                )
            )
            if r.status_code not in (401, 403, 404):
                reached.append((method, route.path, r.status_code))
    assert reached == [(*allowed_route, 200)]

    # The Copilot MCP app at /mcp checks only AIFACTORY_MCP_SECRET (set by the
    # fixture). With that variable unset, /mcp is open to callers with no
    # credential at all (existing dev mode); a service key adds nothing there
    # and #2194 does not change it.
    assert world.client.post("/mcp", headers=key, json={}).status_code == 401
    if scope == "registry:read":
        refused = world.client.post(
            "/api/orgs/org-a/grants", headers=key, json={"email": "alice@x.test"}
        )
    else:
        refused = world.client.get(REGISTRY, headers=key)
    assert (refused.status_code, refused.content) == (404, NOT_FOUND)
    assert asyncio.run(auth._ws_acw_principal(minted["key"])) is None
