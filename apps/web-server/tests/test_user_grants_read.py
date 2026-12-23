"""Tenant-scoped user grants read (#2315), against the real app."""

# ruff: noqa: S106, PLC0415 - fake credentials and lazy imports in test setup

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from server import project_registry, project_store
from server.config import get_settings
from server.database import engine as db_engine
from server.database.models import (
    ApiKey,
    AuditLog,
    Base,
    Organization,
    OrgMember,
    Team,
    TeamMembership,
    User,
)
from server.routes import project_authz
from server.routes.api_keys import _store_key_hash
from server.routes.auth_routes import create_access_token
from server.utils.roles import ROLE_LEVELS
from sqlalchemy import event, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

LEGACY = "legacy-shared-token"
USER_KEY = "acw_user_key_of_alice"
GRANTS = "/api/orgs/org-a/grants"
REGISTRY = "/api/orgs/org-a/registry"
NOT_FOUND = b'{"detail":"Not found"}'
EMPTY = {"org_id": "org-a", "org_admin": False, "projects": []}
ALICE = {"email": "Alice@x.test"}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """The real app on a per-test database with org and team memberships."""
    url = f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    engine = create_async_engine(url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    users = {}

    async def seed() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as s:
            for uid in ("alice", "mel", "vera", "bob", "inactive", "removed"):
                email = "Alice@x.test" if uid == "alice" else f"{uid}@x.test"
                users[uid] = User(
                    id=uid, email=email, password_hash="x", is_active=uid != "inactive"
                )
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
            s.add(OrgMember(org_id="org-a", user_id="vera", role="viewer"))
            s.add(OrgMember(org_id="org-a", user_id="inactive", role="member"))
            s.add(TeamMembership(team_id="team-x", user_id="alice", role="member"))
            s.add(TeamMembership(team_id="team-x", user_id="removed", role="viewer"))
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
            await s.commit()

    asyncio.run(seed())
    monkeypatch.setattr(db_engine, "async_session_factory", sessions)
    project_store.configure(url, create_schema=True, data_dir=tmp_path / "registry")
    settings = get_settings()
    monkeypatch.setattr(settings, "DISABLE_AUTH", False)
    monkeypatch.setattr(settings, "API_TOKEN", LEGACY)
    monkeypatch.setattr(settings, "LEGACY_SHARED_TOKEN_FULL_ACCESS", False)
    monkeypatch.delenv("AIFACTORY_MULTI_TENANT", raising=False)

    from server.main import create_app

    app = create_app()
    client = TestClient(app, raise_server_exceptions=False)

    def db(work: Callable[[Any], Any]) -> Any:
        async def go() -> Any:
            async with sessions() as s:
                result = await work(s)
                await s.commit()
                return result

        return asyncio.run(go())

    def mint(
        org: str = "org-a",
        who: str = "alice",
        *,
        tenant: str | None = None,
        **body: Any,
    ) -> Any:
        payload = {
            "name": "cfactory",
            "scopes": ["grants:read"],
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
        client=client,
        db=db,
        mint=mint,
        jwt=lambda who: _bearer(create_access_token(users[who])),
    )


def _projects(
    *,
    default_tenant: str | None = None,
    team_tenant: str | None = None,
    two_default: bool = True,
) -> None:
    def entry(name: str, **extra: Any) -> dict[str, Any]:
        return {"path": f"/srv/{name}", "name": name, "org_id": "org-a", **extra}

    projects = {
        "p-z": entry("aardvark", tenant_id=default_tenant),
        "p-team": entry("platform", team_id="team-x", tenant_id=team_tenant),
        "p-archived": entry("archived", tenant_id=default_tenant),
        "p-other": entry("other", org_id="org-b", tenant_id=default_tenant),
    }
    if two_default:
        projects["p-a"] = entry("zebra", tenant_id=default_tenant)
    project_registry.save_projects(projects)
    archived = project_registry.load_projects()["p-archived"]
    project_store.archive_project(
        "p-archived",
        scope=project_store.ProjectScope("org-a", archived["team_id"], default_tenant),
    )


@pytest.mark.parametrize(
    ("email", "org_admin", "roles"),
    [
        ("vera@x.test", False, [("p-a", "viewer"), ("p-z", "viewer")]),
        ("mel@x.test", False, [("p-a", "member"), ("p-z", "member")]),
        (
            "Alice@x.test",
            True,
            [("p-a", "admin"), ("p-team", "member"), ("p-z", "admin")],
        ),
    ],
)
def test_roles_follow_team_grants_and_are_sorted_by_project_id(
    world, email, org_admin, roles
):
    _projects()
    headers = _bearer(world.mint(scopes=["grants:read", "registry:read"])["key"])
    registry = world.client.get(REGISTRY, headers=headers)
    assert registry.status_code == 200
    assert [p["id"] for p in registry.json()["projects"]] == ["p-z", "p-team", "p-a"]
    response = world.client.post(GRANTS, headers=headers, json={"email": email})
    assert (response.status_code, response.json()) == (
        200,
        {
            "org_id": "org-a",
            "org_admin": org_admin,
            "projects": [
                {"id": project_id, "role": role} for project_id, role in roles
            ],
        },
    )


@pytest.mark.parametrize(
    "email",
    [
        "unknown@x.test",
        "alice@x.test",
        "inactive@x.test",
        "bob@x.test",
        "removed@x.test",
    ],
)
def test_ineligible_users_have_no_grants(world, email):
    _projects()
    headers = _bearer(world.mint()["key"])
    response = world.client.post(GRANTS, headers=headers, json={"email": email})
    assert (response.status_code, response.json()) == (200, EMPTY)


def test_the_gate_returns_the_same_404(world, monkeypatch):
    key = _bearer(world.mint()["key"])
    org_b = _bearer(world.mint(org="org-b", who="bob")["key"])
    registry_only = _bearer(world.mint(scopes=["registry:read"])["key"])

    for path, headers in (
        (GRANTS, registry_only),
        (GRANTS, world.jwt("alice")),
        (GRANTS, _bearer(USER_KEY)),
        (GRANTS, _bearer(LEGACY)),
        (GRANTS, org_b),
        ("/api/orgs/no-such-org/grants", key),
    ):
        response = world.client.post(path, headers=headers, json=ALICE)
        assert (response.status_code, response.content) == (404, NOT_FOUND)

    monkeypatch.setattr(get_settings(), "DISABLE_AUTH", True)
    response = world.client.post(GRANTS, json=ALICE)
    assert (response.status_code, response.content) == (404, NOT_FOUND)


@pytest.mark.parametrize(
    "body",
    [
        b'{"email":',
        b'{"email":"x"}',
        b'{"email":123}',
        b'{"email":"Alice@x.test","team":"team-x"}',
        b"{}",
        b"[]",
        json.dumps({"email": "x" * 321}).encode(),
    ],
)
def test_body_errors_are_fixed_and_only_returned_after_authorization(world, body):
    key = _bearer(world.mint()["key"])
    wrong_scope = _bearer(world.mint(scopes=["registry:read"])["key"])
    response = world.client.post(GRANTS, headers=key, content=body)
    assert (response.status_code, response.json()) == (
        422,
        {"detail": "Invalid request"},
    )
    response = world.client.post(GRANTS, headers=wrong_scope, content=body)
    assert (response.status_code, response.content) == (404, NOT_FOUND)


def test_tenant_comes_from_the_key_and_is_required_when_enabled(world, monkeypatch):
    untenanted = _bearer(world.mint()["key"])
    monkeypatch.setenv("AIFACTORY_MULTI_TENANT", "true")
    _projects(default_tenant="t1", team_tenant="t2", two_default=False)
    tenant_a = _bearer(world.mint(tenant="t1")["key"])
    tenant_b = _bearer(world.mint(tenant="t2")["key"])
    tenant_c = _bearer(world.mint(tenant="t3")["key"])

    for headers in (tenant_a, {**tenant_a, "X-Tenant-Id": "t2"}):
        response = world.client.post(GRANTS, headers=headers, json=ALICE)
        assert (response.status_code, response.json()) == (
            200,
            {**EMPTY, "org_admin": True, "projects": [{"id": "p-z", "role": "admin"}]},
        )
    response = world.client.post(
        GRANTS, headers={**tenant_b, "X-Tenant-Id": "t1"}, json=ALICE
    )
    assert (response.status_code, response.json()) == (
        200,
        {**EMPTY, "org_admin": True, "projects": [{"id": "p-team", "role": "member"}]},
    )
    response = world.client.post(
        GRANTS, headers={**tenant_b, "X-Tenant-Id": "t1"}, json={"email": "mel@x.test"}
    )
    assert (response.status_code, response.json()) == (200, EMPTY)
    response = world.client.post(
        GRANTS, headers={**tenant_c, "X-Tenant-Id": "t1"}, json=ALICE
    )
    assert (response.status_code, response.json()) == (
        200,
        {**EMPTY, "org_admin": True},
    )
    response = world.client.post(
        GRANTS, headers={**untenanted, "X-Tenant-Id": "t1"}, json=ALICE
    )
    assert (response.status_code, response.content) == (404, NOT_FOUND)


@pytest.mark.parametrize("scopes", [["grants:read"], ["grants:read", "registry:read"]])
def test_grants_keys_can_be_minted_listed_and_revoked(world, scopes):
    minted = world.mint(scopes=scopes)
    key = _bearer(minted["key"])
    admin = world.jwt("alice")
    url = "/api/orgs/org-a/service-keys"

    assert minted["scopes"] == scopes
    listed = world.client.get(url, headers=admin)
    assert listed.status_code == 200
    assert [(row["id"], row["scopes"]) for row in listed.json()] == [
        (minted["id"], scopes)
    ]
    assert world.client.post(GRANTS, headers=key, json=ALICE).status_code == 200
    response = world.client.get(REGISTRY, headers=key)
    if "registry:read" in scopes:
        assert response.status_code == 200
    else:
        assert (response.status_code, response.content) == (404, NOT_FOUND)
    revoked = world.client.delete(f"{url}/{minted['id']}", headers=admin)
    assert revoked.status_code == 204
    assert world.client.post(GRANTS, headers=key, json=ALICE).status_code == 401
    assert world.client.get(url, headers=admin).json() == []


def test_grants_audit_hashes_the_email_and_throttles_last_used(world):
    _projects()
    minted = world.mint()
    key = _bearer(minted["key"])

    def last_used() -> Any:
        return world.db(lambda s: s.get(ApiKey, minted["id"])).last_used_at

    assert last_used() is None
    assert world.client.post(GRANTS, headers=key, json=ALICE).status_code == 200
    first = last_used()
    assert first is not None
    assert world.client.post(GRANTS, headers=key, json=ALICE).status_code == 200
    assert last_used() == first
    world.db(
        lambda s: s.execute(
            update(ApiKey)
            .where(ApiKey.id == minted["id"])
            .values(last_used_at=first - timedelta(seconds=61))
        )
    )
    assert world.client.post(GRANTS, headers=key, json=ALICE).status_code == 200
    assert last_used() >= first

    wrong_scope = world.mint(scopes=["registry:read"])
    refused = world.client.post(GRANTS, headers=_bearer(wrong_scope["key"]), json=ALICE)
    assert (refused.status_code, refused.content) == (404, NOT_FOUND)
    assert (
        world.client.post(
            GRANTS, headers=key, json={**ALICE, "extra": True}
        ).status_code
        == 422
    )

    async def reads(s):
        rows = await s.scalars(select(AuditLog).where(AuditLog.action == "grants.read"))
        return [(row.org_id, row.resource_type, row.details_json) for row in rows]

    rows = world.db(reads)
    assert ALICE["email"].lower() not in str(rows).lower()
    outcomes = {"ok": 0, "denied": 0, "invalid_request": 0}
    for org, resource, details_json in rows:
        details = json.loads(details_json)
        outcomes[details["outcome"]] += 1
        assert resource == "organization"
        if details["outcome"] == "ok":
            assert org == "org-a"
            assert details == {
                "api_key_id": minted["id"],
                "project_count": 3,
                "org_admin": True,
                "subject": hashlib.sha256(b"alice@x.test").hexdigest()[:16],
                "outcome": "ok",
            }
        elif details["outcome"] == "denied":
            assert org is None
            assert details == {
                "api_key_id": wrong_scope["id"],
                "org_id": "org-a",
                "outcome": "denied",
            }
        else:
            assert org == "org-a"
            assert details == {
                "api_key_id": minted["id"],
                "project_count": 0,
                "org_admin": False,
                "outcome": "invalid_request",
            }
    assert outcomes == {"ok": 3, "denied": 1, "invalid_request": 1}


_GRANT_TABLES = ("FROM teams", "FROM team_memberships", "FROM org_members")


def _grant_reads(world: Any, count: int) -> int:
    """Grant-table statements the grants read runs for ``count`` projects."""
    project_registry.save_projects(
        {
            f"p-{i:02d}": {"path": f"/srv/p{i}", "name": f"p{i}", "org_id": "org-a"}
            for i in range(count)
        }
    )
    headers = _bearer(world.mint(name=f"count-{count}")["key"])
    # The world's own engine, not the global Engine class.
    engine = db_engine.async_session_factory.kw["bind"].sync_engine
    seen: list[str] = []

    def on_execute(
        _conn: Any,
        _cursor: Any,
        statement: str,
        _parameters: Any,
        _context: Any,
        _executemany: bool,
    ) -> None:
        if any(table in statement for table in _GRANT_TABLES):
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", on_execute)
    try:
        response = world.client.post(GRANTS, headers=headers, json=ALICE)
    finally:
        event.remove(engine, "before_cursor_execute", on_execute)
    assert response.status_code == 200, response.text
    assert len(response.json()["projects"]) == count
    return len(seen)


def test_grant_reads_do_not_grow_with_the_project_count(world: Any) -> None:
    few, many = _grant_reads(world, 2), _grant_reads(world, 8)
    assert few == many, f"{few} grant reads for 2 projects, {many} for 8"
    assert 0 < many <= 3  # 0 would mean the listener missed the engine


def test_the_grants_read_matches_the_single_project_grant(world: Any) -> None:
    _projects()

    async def join(s: Any) -> None:
        s.add(TeamMembership(team_id="team-x", user_id="vera", role="viewer"))
        # A default-team membership below the org role (alice is org admin).
        s.add(TeamMembership(team_id="team-org-a", user_id="alice", role="viewer"))

    world.db(join)
    expected: dict[str, list[dict[str, str]]] = {}
    for user, email in (
        ("alice", "Alice@x.test"),
        ("mel", "mel@x.test"),
        ("vera", "vera@x.test"),
    ):

        async def single(s: Any, user: str = user) -> list[dict[str, str]]:
            rows = []
            for project in await project_store.aregistry(
                "org-a", include_archived=False
            ):
                role, _ = await project_authz._team_grant(
                    {"id": user, "org_id": "org-a"},
                    {"org_id": "org-a", "team_id": project["team_id"]},
                    s,
                )
                if (
                    role is not None
                    and ROLE_LEVELS.get(role, -1) >= ROLE_LEVELS["viewer"]
                ):
                    rows.append({"id": project["id"], "role": role})
            return sorted(rows, key=lambda row: row["id"])

        expected[user] = world.db(single)
        headers = _bearer(world.mint(name=f"same-{user}")["key"])
        response = world.client.post(GRANTS, headers=headers, json={"email": email})
        assert response.status_code == 200, response.text
        assert response.json()["projects"] == expected[user], user
    # Not vacuous: the team row wins over alice's org role.
    assert {"id": "p-a", "role": "viewer"} in expected["alice"]
    assert expected["vera"]
