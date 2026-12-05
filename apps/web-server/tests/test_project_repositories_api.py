"""Repository routes of a project (#2194)."""
# mypy: ignore-errors

# ruff: noqa: S106 - fake password hash in test setup

from __future__ import annotations

import pytest
from server import project_store
from server.database.models import OrgMember, User
from sqlalchemy import text
from test_projects_registry_api import api  # noqa: F401 - the shared fixture

R1 = "https://github.com/Owner/One.git"
R2 = "git@github.com:Owner/Two.git"
ALICE = {"X-Test-User": "alice"}  # admin of org-a
BOB = {"X-Test-User": "bob"}  # admin of org-b: cannot see org-a's projects
CAROL = {"X-Test-User": "carol"}  # viewer in org-a
TAKEN = "Repository already belongs to another project in this organization"


def _store(work):
    async def go():
        sessions = await project_store._get_sessions()
        async with sessions() as s, s.begin():
            return await work(s)

    return project_store._run(go())


def _project(client, tmp, name: str) -> str:
    (tmp / name).mkdir(exist_ok=True)
    r = client.post(
        "/api/projects", json={"path": str(tmp / name), "name": name}, headers=ALICE
    )
    assert r.status_code == 201, r.text
    assert r.json()["repositories"] == []
    return r.json()["id"]


def _audits() -> list[tuple]:
    async def work(s):
        rows = await s.execute(
            text("SELECT action, user_id, resource_id FROM audit_logs ORDER BY rowid")
        )
        return [tuple(r) for r in rows]

    return _store(work)


def test_repository_operations_errors_and_audit(api):  # noqa: F811, PLR0915
    client, tmp = api
    pid = _project(client, tmp, "app")
    base = f"/api/projects/{pid}/repositories"

    r = client.post(
        base, json={"url": R1, "role": "docs", "default_branch": "main"}, headers=ALICE
    )
    assert r.status_code == 201, r.text
    one = r.json()
    assert one == {
        "id": one["id"],
        "provider": "github",
        "instance": "github.com",
        "namespace": "Owner/One",
        "defaultBranch": "main",
        "role": "primary",  # the first repo is the primary whatever was sent
        "primary": True,
        "status": "ok",
    }
    project = client.get(f"/api/projects/{pid}", headers=ALICE).json()
    assert project["repositories"] == [one]
    assert project["repoIdentity"] == "github.com/owner/one"

    two = client.post(base, json={"url": R2}, headers=ALICE).json()
    assert (two["role"], two["primary"]) == ("service", False)
    assert client.get(base, headers=ALICE).json() == [one, two]

    again = client.post(base, json={"url": R2}, headers=ALICE)
    assert (again.status_code, again.json()["detail"]) == (
        409,
        "Repository is already in this project",
    )
    for bad in (
        {"url": "not a repository"},
        {"url": "https://user:secret@github.com/o/r"},
    ):
        r = client.post(base, json=bad, headers=ALICE)
        assert (r.status_code, r.json()["detail"]) == (
            422,
            "Unrecognized repository URL",
        )
    for invalid in (
        {"url": R1, "role": "primary"},
        {"url": R1, "token": "x"},
        {"url": R1, "provider": "bitbucket"},
    ):
        assert client.post(base, json=invalid, headers=ALICE).status_code == 422

    r = client.patch(f"{base}/{two['id']}", json={"role": "lib"}, headers=ALICE)
    assert (r.status_code, r.json()["role"]) == (200, "lib")
    r = client.patch(f"{base}/{one['id']}", json={"role": "lib"}, headers=ALICE)
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "Promote another repository first",
    )

    # `{repo_id}:primary` is one path segment and reaches its own handler
    r = client.post(f"{base}/{two['id']}:primary", headers=ALICE)
    assert (r.status_code, r.json()["primary"]) == (200, True)
    r = client.post(f"{base}/abc:primary", headers=ALICE)
    assert (r.status_code, r.json()["detail"]) == (404, "Repository not found")
    assert (
        client.get(f"/api/projects/{pid}", headers=ALICE).json()["repoIdentity"]
        == "github.com/owner/two"
    )

    assert client.delete(f"{base}/{two['id']}", headers=ALICE).status_code == 409
    assert client.delete(f"{base}/{one['id']}", headers=ALICE).status_code == 204
    assert client.delete(f"{base}/{one['id']}", headers=ALICE).status_code == 404

    # another project of the org: the repo is taken, and its ids are not ours
    other = _project(client, tmp, "other")
    r = client.post(
        f"/api/projects/{other}/repositories", json={"url": R2}, headers=ALICE
    )
    assert (r.status_code, r.json()["detail"]) == (409, TAKEN)
    for method, path in (
        ("patch", f"/api/projects/{other}/repositories/{two['id']}"),
        ("delete", f"/api/projects/{other}/repositories/{two['id']}"),
        ("post", f"/api/projects/{other}/repositories/{two['id']}:primary"),
    ):
        r = client.request(method, path, json={}, headers=ALICE)
        assert (r.status_code, r.json()["detail"]) == (404, "Repository not found")

    assert _audits() == [
        ("project_repo.add", "alice", one["id"]),
        ("project_repo.add", "alice", two["id"]),
        ("project_repo.update", "alice", two["id"]),
        ("project_repo.primary", "alice", two["id"]),
        ("project_repo.remove", "alice", one["id"]),
    ]


def test_create_with_a_taken_repository_is_refused_before_the_clone(api):  # noqa: F811
    client, tmp = api
    pid = _project(client, tmp, "app")
    client.post(f"/api/projects/{pid}/repositories", json={"url": R1}, headers=ALICE)
    r = client.post("/api/projects", json={"gitUrl": R1}, headers=ALICE)
    assert (r.status_code, r.json()["detail"]) == (409, TAKEN)
    assert [p["id"] for p in client.get("/api/projects", headers=ALICE).json()] == [pid]


@pytest.mark.parametrize(
    ("method", "suffix"),
    [
        ("get", ""),
        ("post", ""),
        ("patch", "/{repo}"),
        ("post", "/{repo}:primary"),
        ("delete", "/{repo}"),
    ],
)
def test_authorization_is_the_same_404_and_writes_need_admin(api, method, suffix):  # noqa: F811
    client, tmp = api

    async def seed(s):
        s.add(User(id="carol", email="carol@x.test", password_hash="x"))
        await s.flush()
        s.add(OrgMember(org_id="org-a", user_id="carol", role="viewer"))

    _store(seed)
    pid = _project(client, tmp, "app")
    repo = client.post(
        f"/api/projects/{pid}/repositories", json={"url": R1}, headers=ALICE
    ).json()["id"]
    body = {"url": R2} if suffix == "" else {}

    def call(project: str, headers: dict):
        path = f"/api/projects/{project}/repositories" + suffix.format(repo=repo)
        return client.request(method, path, json=body, headers=headers)

    unknown, invisible = call("no-such-project", BOB), call(pid, BOB)
    assert unknown.status_code == invisible.status_code == 404
    assert unknown.content == invisible.content

    viewer = call(pid, CAROL)
    assert viewer.status_code == (200 if method == "get" else 403), viewer.text
    assert len(_audits()) == 1  # only alice's add: a refused call changes nothing


def test_a_project_moved_to_another_org_after_the_access_check_is_not_shown(
    api,  # noqa: F811
    monkeypatch,
):
    """An overwrite import can move a project between authorization and the read."""
    from server.routes import projects as projects_mod

    client, tmp = api
    pid = _project(client, tmp, "app")
    client.post(f"/api/projects/{pid}/repositories", json={"url": R1}, headers=ALICE)
    real = projects_mod.load_projects

    def moved():
        projects = real()
        projects[pid]["org_id"] = "org-b"
        return projects

    monkeypatch.setattr(projects_mod, "load_projects", moved)
    for call in (
        client.get(f"/api/projects/{pid}", headers=ALICE),
        client.put(f"/api/projects/{pid}", json={"name": "x"}, headers=ALICE),
    ):
        assert (call.status_code, call.json()["detail"]) == (404, "Project not found")
