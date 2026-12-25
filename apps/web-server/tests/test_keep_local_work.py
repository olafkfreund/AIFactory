"""The web merge, conflict and squash routes keep local work (#2381)."""

from __future__ import annotations

import subprocess
from importlib import import_module
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from server.routes import worktree_merge
from server.services import agent_service
from server.services.task_control import write_control

SPEC = "041-feat"
URL = f"/api/tasks/p:{SPEC}/worktree"
MERGES = ["merge", "resolve-conflicts"]


@pytest.fixture(autouse=True)
def _empty_build_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    """A merge leaves the queue (#2442): not the real service, which keeps state."""
    service = MagicMock(
        remove_queued=AsyncMock(return_value=False),
        claim_fixer=AsyncMock(return_value=MagicMock(release=AsyncMock())),
    )
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: service)


def _git(cwd: Path, *args: str, check: bool = True) -> str:
    return subprocess.run(  # noqa: S603 - fixed argv
        ["git", *args],  # noqa: S607
        cwd=cwd,
        check=check,
        capture_output=True,
        text=True,
    ).stdout


def _commit(cwd: Path, **files: str) -> None:
    for name, text in files.items():
        (cwd / name).parent.mkdir(parents=True, exist_ok=True)
        (cwd / name).write_text(text)
        _git(cwd, "add", "-f", "--", name)
    _git(cwd, "commit", "-qm", "change")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "t@example.invalid")
    _git(path, "config", "user.name", "t")
    _git(path, "config", "rerere.enabled", "false")
    _commit(path, **{".gitignore": ".aifactory/\n*.env\n", "f.txt": "seed\n"})
    return path


@pytest.fixture
def client(repo: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    projects = {"p": {"path": str(repo)}}
    monkeypatch.setattr(worktree_merge, "load_projects", lambda: projects)
    monkeypatch.setattr(
        worktree_merge, "merge_pull_request", lambda *_a, **_kw: (False, "")
    )
    app = FastAPI()
    app.include_router(worktree_merge.router, prefix="/api/tasks")
    for route in app.routes:
        if isinstance(route, APIRoute):
            access = route.dependant.dependencies[0].call
            assert access is not None
            app.dependency_overrides[access] = lambda: {}
    return TestClient(app)


def _task(repo: Path, **files: str) -> Path:
    """A task branch with these files; main then moves on, so the merge is real."""
    spec_dir = repo / ".aifactory/specs" / SPEC
    spec_dir.mkdir(parents=True)
    worktree = repo / ".aifactory/worktrees/tasks" / SPEC
    _git(repo, "worktree", "add", "-q", "-b", f"aifactory/{SPEC}", str(worktree))
    _commit(worktree, **files)
    _commit(repo, **{"main.txt": "main\n"})
    return spec_dir


def _state(repo: Path) -> dict[str, Any]:
    files = {}
    for path in repo.rglob("*"):
        rel = path.relative_to(repo)
        if rel.parts[0] in {".git", ".aifactory"} or path.is_dir():
            continue
        files[str(rel)] = path.read_bytes()
    return {
        "head": _git(repo, "rev-parse", "HEAD"),
        "index": _git(repo, "ls-files", "-s"),
        "files": files,
        "merging": _git(repo, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False),
    }


# -- merges ------------------------------------------------------------------


@pytest.mark.parametrize("route", MERGES)
@pytest.mark.parametrize(
    ("added", "mine"),
    [
        ("local.env", "local.env"),
        ("new.txt", "new.txt"),
        ("place", "place/mine.env"),
        ("deep.env/file.txt", "deep.env"),
        # Both used to be deleted before anything was checked.
        (".aifactory-security.json", ".aifactory-security.json"),
        (".aifactory-status", ".aifactory-status"),
    ],
)
def test_a_merge_refuses_a_file_in_the_way(
    client: TestClient, repo: Path, route: str, added: str, mine: str
) -> None:
    _task(repo, **{added: "task\n"})
    (repo / mine).parent.mkdir(exist_ok=True)
    (repo / mine).write_text("mine\n")
    before = _state(repo)

    response = client.post(f"{URL}/{route}")

    assert response.status_code == 409, response.text
    assert mine in response.json()["error"]
    assert _state(repo) == before
    assert (repo / ".aifactory/worktrees/tasks" / SPEC).exists()


@pytest.mark.parametrize("route", MERGES)
@pytest.mark.parametrize("branch", [None, "main", "odd/näme+x", "@"])
def test_a_merge_beside_unrelated_local_files_works(
    client: TestClient, repo: Path, route: str, branch: str | None
) -> None:
    _task(repo, **{"new.txt": "task\n"})
    if branch is None:
        _git(repo, "switch", "-q", "--detach")
    elif branch != "main":
        _git(repo, "update-ref", f"refs/heads/{branch}", "HEAD")
        _git(repo, "symbolic-ref", "HEAD", f"refs/heads/{branch}")
    mine = {"local.env": "mine\n", ".aifactory-status": "running\n"}
    for name, text in mine.items():
        (repo / name).write_text(text)

    response = client.post(f"{URL}/{route}")

    assert response.status_code == 200, response.text
    assert (repo / "new.txt").read_text() == "task\n"
    assert {name: (repo / name).read_text() for name in mine} == mine


@pytest.mark.parametrize("route", MERGES)
def test_a_pause_set_during_the_check_stops_the_merge(
    client: TestClient, repo: Path, route: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _task(repo, **{"new.txt": "task\n"})
    before = _state(repo)

    def pausing(*_args: Any) -> None:
        write_control(spec_dir, status="human_review", review_reason="needs_input")

    monkeypatch.setattr(import_module("core.worktree"), "merge_refusal", pausing)

    response = client.post(f"{URL}/{route}")

    assert response.status_code == 409
    assert response.json() == {"detail": "task is paused: needs_input"}
    assert _state(repo) == before


@pytest.mark.parametrize("route", MERGES)
def test_a_check_that_fails_refuses(
    client: TestClient, repo: Path, route: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _task(repo, **{"new.txt": "task\n"})
    before = _state(repo)

    def broken(*_args: Any) -> None:
        raise OSError("no git")

    monkeypatch.setattr(import_module("core.worktree"), "merge_refusal", broken)

    assert client.post(f"{URL}/{route}").status_code == 409
    assert _state(repo) == before


def test_a_branch_that_moves_after_the_check_is_not_merged_further(
    client: TestClient, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _task(repo, **{"new.txt": "task\n"})
    (repo / "local.env").write_text("mine\n")
    core = import_module("core.worktree")
    check = core.merge_refusal

    def then_moves(*args: Any) -> str | None:
        reason: str | None = check(*args)
        worktree = repo / ".aifactory/worktrees/tasks" / SPEC
        _commit(worktree, **{"local.env": "task\n"})
        return reason

    monkeypatch.setattr(core, "merge_refusal", then_moves)

    response = client.post(f"{URL}/merge")

    # The new commit keeps its worktree, and the task is not reported as merged.
    assert response.status_code == 409, response.text
    assert "changed during the merge" in response.json()["error"]
    worktree = repo / ".aifactory/worktrees/tasks" / SPEC
    assert (worktree / "local.env").read_text() == "task\n"
    assert (repo / "new.txt").read_text() == "task\n"
    assert (repo / "local.env").read_text() == "mine\n"
    subject = _git(repo, "log", "-1", "--format=%s").strip()
    assert subject == f"Merge branch 'aifactory/{SPEC}'"


@pytest.mark.parametrize("no_commit", [False, True])
def test_a_commit_during_the_cleanup_is_not_approved(
    client: TestClient, repo: Path, monkeypatch: pytest.MonkeyPatch, no_commit: bool
) -> None:
    _task(repo, **{"new.txt": "task\n"})
    worktree = repo / ".aifactory/worktrees/tasks" / SPEC
    real = subprocess.run

    def run(cmd: Any, *args: Any, **kw: Any) -> Any:
        if cmd[1:3] == ["worktree", "remove"] and not (worktree / "late.txt").exists():
            _commit(worktree, **{"late.txt": "late\n"})
        return real(cmd, *args, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", run)
        response = client.post(f"{URL}/merge", json={"noCommit": no_commit})

    assert response.status_code == 409, response.text
    assert ("merge that is open" in response.json()["error"]) == no_commit
    if no_commit:
        _git(repo, "commit", "-qm", "the open merge")

    # The advice works: the worktree is back, and merging again adds the rest.
    again = client.post(f"{URL}/merge")
    assert again.status_code == 200, again.text
    assert (repo / "late.txt").read_text() == "late\n"


def test_a_failed_recovery_does_not_approve(
    client: TestClient, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _task(repo, **{"new.txt": "task\n"})
    worktree = repo / ".aifactory/worktrees/tasks" / SPEC
    real = subprocess.run
    approvals: list[Any] = []
    monkeypatch.setattr(
        worktree_merge, "approved", lambda *a, **_k: approvals.append(a)
    )

    def run(cmd: Any, *args: Any, **kw: Any) -> Any:
        if cmd[1:3] == ["worktree", "remove"]:
            _commit(worktree, **{"late.txt": "late\n"})
        if cmd[1:3] == ["worktree", "add"]:
            raise OSError("too many open files")
        return real(cmd, *args, **kw)

    monkeypatch.setattr(subprocess, "run", run)

    assert client.post(f"{URL}/merge").status_code == 409
    assert not approvals


def test_a_merge_git_refuses_names_the_file(client: TestClient, repo: Path) -> None:
    _task(repo, **{"f.txt": "task\n"})
    (repo / "f.txt").write_text("mine\n")
    before = _state(repo)

    response = client.post(f"{URL}/merge")

    assert response.status_code == 409
    assert "f.txt" in response.json()["error"]
    assert _state(repo) == before


# -- a file that changes while the AI resolves it ----------------------------


def _line_endings(path: Path) -> None:
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))


def _edit(path: Path) -> None:
    path.write_text(path.read_text() + "mine\n")


def _link(path: Path) -> None:
    target = path.with_name("target.env")
    path.rename(target)
    path.symlink_to(target.name)


@pytest.mark.parametrize("route", ["resolve-conflicts", "resolve-git-merge"])
@pytest.mark.parametrize("change", [_edit, _line_endings, _link])
def test_a_file_changed_during_the_ai_step_is_kept(
    client: TestClient,
    repo: Path,
    route: str,
    change: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _task(repo, **{"f.txt": "task\n"})
    _commit(repo, **{"f.txt": "base\n"})
    path = repo / "f.txt"
    seen: dict[str, Any] = {}

    class Service:
        async def resolve_conflict_markers(self, **_kw: str) -> dict[str, Any]:
            change(path)
            seen.update(content=path.read_bytes(), link=path.is_symlink())
            return {"success": True, "content": "resolved\n"}

    monkeypatch.setattr(
        "server.services.conflict_service.get_conflict_service", lambda _p: Service()
    )
    url = f"{URL}/{route}"
    if route == "resolve-git-merge":  # needs a merge under way
        _git(repo, "merge", f"aifactory/{SPEC}", check=False)

    body = client.post(url).json()

    assert [f["file"] for f in body["data"]["failed"]] == ["f.txt"], body
    assert "changed" in body["data"]["failed"][0]["error"]
    assert body["data"]["resolved"] == []
    assert (path.read_bytes(), path.is_symlink()) == (seen["content"], seen["link"])
    assert _git(repo, "ls-files", "-u")  # still a conflict, nothing staged


# -- squash ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_failed_squash_restores_everything(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(3):
        _commit(repo, **{"f.txt": f"{number}\n", f"n{number}.txt": "n\n"})
    (repo / "local.env").write_text("mine\n")
    before = _state(repo)
    git_routes = import_module("server.routes.git")
    real = git_routes.run_git_command
    commits = []

    def run(args: list[str], *rest: Any, **kw: Any) -> dict[str, Any]:
        if "commit" in args:
            commits.append(args)
            return {"success": False, "error": "refused by a hook"}
        result: dict[str, Any] = real(args, *rest, **kw)
        return result

    monkeypatch.setattr(git_routes, "run_git_command", run)
    monkeypatch.setattr(
        "server.project_registry.resolve_project_path", lambda _id: repo
    )
    request = git_routes.SquashCommitsRequest(count=2)
    response = await git_routes.squash_commits("p", request)

    assert response.status_code == 409
    assert commits
    assert _state(repo) == before
