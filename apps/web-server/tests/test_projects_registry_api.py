"""Registry API on the projects routes: slug, rename, by-slug, archive (#2157)."""
# mypy: ignore-errors

# ruff: noqa: S106, PLC0415 - fake /tmp paths, inline SQL and lazy imports in test setup

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import server.project_registry as reg
from fastapi import FastAPI
from fastapi.testclient import TestClient
from server import project_store
from server.database.models import Base, Organization, OrgMember, Team, User
from server.routes import projects as projects_mod
from server.routes.project_authz import require_admin_for_host_path
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest.fixture
def api(tmp_path, monkeypatch):
    """The projects router with a caller picked by ``X-Test-User`` (``svc`` = service principal)."""
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    project_store.configure(
        db_url, create_schema=True, data_dir=tmp_path / "registry-data"
    )
    engine = create_async_engine(db_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def _seed():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as s:
            for uid in ("alice", "bob"):
                s.add(User(id=uid, email=f"{uid}@x.test", password_hash="x"))
            await s.flush()
            s.add(Organization(id="org-a", name="a", slug="a", owner_id="alice"))
            s.add(Organization(id="org-b", name="b", slug="b", owner_id="bob"))
            await s.flush()
            s.add(
                Team(
                    id="team-a",
                    org_id="org-a",
                    name="Default",
                    slug="default",
                    is_default=True,
                )
            )
            s.add(
                Team(
                    id="team-b",
                    org_id="org-b",
                    name="Default",
                    slug="default",
                    is_default=True,
                )
            )
            s.add(OrgMember(org_id="org-a", user_id="alice", role="admin"))
            s.add(OrgMember(org_id="org-b", user_id="bob", role="admin"))
            await s.commit()

    asyncio.run(_seed())
    monkeypatch.setattr(projects_mod, "browse_roots", lambda: [tmp_path])
    monkeypatch.setattr("server.routes.project_authz._auth_disabled", lambda: False)

    app = FastAPI()

    @app.middleware("http")
    async def _who(request, call_next):
        who = request.headers.get("X-Test-User", "svc")
        request.state.user = (
            {
                "id": "default",
                "is_service": True,
                "is_legacy_shared_token": True,
            }
            if who == "svc"
            else (
                {
                    "id": None,
                    "org_id": "org-a",
                    "scoped_service": True,
                    "scopes": ["project:write"],
                }
                if who == "ownerless"
                else {"id": who}
            )
        )
        return await call_next(request)

    async def _db():
        async with sessions() as s:
            yield s

    app.dependency_overrides[projects_mod.get_db] = _db
    # Org scoping is under test here; who may name a host path is covered by
    # tests/test_deployment_admin_routes.py.
    app.dependency_overrides[require_admin_for_host_path] = lambda: None

    async def allow(*_a):
        return None

    # ``add_project`` asks inside the handler too.
    monkeypatch.setattr(projects_mod, "require_deployment_admin", allow)
    app.include_router(projects_mod.router, prefix="/api/projects")
    return TestClient(app), tmp_path


def _make(client, tmp_path, name, **extra):
    (tmp_path / name).mkdir(exist_ok=True)
    return client.post(
        "/api/projects", json={"path": str(tmp_path / name), "name": name, **extra}
    )


def test_default_location_is_only_exposed_within_browse_roots(api, monkeypatch):
    client, tmp = api
    monkeypatch.setattr(
        "server.services.project_workspace_service.workspace_root",
        lambda: tmp / "workspaces",
    )
    assert client.get("/api/projects/default-location").json() == {
        "path": str(tmp / "workspaces")
    }
    monkeypatch.setattr(
        "server.services.project_workspace_service.workspace_root",
        lambda: tmp.parent / "outside",
    )
    assert client.get("/api/projects/default-location").json() == {"path": None}


def test_default_location_handles_expanduser_runtime_error(api, monkeypatch):
    client, _ = api

    def broken_root():
        raise RuntimeError("home directory unavailable")

    monkeypatch.setattr(
        "server.services.project_workspace_service.workspace_root", broken_root
    )
    assert client.get("/api/projects/default-location").json() == {"path": None}


def test_create_returns_slug_and_writes_no_projects_json(api):
    client, tmp = api
    r = _make(client, tmp, "My App")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["slug"] == "my-app" and body["teamId"] and body["repoIdentity"] is None
    assert not (tmp / "registry-data" / "projects.json").exists()
    assert body["id"] in reg.load_projects()
    assert [p["slug"] for p in client.get("/api/projects").json()] == ["my-app"]


def test_nested_project_requires_member_of_enclosing_team(api):
    client, tmp = api
    parent = tmp / "parent"
    parent.mkdir()
    assert (
        client.post(
            "/api/projects",
            json={"path": str(parent)},
            headers={"X-Test-User": "alice"},
        ).status_code
        == 201
    )
    nested = parent / "package"
    assert (
        client.post(
            "/api/projects",
            json={"path": str(nested)},
            headers={"X-Test-User": "bob"},
        ).status_code
        == 404
    )
    assert not nested.exists()
    assert (
        client.post(
            "/api/projects",
            json={"path": str(nested)},
            headers={"X-Test-User": "alice"},
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/projects",
            json={"path": str(tmp)},
            headers={"X-Test-User": "bob"},
        ).status_code
        == 404
    )


def test_ownerless_org_key_creates_in_its_org(api):
    client, tmp = api
    response = client.post(
        "/api/projects",
        json={"path": str(tmp / "service-project")},
        headers={"X-Test-User": "ownerless"},
    )
    assert response.status_code == 201, response.text
    assert reg.load_projects()[response.json()["id"]]["org_id"] == "org-a"


def test_create_with_explicit_slug_conflict_and_invalid(api):
    client, tmp = api
    assert _make(client, tmp, "a1", slug="shared").status_code == 201
    assert _make(client, tmp, "a2", slug="shared").status_code == 409
    assert _make(client, tmp, "a3", slug="Not Valid").status_code == 400


def test_slug_only_put_renames_and_keeps_the_id(api):
    client, tmp = api
    pid = _make(client, tmp, "first").json()["id"]
    other = _make(client, tmp, "second").json()["id"]
    r = client.put(f"/api/projects/{pid}", json={"slug": "renamed"})
    assert (
        r.status_code == 200 and r.json()["slug"] == "renamed" and r.json()["id"] == pid
    )
    assert (
        client.put(f"/api/projects/{other}", json={"slug": "renamed"}).status_code
        == 409
    )
    assert (
        client.put(f"/api/projects/{pid}", json={"slug": "Bad_Slug"}).status_code == 400
    )
    empty = client.put(f"/api/projects/{pid}", json={})
    assert empty.status_code == 422


def test_by_slug_found_missing_and_ambiguous(api):
    client, tmp = api
    pid = _make(client, tmp, "findme").json()["id"]
    assert client.get("/api/projects/by-slug/findme").json()["id"] == pid
    assert client.get("/api/projects/by-slug/nope").status_code == 404
    # same slug in a second org -> ambiguous unless org_id given
    reg.save_projects(
        {
            "x": {
                "path": str(tmp / "x"),
                "name": "findme",
                "org_id": "org-b",
                "slug": "findme",
            }
        }
    )
    assert client.get("/api/projects/by-slug/findme").status_code == 409
    assert client.get("/api/projects/by-slug/findme?org_id=org-b").json()["id"] == "x"


def test_by_slug_respects_org_membership(api):
    client, tmp = api
    reg.save_projects(
        {
            "pa": {
                "path": str(tmp / "pa"),
                "name": "pa",
                "org_id": "org-a",
                "slug": "team-a",
            }
        }
    )
    ok = client.get("/api/projects/by-slug/team-a", headers={"X-Test-User": "alice"})
    assert ok.status_code == 200
    # bob is in another org: the slug is invisible to him, not a 403 leak
    assert (
        client.get(
            "/api/projects/by-slug/team-a", headers={"X-Test-User": "bob"}
        ).status_code
        == 404
    )


def test_a_slug_equal_to_a_subroute_segment_still_resolves(api):
    client, tmp = api
    pid = _make(client, tmp, "github").json()["id"]
    assert client.get("/api/projects/by-slug/github").json()["id"] == pid


def test_delete_archives_and_blocks_while_running(api, monkeypatch):
    client, tmp = api
    pid = _make(client, tmp, "doomed").json()["id"]
    running = [f"{pid}:001-x"]
    fake = SimpleNamespace(
        get_running_task_ids=lambda: running,
        admitted_task_ids=AsyncMock(return_value=set()),
    )
    monkeypatch.setattr("server.services.agent_service.get_agent_service", lambda: fake)
    blocked = client.delete(f"/api/projects/{pid}")
    assert blocked.status_code == 409
    assert pid in reg.load_projects()
    running.clear()
    archived = client.delete(f"/api/projects/{pid}")
    assert archived.status_code == 204
    assert pid not in reg.load_projects()
    assert client.get("/api/projects").json() == []
    assert client.get(f"/api/projects/{pid}").status_code == 404
    from server import project_store

    assert project_store.get_project(pid, include_archived=True)["slug"] == "doomed"
    # the slug stays reserved
    assert _make(client, tmp, "doomed").json()["slug"] == "doomed-2"


def test_by_slug_never_returns_stored_credentials(api):
    client, tmp = api
    pid = _make(client, tmp, "secretive").json()["id"]
    data = reg.load_projects()
    data[pid]["settings"] = {"githubToken": "ghp_x", "gitToken": "t", "model": "m"}
    reg.save_projects(data)
    body = client.get("/api/projects/by-slug/secretive").json()
    assert "githubToken" not in body["settings"] and "gitToken" not in body["settings"]
    assert body["settings"]["model"] == "m"
    assert "ghp_x" not in client.get("/api/projects/by-slug/secretive").text
