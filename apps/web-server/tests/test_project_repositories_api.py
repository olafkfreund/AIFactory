"""Repository routes of a project (#2194)."""
# mypy: ignore-errors

# ruff: noqa: S106 - fake password hash in test setup

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from server import project_store
from server.database.models import OrgMember, Project, Team, User
from server.routes import projects as projects_mod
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


def _project(client, tmp, name: str, *, headers=ALICE) -> str:
    (tmp / name).mkdir(exist_ok=True)
    r = client.post(
        "/api/projects", json={"path": str(tmp / name), "name": name}, headers=headers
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


def _repo_rows(project_id: str) -> list[tuple]:
    async def work(s):
        rows = await s.execute(
            text(
                "SELECT * FROM project_repositories WHERE project_id = :pid ORDER BY id"
            ),
            {"pid": project_id},
        )
        return [tuple(r) for r in rows]

    return _store(work)


def _scope(project) -> project_store.ProjectScope:
    return project_store.ProjectScope(
        project["org_id"], project["team_id"], project.get("tenant_id")
    )


def _move_team(pid):
    async def work(s):
        s.add(Team(id="team-other", org_id="org-a", name="Other", slug="other"))
        await s.flush()
        row = await s.get(Project, pid)
        row.team_id = "team-other"

    _store(work)


def test_repository_operations_errors_and_audit(api):  # noqa: F811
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

    statuses = [
        client.delete(f"{base}/{repo['id']}", headers=ALICE).status_code
        for repo in (two, one, one)
    ]
    # the primary while another repo exists; a plain repo; one already gone
    assert statuses == [409, 204, 404]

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


def test_url_forms_of_one_repository_are_one_claim(api) -> None:  # noqa: F811
    """A browser URL is the repository it shows; Azure's clone URL is accepted (#2332)."""
    client, tmp = api
    a, b = _project(client, tmp, "a"), _project(client, tmp, "b")
    r = client.post(
        f"/api/projects/{a}/repositories",
        json={"url": "https://github.com/Owner/One"},
        headers=ALICE,
    )
    assert r.status_code == 201, r.text
    r = client.post(
        f"/api/projects/{b}/repositories",
        json={"url": "https://github.com/Owner/One/tree/main"},
        headers=ALICE,
    )
    assert (r.status_code, r.json()["detail"]) == (409, TAKEN)
    r = client.post(
        f"/api/projects/{b}/repositories",
        json={"url": "https://org@dev.azure.com/org/proj/_git/repo"},
        headers=ALICE,
    )
    assert (r.status_code, r.json()["namespace"]) == (201, "org/proj/repo")


def test_create_with_a_taken_repository_is_refused_before_the_clone(api):  # noqa: F811
    client, tmp = api
    pid = _project(client, tmp, "app")
    client.post(f"/api/projects/{pid}/repositories", json={"url": R1}, headers=ALICE)
    r = client.post("/api/projects", json={"gitUrl": R1}, headers=ALICE)
    assert (r.status_code, r.json()["detail"]) == (409, TAKEN)
    assert [p["id"] for p in client.get("/api/projects", headers=ALICE).json()] == [pid]


@pytest.mark.parametrize("multi_tenant", [False, True])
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
def test_authorization_is_the_same_404_and_writes_need_admin(
    api,  # noqa: F811
    method,
    suffix,
    multi_tenant,
    monkeypatch,
):
    client, tmp = api
    monkeypatch.setenv("AIFACTORY_MULTI_TENANT", "1")
    tenant_a = {"X-Tenant-Id": "tenant-a"}
    tenant_b = {"X-Tenant-Id": "tenant-b"}

    async def seed(s):
        s.add(User(id="carol", email="carol@x.test", password_hash="x"))
        await s.flush()
        s.add(OrgMember(org_id="org-a", user_id="carol", role="viewer"))

    _store(seed)
    pid = _project(client, tmp, "app", headers=ALICE | tenant_a)
    repo = client.post(
        f"/api/projects/{pid}/repositories", json={"url": R1}, headers=ALICE | tenant_a
    ).json()["id"]
    before = _repo_rows(pid)
    if not multi_tenant:
        monkeypatch.setenv("AIFACTORY_MULTI_TENANT", "0")
    body = {"url": R2} if suffix == "" else {}

    def call(project: str, headers: dict):
        path = f"/api/projects/{project}/repositories" + suffix.format(repo=repo)
        return client.request(method, path, json=body, headers=headers)

    unknown, invisible = call("no-such-project", BOB), call(pid, BOB)
    assert unknown.status_code == invisible.status_code == 404
    assert unknown.content == invisible.content

    if multi_tenant:
        for principal in (CAROL, ALICE):
            unknown = call("no-such-project", principal | tenant_b)
            foreign = call(pid, principal | tenant_b)
            assert unknown.status_code == foreign.status_code == 404
            assert foreign.content == unknown.content

    viewer = call(pid, CAROL | (tenant_a if multi_tenant else tenant_b))
    assert viewer.status_code == (200 if method == "get" else 403), viewer.text
    assert _repo_rows(pid) == before
    assert len(_audits()) == 1  # only alice's add: a refused call changes nothing


@pytest.mark.parametrize("change", ["team", "tenant", "archive"])
@pytest.mark.parametrize("write", [False, True])
def test_repositories_recheck_scope_after_authorization(
    api,  # noqa: F811
    change,
    write,
    monkeypatch,
):
    client, tmp = api
    monkeypatch.setenv("AIFACTORY_MULTI_TENANT", "1")
    headers = ALICE | {"X-Tenant-Id": "tenant-a"}
    pid = _project(client, tmp, "app", headers=headers)
    base = f"/api/projects/{pid}/repositories"
    added = client.post(base, json={"url": R1}, headers=headers)
    assert added.status_code == 201, added.text

    operation = "aadd_repository" if write else "alist_repositories"
    real = getattr(projects_mod, operation)
    after_change = []

    async def change_then_call(*args, **kwargs):
        if change == "team":
            _move_team(pid)
        elif change == "tenant":
            projects = project_store.load_projects()
            projects[pid]["tenant_id"] = "tenant-b"
            project_store.save_projects(projects)
        else:
            archived = await project_store.aarchive_project(
                pid, scope=_scope(project_store.get_project(pid))
            )
            assert archived
        after_change.extend(_repo_rows(pid))
        return await real(*args, **kwargs)

    monkeypatch.setattr(projects_mod, operation, change_then_call)
    if write:
        response = client.post(base, json={"url": R2}, headers=headers)
        assert (response.status_code, response.json()) == (
            409,
            {"detail": "Project changed; retry"},
        )
    else:
        response = client.get(base, headers=headers)
        assert (response.status_code, response.json()) == (200, [])
    assert len(after_change) == 1
    assert _repo_rows(pid) == after_change
    assert len(_audits()) == 1


@pytest.mark.parametrize("change", ["org", "team", "tenant", "archive"])
@pytest.mark.parametrize("stale_snapshot", [True, False])
def test_metadata_save_rejects_scope_changes(api, change, stale_snapshot, monkeypatch):  # noqa: F811
    client, tmp = api
    monkeypatch.setenv("AIFACTORY_MULTI_TENANT", "1")
    headers = ALICE | {"X-Tenant-Id": "tenant-a"}
    pid = _project(client, tmp, "app", headers=headers)
    base = f"/api/projects/{pid}"
    added = client.post(f"{base}/repositories", json={"url": R1}, headers=headers)
    assert added.status_code == 201, added.text
    initial = project_store.load_projects()
    initial[pid]["settings"] = {"model": "original"}
    project_store.save_projects(initial)
    after_change = []

    def change_then_load():
        snapshot = project_store.load_projects()
        if change == "team":
            _move_team(pid)
        elif change == "archive":
            project_store.archive_project(pid, scope=_scope(snapshot[pid]))
        else:
            current = project_store.load_projects()
            if change == "org":
                current[pid].update(org_id="org-b", team_id="team-b")
            else:
                current[pid]["tenant_id"] = "tenant-b"
            project_store.save_projects(current)
        after_change.append(
            (project_store.get_project(pid, include_archived=True), _repo_rows(pid))
        )
        return snapshot if stale_snapshot else project_store.load_projects()

    monkeypatch.setattr(projects_mod, "load_projects", change_then_load)
    response = client.put(base, json={"name": "renamed"}, headers=headers)
    assert (response.status_code, response.json()) == (
        409,
        {"detail": "Project changed; retry"},
    )
    assert (project_store.get_project(pid, include_archived=True), _repo_rows(pid)) == (
        after_change[0]
    )
    assert (project_store.get_project(pid) is None) == (change == "archive")


@pytest.mark.parametrize("change", ["team", "archive"])
def test_project_archive_rejects_scope_changes(api, change, monkeypatch):  # noqa: F811
    client, tmp = api
    monkeypatch.setenv("AIFACTORY_MULTI_TENANT", "1")
    headers = ALICE | {"X-Tenant-Id": "tenant-a"}
    pid = _project(client, tmp, "app", headers=headers)
    base = f"/api/projects/{pid}"
    added = client.post(f"{base}/repositories", json={"url": R1}, headers=headers)
    assert added.status_code == 201, added.text
    after_change = []

    def change_before_archive():
        if change == "team":
            _move_team(pid)
        else:
            project_store.archive_project(
                pid, scope=_scope(project_store.get_project(pid))
            )
        after_change.extend(_repo_rows(pid))
        return []

    monkeypatch.setattr(
        "server.services.agent_service.get_agent_service",
        lambda: SimpleNamespace(
            get_running_task_ids=change_before_archive,
            admitted_task_ids=AsyncMock(return_value=set()),
        ),
    )
    response = client.delete(base, headers=headers)
    assert (response.status_code, response.json()) == (
        409,
        {"detail": "Project changed; retry"},
    )
    assert _repo_rows(pid) == after_change
    assert (project_store.get_project(pid) is None) == (change == "archive")


def test_a_null_team_project_uses_the_default_team_grant(api, monkeypatch):  # noqa: F811
    client, tmp = api
    monkeypatch.setenv("AIFACTORY_MULTI_TENANT", "1")
    headers = ALICE | {"X-Tenant-Id": "tenant-a"}
    pid = _project(client, tmp, "app", headers=headers)
    base = f"/api/projects/{pid}/repositories"
    first = client.post(base, json={"url": R1}, headers=headers)
    assert first.status_code == 201, first.text

    async def clear_team(s):
        row = await s.get(Project, pid)
        row.team_id = None

    _store(clear_team)
    listed = client.get(base, headers=headers)
    assert (listed.status_code, listed.json()) == (200, [first.json()])
    second = client.post(base, json={"url": R2}, headers=headers)
    assert second.status_code == 201, second.text


def test_a_project_moved_to_another_org_after_the_access_check_is_not_shown(
    api,  # noqa: F811
    monkeypatch,
):
    """An overwrite import can move a project between authorization and the read."""
    client, tmp = api
    pid = _project(client, tmp, "app")
    client.post(f"/api/projects/{pid}/repositories", json={"url": R1}, headers=ALICE)
    real = projects_mod.load_projects

    def moved():
        projects = real()
        projects[pid]["org_id"] = "org-b"
        return projects

    monkeypatch.setattr(projects_mod, "load_projects", moved)
    read = client.get(f"/api/projects/{pid}", headers=ALICE)
    assert (read.status_code, read.json()) == (404, {"detail": "Project not found"})
    write = client.put(f"/api/projects/{pid}", json={"name": "x"}, headers=ALICE)
    assert (write.status_code, write.json()) == (
        409,
        {"detail": "Project changed; retry"},
    )
