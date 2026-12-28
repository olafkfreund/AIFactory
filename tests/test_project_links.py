"""A link in a project must not lead a request out of it.

The marker file is harmless; it stands in for the server's token file.
"""

from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

importlib.import_module("temp_home")  # sets HOME (#2388)

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "web-server"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "backend"))

import server
from fastapi import FastAPI, WebSocket
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from server import project_registry, specpath
from server.config import get_settings
from server.main import create_app
from server.routes import project_authz
from server.services import project_workspace_service as workspace_service
from server.services.conflict_service import ConflictService

MARKER = "harmless-marker-7391"
SHARED = "test-shared-token"


@pytest.fixture
async def env(tmp_path, monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "DISABLE_AUTH", False)
    monkeypatch.setattr(cfg, "API_TOKEN", SHARED)
    monkeypatch.setattr(cfg, "LEGACY_SHARED_TOKEN_FULL_ACCESS", True)
    project = tmp_path / "data" / "project"
    spec = project / ".aifactory" / "specs" / "001-x"
    spec.mkdir(parents=True)
    (project / ".git").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "marker").write_text(MARKER)
    registry = {"p": {"id": "p", "name": "p", "path": str(project)}}

    async def aload():
        return registry

    from server.routes import context, copilot_mcp, projects, tasks, tasks_views

    monkeypatch.setattr(project_registry, "load_projects", lambda: registry)
    monkeypatch.setattr(project_registry, "aload_projects", aload)
    for module in (context, copilot_mcp, projects, tasks, tasks_views):
        if hasattr(module, "load_projects"):
            monkeypatch.setattr(module, "load_projects", lambda: registry)
    monkeypatch.setenv("APP_PROJECTS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("AIFACTORY_MCP_SECRET", raising=False)
    async with AsyncClient(
        transport=ASGITransport(app=create_app()),
        base_url="http://test",
        headers={"Authorization": f"Bearer {SHARED}"},
    ) as client:
        yield client, project, spec, outside


@pytest.mark.parametrize(
    "url",
    [
        "/api/tasks/p:001-x/qa-report",
        "/api/mcp-stdio/tasks/p:001-x/qa-report",
    ],
)
async def test_qa_report_link_does_not_leak(env, url):
    client, _, spec, outside = env
    (spec / "qa_report.md").symlink_to(outside / "marker")
    got = await client.get(url)
    assert MARKER not in got.text
    assert got.status_code >= 400, got.text


async def test_qa_report_without_a_link_is_served(env):
    client, _, spec, _ = env
    (spec / "qa_report.md").write_text("fine")
    got = await client.get("/api/tasks/p:001-x/qa-report")
    assert got.status_code == 200, got.text
    assert got.json()["content"] == "fine"


async def test_the_git_folder_is_not_read_through_the_files_api(env):
    """``.git/config`` can hold a remote's token."""
    client, project, *_ = env
    (project / ".git" / "config").write_text(MARKER)
    (project / "alias").symlink_to(project / ".git" / "config")
    for name in (".git/config", "alias"):
        for url in (
            f"/api/files/p/read?path={name}",
            f"/api/files/read?path={project}/{name}",
            f"/api/files/serve?path={project}/{name}&root={project}",
        ):
            got = await client.get(url)
            assert got.status_code >= 400, url
            assert MARKER not in got.text
    for pattern in ("*", "config", "alias"):
        got = await client.get(
            "/api/files/p/search", params={"query": MARKER, "file_pattern": pattern}
        )
        assert got.status_code == 200, got.text
        assert got.json()["results"] == [], pattern


async def test_a_link_into_git_does_not_leak(env):
    client, project, spec, _ = env
    (project / ".git" / "config").write_text(MARKER)
    (spec / "qa_report.md").symlink_to(project / ".git" / "config")
    got = await client.get("/api/tasks/p:001-x/qa-report")
    assert MARKER not in got.text


async def test_agent_console_link_does_not_leak(env):
    client, _, spec, outside = env
    (spec / "build-progress.txt").symlink_to(outside / "marker")
    try:
        got = await client.get(
            "/api/tasks/p:001-x/agent-console/sse?max_idle_s=1", timeout=20
        )
    except RuntimeError as exc:  # refused after the stream had started
        assert isinstance(exc.__cause__, specpath.LinkRefusedError)
        return
    assert MARKER not in got.text


async def test_copilot_mcp_link_does_not_leak(env, monkeypatch):
    client, _, spec, outside = env
    (spec / "spec.md").symlink_to(outside / "marker")
    monkeypatch.setenv("AIFACTORY_MCP_SECRET", "test-mcp-secret")
    monkeypatch.setenv("AIFACTORY_MCP_PROJECT_ID", "p")
    client.headers["Authorization"] = "Bearer test-mcp-secret"

    async def grant(*args, **kwargs):
        return "owner", None

    monkeypatch.setattr(project_authz, "_team_grant", grant)
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "aifactory_get_spec", "arguments": {"task_id": "001-x"}},
    }
    got = await client.post("/mcp", json=body)
    assert MARKER not in got.text, got.text
    (spec / "spec.md").unlink()
    (spec / "spec.md").write_text("fine")
    assert "fine" in (await client.post("/mcp", json=body)).text


async def test_task_list_does_not_leak_a_linked_spec(env):
    client, _, spec, outside = env
    (spec / "spec.md").symlink_to(outside / "marker")
    for url in ("/api/projects/p/tasks", "/api/tasks"):
        got = await client.get(url)
        assert got.status_code == 200, url
        assert MARKER not in got.text


@pytest.mark.parametrize(
    "url,body",
    [
        ("/api/projects/p/tasks", {"title": "t", "description": "d"}),
        ("/api/tasks", {"project_id": "p", "title": "t", "description": "d"}),
    ],
)
async def test_task_creation_does_not_write_through_a_link(env, url, body):
    client, project, _, outside = env
    shutil.rmtree(project / ".aifactory" / "specs")
    (project / ".aifactory" / "specs").symlink_to(outside)
    try:
        await client.post(url, json=body)
    except PermissionError:
        pass  # an unhandled refusal is a 500 in production
    assert sorted(p.name for p in outside.iterdir()) == ["marker"]


async def test_context_refresh_does_not_write_through_a_link(env):
    client, project, _, outside = env
    (project / ".aifactory" / "project_index.json").symlink_to(outside / "new")
    try:
        await client.post("/api/projects/p/context/refresh")
    except PermissionError:
        pass
    assert not (outside / "new").exists()


async def test_archive_does_not_write_through_a_link(env):
    client, _, spec, outside = env
    (outside / "plan").write_text('{"status": "done"}')
    (spec / "implementation_plan.json").symlink_to(outside / "plan")
    try:
        await client.post("/api/projects/p/tasks/archive", json={"taskIds": ["001-x"]})
    except PermissionError:
        pass
    assert (outside / "plan").read_text() == '{"status": "done"}'


async def test_git_init_on_a_subfolder_does_not_write_through_a_link(env):
    client, project, _, outside = env
    sub = project / "sub"
    sub.mkdir()
    (sub / ".gitignore").symlink_to(outside / "new")
    try:
        await client.post("/api/git/init", json={"path": str(sub)})
    except PermissionError:
        pass
    assert not (outside / "new").exists()


def test_the_registry_thread_never_asks_itself(tmp_path, monkeypatch):
    """A linked file read while the registry loads must not call it again."""
    (tmp_path / "secret").write_text("x")
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "link").symlink_to(tmp_path / "secret")

    def asked():
        raise AssertionError("asked from its own thread")

    monkeypatch.setattr(project_registry, "load_projects", asked)
    read: list[str] = []

    def run():
        token = specpath._GUARD_ON.set(True)
        try:
            read.append((tmp_path / "project" / "link").read_text())
        finally:
            specpath._GUARD_ON.reset(token)

    thread = threading.Thread(target=run, name="project-registry")
    thread.start()
    thread.join()
    assert read == ["x"]


def _git(cwd, *args):
    base = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*base, *args], cwd=cwd, check=True, capture_output=True)


async def test_clone_writes_no_links_and_keeps_it_that_way(tmp_path, monkeypatch):
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q")
    (origin / "leak").symlink_to("/nonexistent/marker")
    _git(origin, "add", "leak")
    _git(origin, "commit", "-qm", "link")
    monkeypatch.setattr(workspace_service, "workspace_root", lambda: tmp_path / "ws")

    async def run_git(args, *, cwd, **kwargs):
        # The service forbids the file transport; only the URL differs here.
        _git(cwd, "-c", "protocol.file.allow=always", *args)

    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setattr(workspace_service, "_run_git", run_git)
    clone = await workspace_service.clone_or_update(str(origin))
    assert not (clone / "leak").is_symlink()
    _git(clone, "worktree", "add", "-q", str(tmp_path / "wt"), "-b", "w")
    assert not (tmp_path / "wt" / "leak").is_symlink()


# -- Every file call the guard hooks ------------------------------------------


@pytest.fixture
def guarded(env):
    token = specpath._GUARD_ON.set(True)
    yield env
    specpath._GUARD_ON.reset(token)


def _linked_out(project, outside):
    (project / "out").symlink_to(outside)
    (project / "file").symlink_to(outside / "marker")
    return project / "out", project / "file"


@pytest.mark.parametrize(
    "call",
    [
        lambda d, f: os.listdir(d),
        lambda d, f: list(os.scandir(d)),
        lambda d, f: list(d.iterdir()),
        lambda d, f: os.chmod(f, 0o600),
        lambda d, f: os.utime(f),
        lambda d, f: os.truncate(f, 0),
        lambda d, f: os.link(f, d.parent / "hard"),
        lambda d, f: list(os.fwalk(d, follow_symlinks=True)),
        lambda d, f: shutil.rmtree(d / "sub"),
    ],
    ids=[
        "listdir", "scandir", "iterdir", "chmod", "utime", "truncate",
        "link_source", "fwalk_start", "rmtree_start",
    ],
)  # fmt: skip
def test_a_file_call_through_a_link_is_refused(guarded, call):
    _, project, _, outside = guarded
    (outside / "sub").mkdir()
    linked_dir, linked_file = _linked_out(project, outside)
    with pytest.raises(PermissionError):
        call(linked_dir, linked_file)
    assert (outside / "marker").read_text() == MARKER


@pytest.mark.parametrize(
    "call",
    [
        lambda fd: os.unlink("marker", dir_fd=fd),
        lambda fd: os.mkdir("new", dir_fd=fd),
        lambda fd: os.chmod("marker", 0o600, dir_fd=fd),
        lambda fd: os.utime("marker", dir_fd=fd),
        lambda fd: os.rename("marker", "gone", src_dir_fd=fd, dst_dir_fd=fd),
        lambda fd: os.symlink("x", "new", dir_fd=fd),
    ],
    ids=["unlink", "mkdir", "chmod", "utime", "rename", "symlink"],
)
def test_a_call_relative_to_a_descriptor_is_resolved(guarded, call):
    _, project, _, outside = guarded
    linked_dir, _ = _linked_out(project, outside)
    # Opened before the guard, as a handle taken outside a request would be.
    token = specpath._GUARD_ON.set(False)
    fd = os.open(linked_dir, os.O_RDONLY)
    specpath._GUARD_ON.reset(token)
    try:
        # The descriptor already names the target, so name it through the link.
        (project / "inner").mkdir()
        (project / "inner" / "marker").symlink_to(outside / "marker")
        inner = os.open(project / "inner", os.O_RDONLY)
        with pytest.raises(PermissionError):
            os.chmod("marker", 0o600, dir_fd=inner)
        os.close(inner)
        call(fd)  # really outside the project by now: no link left to follow
    finally:
        os.close(fd)


def test_dots_after_a_link_do_not_hide_it(guarded, tmp_path):
    """``..`` counts from the link's target, so the path as text says nothing."""
    _, project, _, outside = guarded
    deep = outside / "a" / "b" / "c" / "d" / "e"  # deeper than the project
    near = project / "x" / "y"
    for folder in (deep, near):
        folder.mkdir(parents=True)
    (project / "deep").symlink_to(deep)
    (project / "near").symlink_to(near)
    (project / "x" / "mine").write_text("x")

    path = f"{project}/deep/../../../../../marker"
    with pytest.raises(PermissionError):
        open(path)  # noqa: PTH123, SIM115 - Path would keep the text too
    with pytest.raises(PermissionError):
        os.unlink(path)  # noqa: PTH108
    assert (outside / "marker").read_text() == MARKER
    with open(f"{project}/near/../mine") as mine:  # noqa: PTH123
        assert mine.read() == "x"


def test_dots_without_a_link_are_not_refused(guarded):
    """The route's own checks decide on such a path; no link is involved."""
    _, project, _, outside = guarded
    dots = os.path.relpath(outside, project)
    assert dots.startswith("..")
    with open(f"{project}/{dots}/marker") as marker:  # noqa: PTH123
        assert marker.read() == MARKER


def test_a_project_under_a_linked_mount_works(env, tmp_path):
    _, project, _, outside = env
    mount = tmp_path / "mount"
    mount.symlink_to(tmp_path / "data")
    registry = project_registry.load_projects()
    registry["p"]["path"] = str(mount / "project")
    (project / "file").write_text("fine")
    (project / "bad").symlink_to(outside / "marker")
    token = specpath._GUARD_ON.set(True)
    try:
        for root in (mount / "project", project):
            assert (root / "file").read_text() == "fine"
            assert os.listdir(root)
        with pytest.raises(PermissionError):
            (mount / "project" / "bad").read_text()
    finally:
        specpath._GUARD_ON.reset(token)


def test_imports_work_with_the_server_itself_as_a_project(env, monkeypatch, tmp_path):
    """Imports skip ``sys.path`` folders; a store link read otherwise is refused."""
    _, project, _, outside = env
    registry = project_registry.load_projects()
    repo = Path(server.__file__).resolve().parents[3]
    registry["self"] = {"id": "self", "name": "self", "path": str(repo)}
    store = outside / "store"
    store.mkdir()
    (store / "linked_module_7391.py").write_text("VALUE = 1\n")
    libs = project / "libs"
    libs.mkdir()
    (libs / "linked_module_7391.py").symlink_to(store / "linked_module_7391.py")
    other = project / "node_modules"
    other.symlink_to(store)
    monkeypatch.syspath_prepend(str(libs))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    token = specpath._GUARD_ON.set(True)
    try:
        importlib.invalidate_caches()
        assert importlib.import_module("linked_module_7391").VALUE == 1
        assert os.listdir(repo / "apps" / "web-server" / "server")
        with pytest.raises(PermissionError):
            (other / "linked_module_7391.py").read_text()
        # A sys.path folder that holds a project is not skipped.
        monkeypatch.syspath_prepend(str(project.parent))
        with pytest.raises(PermissionError):
            (other / "linked_module_7391.py").read_text()
    finally:
        specpath._GUARD_ON.reset(token)
        sys.modules.pop("linked_module_7391", None)


async def test_a_refused_read_answers_403_without_the_path(env):
    client, project, _, outside = env
    (project / "linked").symlink_to(outside / "marker")
    app = client._transport.app

    async def read():
        return (project / "linked").read_text()

    app.router.routes.insert(0, APIRoute("/api/_probe", read))
    got = await client.get("/api/_probe")
    assert got.status_code == 403, got.text
    assert got.json() == {"detail": "A link leads out of the project"}


def test_a_websocket_is_guarded_too(env):
    _, project, _, outside = env
    (project / "linked").symlink_to(outside / "marker")
    app = FastAPI()
    app.add_middleware(specpath.LinkGuard)

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        await websocket.accept()
        try:
            await websocket.send_text((project / "linked").read_text())
        except PermissionError:
            await websocket.send_text("refused")

    with TestClient(app).websocket_connect("/ws") as socket:
        assert socket.receive_text() == "refused"


@pytest.mark.parametrize(
    "method,worker,args",
    [
        ("detect_conflicts", "_detect_conflicts_sync", ("t", "w")),
        ("resolve_conflicts", "_resolve_conflicts_sync", ("t", "w")),
        ("ai_merge_three_way", "_ai_merge_three_way_sync", ("f", "a", "b", "c")),
        ("resolve_conflict_markers", "_resolve_conflict_markers_sync", ("f", "c")),
    ],
)
async def test_merge_worker_threads_stay_guarded(
    env, monkeypatch, method, worker, args
):
    _, project, _, outside = env
    (project / "linked").symlink_to(outside / "marker")
    service = ConflictService(str(project))

    def read(*_):
        return {"text": (project / "linked").read_text()}

    monkeypatch.setattr(service, worker, read)
    token = specpath._GUARD_ON.set(True)
    try:
        got = await getattr(service, method)(*args)
    finally:
        specpath._GUARD_ON.reset(token)
    assert got["success"] is False
    assert MARKER not in str(got)
