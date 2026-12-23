"""A paused task is not merged (#2363)."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from server.routes import worktree_merge
from server.services import approval
from server.services.question_guards import require_unpaused
from server.services.task_control import read_control, write_control

REAL_RUN = subprocess.run
SPEC = "041-feat"
TASK_ID = f"p:{SPEC}"
URL = f"/api/tasks/{TASK_ID}/worktree"
REASONS = ["needs_input", "approval_rejected", "plan_review"]
CHANGED = "the merge in progress changed"
IN_PROGRESS = "a merge is already in progress in the project checkout; abort it first"


def _git(cwd: Path, *args: str, check: bool = True) -> str:
    result = REAL_RUN(
        ["git", *args],
        cwd=cwd,
        check=check,
        capture_output=True,
        text=True,
    )
    return result.stdout


def _commit(cwd: Path, name: str, text: str) -> None:
    (cwd / name).write_text(text)
    _git(cwd, "add", name)
    _git(cwd, "commit", "-q", "-m", f"change {name}")


def _init(path: Path) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "t@t.t")
    _git(path, "config", "user.name", "t")
    # A developer's own rerere settings must not resolve the conflicts for us.
    _git(path, "config", "rerere.enabled", "false")
    (path / ".gitignore").write_text(".aifactory/\n")
    _git(path, "add", ".gitignore")
    _commit(path, "f.txt", "seed\n")
    return path


def _task(repo: Path, spec_id: str = SPEC, *, change: str | None = "own") -> Path:
    """A task spec, branch and worktree. Returns the spec dir.

    ``change``: ``own`` adds a file of its own, ``clash`` edits ``f.txt``,
    ``None`` leaves the branch with nothing to merge.
    """
    spec_dir = repo / ".aifactory/specs" / spec_id
    spec_dir.mkdir(parents=True)
    worktree = repo / ".aifactory/worktrees/tasks" / spec_id
    _git(repo, "worktree", "add", "-q", "-b", f"aifactory/{spec_id}", str(worktree))
    if change == "own":
        _commit(worktree, f"{spec_id}.txt", "work\n")
    elif change == "clash":
        _commit(worktree, "f.txt", f"{spec_id}\n")
    return spec_dir


def _conflict(repo: Path) -> Path:
    """A task whose merge conflicts on ``f.txt``. Returns the spec dir."""
    spec_dir = _task(repo, change="clash")
    _commit(repo, "f.txt", "base\n")
    return spec_dir


def _other_clash(repo: Path) -> None:
    """A second branch conflicting on the same path, made before ``_conflict``."""
    _git(repo, "checkout", "-q", "-b", "other")
    _commit(repo, "f.txt", "other\n")
    _git(repo, "checkout", "-q", "-")


def _pause(spec_dir: Path, reason: str) -> None:
    write_control(spec_dir, status="human_review", review_reason=reason)


def _merge_head(repo: Path) -> str:
    return _git(repo, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False)


def _state(repo: Path) -> tuple[str, str, bytes, str]:
    return (
        _git(repo, "rev-parse", "HEAD"),
        _merge_head(repo),
        (repo / "f.txt").read_bytes(),
        _git(repo, "ls-files", "--stage"),
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return _init(tmp_path / "repo")


def _projects(monkeypatch: pytest.MonkeyPatch, projects: Any) -> None:
    monkeypatch.setattr(worktree_merge, "load_projects", lambda: projects)


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    _projects(monkeypatch, {"p": {"path": str(tmp_path / "repo")}})
    app = FastAPI()
    app.include_router(worktree_merge.router, prefix="/api/tasks")
    for route in app.routes:
        if isinstance(route, APIRoute):
            access = route.dependant.dependencies[0].call
            assert access is not None
            app.dependency_overrides[access] = lambda: {}
    return TestClient(app)


def _record(
    monkeypatch: pytest.MonkeyPatch,
    before: Callable[[list[str]], Any] | None = None,
    after: Callable[[list[str]], None] | None = None,
) -> list[tuple[list[str], Path]]:
    """Record every ``subprocess.run``; ``before`` may answer in its place."""
    calls: list[tuple[list[str], Path]] = []

    def run(argv: list[str], *args: Any, **kwargs: Any) -> Any:
        calls.append((list(argv), Path(kwargs.get("cwd") or ".")))
        if before and (answer := before(argv)) is not None:
            return answer
        result = REAL_RUN(argv, *args, **kwargs)
        if after:
            after(argv)
        return result

    monkeypatch.setattr(subprocess, "run", run)
    return calls


def _committed(calls: list[tuple[list[str], Path]]) -> bool:
    return any("commit" in argv for argv, _cwd in calls)


def _fake_ai(
    monkeypatch: pytest.MonkeyPatch,
    during: Callable[[], None] | None = None,
    content: str = "resolved\n",
) -> None:
    class Service:
        async def resolve_conflict_markers(self, **_kw: str) -> dict[str, Any]:
            if during:
                during()
            return {"success": True, "content": content}

    monkeypatch.setattr(
        "server.services.conflict_service.get_conflict_service",
        lambda _path: Service(),
    )


def _refused(response: Any, detail: str) -> None:
    assert (response.status_code, response.json()) == (409, {"detail": detail})


# -- merge -------------------------------------------------------------------


@pytest.mark.parametrize("reason", REASONS)
def test_merge_refuses_paused_task_on_entry(
    client: TestClient, repo: Path, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pause(_task(repo), reason)
    unexpected = Mock(side_effect=AssertionError("merge work on a paused task"))
    monkeypatch.setattr(subprocess, "run", unexpected)
    monkeypatch.setattr(worktree_merge, "resolve_task_branch_fetching", unexpected)
    monkeypatch.setattr(worktree_merge, "merge_pull_request", unexpected)

    _refused(client.post(f"{URL}/merge"), f"task is paused: {reason}")

    unexpected.assert_not_called()


@pytest.mark.parametrize("reason", REASONS)
def test_local_merge_refuses_task_paused_during_pr_lookup(
    client: TestClient, repo: Path, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _task(repo)
    head = _git(repo, "rev-parse", "HEAD")

    def lookup(*_a: Any, **_kw: Any) -> tuple[bool, str]:
        _pause(spec_dir, reason)
        return False, ""

    monkeypatch.setattr(worktree_merge, "merge_pull_request", lookup)

    _refused(client.post(f"{URL}/merge"), f"task is paused: {reason}")

    assert _git(repo, "rev-parse", "HEAD") == head
    assert (repo / ".aifactory/worktrees/tasks" / SPEC).exists()
    assert read_control(spec_dir)["status"] != "done"


@pytest.mark.parametrize("state", ["OPEN", "MERGED"])
@pytest.mark.parametrize("reason", REASONS)
def test_pr_merge_refuses_task_paused_during_pr_lookup(
    client: TestClient,
    repo: Path,
    reason: str,
    state: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec_dir = _task(repo)

    def open_pr(*_a: Any) -> tuple[int, str]:
        _pause(spec_dir, reason)
        return 7, state

    gh = Mock(side_effect=AssertionError("gh ran on a paused task"))
    monkeypatch.setattr(approval, "_open_pr", open_pr)
    monkeypatch.setattr(approval, "run_gh_command", gh)

    _refused(client.post(f"{URL}/merge"), f"task is paused: {reason}")

    gh.assert_not_called()
    assert read_control(spec_dir)["status"] != "done"


@pytest.mark.parametrize("reason", REASONS)
def test_merge_keeps_the_checkout_files_of_task_paused_during_branch_lookup(
    client: TestClient, repo: Path, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _task(repo)
    status_file = repo / ".aifactory-status"
    status_file.write_text("running\n")

    def lookup(**_kw: Any) -> tuple[str, None]:
        _pause(spec_dir, reason)
        return f"aifactory/{SPEC}", None

    pr_merge = Mock(return_value=(False, ""))
    monkeypatch.setattr(worktree_merge, "resolve_task_branch_fetching", lookup)
    monkeypatch.setattr(worktree_merge, "merge_pull_request", pr_merge)

    _refused(client.post(f"{URL}/merge"), f"task is paused: {reason}")

    assert status_file.exists()
    pr_merge.assert_not_called()


def test_unpaused_local_merge_lands(
    client: TestClient, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _task(repo)
    monkeypatch.setattr(
        worktree_merge, "merge_pull_request", lambda *_a, **_k: (False, "")
    )

    response = client.post(f"{URL}/merge")

    assert response.status_code == 200
    assert (repo / f"{SPEC}.txt").exists()
    assert read_control(spec_dir)["status"] == "done"


def test_unpaused_pr_merge_calls_gh_once(
    client: TestClient, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _task(repo)
    gh = Mock(return_value={"success": True})
    monkeypatch.setattr(approval, "_open_pr", lambda *_a: (7, "OPEN"))
    monkeypatch.setattr(approval, "run_gh_command", gh)

    response = client.post(f"{URL}/merge")

    assert response.status_code == 200
    gh.assert_called_once()
    assert gh.call_args.args[0][:3] == ["pr", "merge", "7"]
    assert read_control(spec_dir)["status"] == "done"


def _kept_place(repo: Path) -> str:
    """The one directory a request made for the files it replaced."""
    [kept] = (repo / ".aifactory/replaced" / SPEC).iterdir()
    return kept.relative_to(repo).as_posix()


# -- resolve routes, entry ---------------------------------------------------


@pytest.mark.parametrize("route", ["resolve-conflicts", "resolve-uncommitted"])
@pytest.mark.parametrize("reason", REASONS)
def test_resolve_routes_refuse_paused_task_on_entry(
    client: TestClient,
    repo: Path,
    reason: str,
    route: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pause(_task(repo), reason)
    unexpected = Mock(side_effect=AssertionError("git ran on a paused task"))
    monkeypatch.setattr(subprocess, "run", unexpected)

    _refused(client.post(f"{URL}/{route}"), f"task is paused: {reason}")

    unexpected.assert_not_called()


@pytest.mark.parametrize("shape", ["dict", "list"])
@pytest.mark.parametrize("reason", [*REASONS, None])
def test_resolve_uncommitted_reads_the_named_project(
    client: TestClient,
    tmp_path: Path,
    reason: str | None,
    shape: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, second = _init(tmp_path / "repo"), _init(tmp_path / "second")
    _task(repo)
    spec_dir = _task(second)
    if reason:
        _pause(spec_dir, reason)
    paths = {"a": str(repo), "p": str(second)}
    _projects(
        monkeypatch,
        {key: {"path": path} for key, path in paths.items()}
        if shape == "dict"
        else [{"id": key, "path": path} for key, path in paths.items()],
    )
    before = (_state(repo), _state(second))
    calls = _record(monkeypatch)

    response = client.post(f"{URL}/resolve-uncommitted")

    if reason:
        _refused(response, f"task is paused: {reason}")
    else:
        assert response.status_code == 200
        assert calls
        assert all(cwd.is_relative_to(second) for _argv, cwd in calls)
    assert (_state(repo), _state(second)) == before


@pytest.mark.parametrize("ai_raises", [False, True], ids=["returns", "raises"])
@pytest.mark.parametrize("reason", REASONS)
def test_resolve_uncommitted_refuses_a_late_pause_and_changes_nothing(
    client: TestClient,
    repo: Path,
    reason: str,
    ai_raises: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec_dir = _conflict(repo)
    (repo / "f.txt").write_text("local\n")

    class Service:
        async def ai_merge_three_way(self, **_kw: str) -> dict[str, Any]:
            _pause(spec_dir, reason)
            if ai_raises:
                raise RuntimeError("the AI call failed")
            return {"success": True, "content": "resolved\n"}

    monkeypatch.setattr(
        "server.services.conflict_service.get_conflict_service",
        lambda _path: Service(),
    )

    response = client.post(f"{URL}/resolve-uncommitted")

    _refused(
        response,
        f"task is paused: {reason}; your uncommitted changes are untouched",
    )
    assert (repo / "f.txt").read_text() == "local\n"
    assert _git(repo, "stash", "list") == ""


@pytest.mark.parametrize("reason", REASONS)
def test_resolve_uncommitted_refuses_a_pause_set_after_the_write(
    client: TestClient, repo: Path, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _conflict(repo)
    (repo / "f.txt").write_text("local\n")

    class Service:
        async def ai_merge_three_way(self, **_kw: str) -> dict[str, Any]:
            return {"success": True, "content": "resolved\n"}

    monkeypatch.setattr(
        "server.services.conflict_service.get_conflict_service",
        lambda _path: Service(),
    )
    real_link = os.link

    def link(src: Any, dst: Any, **kwargs: Any) -> None:
        real_link(src, dst, **kwargs)
        if Path(dst) == repo / "f.txt":
            _pause(spec_dir, reason)

    monkeypatch.setattr(os, "link", link)

    response = client.post(f"{URL}/resolve-uncommitted")

    _refused(
        response,
        f"task is paused: {reason}; merged: f.txt; originals in {_kept_place(repo)}",
    )
    assert (repo / "f.txt").read_text() == "resolved\n"
    assert _git(repo, "stash", "list") == ""


@pytest.mark.parametrize("reason", REASONS)
def test_resolve_uncommitted_stops_at_a_pause_between_two_files(
    client: TestClient, repo: Path, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _conflict(repo)
    _commit(repo / ".aifactory/worktrees/tasks" / SPEC, "g.txt", "task\n")
    _commit(repo, "g.txt", "base\n")
    (repo / "f.txt").write_text("local\n")
    (repo / "g.txt").write_text("local\n")

    class Service:
        async def ai_merge_three_way(self, **_kw: str) -> dict[str, Any]:
            return {"success": True, "content": "resolved\n"}

    monkeypatch.setattr(
        "server.services.conflict_service.get_conflict_service",
        lambda _path: Service(),
    )
    real_link = os.link

    def link(src: Any, dst: Any, **kwargs: Any) -> None:
        real_link(src, dst, **kwargs)
        if Path(dst) == repo / "f.txt":
            _pause(spec_dir, reason)

    monkeypatch.setattr(os, "link", link)

    response = client.post(f"{URL}/resolve-uncommitted")

    _refused(
        response,
        f"task is paused: {reason}; merged: f.txt; originals in {_kept_place(repo)}",
    )
    assert (repo / "f.txt").read_text() == "resolved\n"
    assert (repo / "g.txt").read_text() == "local\n"
    assert _git(repo, "stash", "list") == ""


def test_resolve_uncommitted_changes_nothing_on_an_unexpected_error(
    client: TestClient, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _conflict(repo)
    (repo / "f.txt").write_text("local\n")
    failed = False

    def guard(_spec_dir: Path) -> None:
        if failed:
            raise RecursionError("the pause state cannot be parsed")

    class Service:
        async def ai_merge_three_way(self, **_kw: str) -> dict[str, Any]:
            nonlocal failed
            failed = True
            return {"success": True, "content": "resolved\n"}

    monkeypatch.setattr("server.routes.worktree_merge.require_unpaused", guard)
    monkeypatch.setattr(
        "server.services.conflict_service.get_conflict_service",
        lambda _path: Service(),
    )

    with pytest.raises(RecursionError):
        client.post(f"{URL}/resolve-uncommitted")

    assert (repo / "f.txt").read_text() == "local\n"
    assert _git(repo, "stash", "list") == ""


# -- an unreadable control file -----------------------------------------------


@pytest.mark.parametrize(
    "content",
    [b'{"reviewReason": "needs_', b"[]", b"\xff"],
    ids=["truncated", "not-an-object", "not-utf8"],
)
@pytest.mark.parametrize("route", ["merge", "resolve-conflicts", "resolve-uncommitted"])
def test_an_unreadable_control_file_is_refused(
    client: TestClient,
    repo: Path,
    route: str,
    content: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (_task(repo) / "task_control.json").write_bytes(content)
    unexpected = Mock(side_effect=AssertionError("git ran on an unknown pause state"))
    monkeypatch.setattr(subprocess, "run", unexpected)

    _refused(client.post(f"{URL}/{route}"), "the task control file cannot be read")

    unexpected.assert_not_called()


@pytest.mark.parametrize("damage", ["dangling-symlink", "too-deeply-nested"])
def test_a_damaged_control_file_does_not_lift_the_pause(
    tmp_path: Path, damage: str
) -> None:
    cfile = tmp_path / "task_control.json"
    if damage == "dangling-symlink":
        cfile.symlink_to(tmp_path / "gone.json")
    else:
        cfile.write_text("[" * 100_000)

    with pytest.raises(HTTPException, match="the task control file cannot be read"):
        require_unpaused(tmp_path)


def test_a_pause_is_not_lifted_by_a_second_read_that_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "task_control.json").write_text("{}")
    reads = iter(['{"reviewReason": "needs_input"}', '{"reviewReason": "needs_'])
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_kw: next(reads))

    with pytest.raises(HTTPException, match="task is paused: needs_input"):
        require_unpaused(tmp_path)


# -- resolve-conflicts, the merge it may write to ----------------------------


@pytest.mark.parametrize("leftover", ["own", "another"])
def test_resolve_conflicts_refuses_a_merge_it_did_not_start(
    client: TestClient, repo: Path, leftover: str
) -> None:
    _task(repo)
    _pause(_task(repo, "002-other"), "needs_input")
    branch = SPEC if leftover == "own" else "002-other"
    _git(repo, "merge", "-q", "--no-commit", "--no-ff", f"aifactory/{branch}")
    before = _state(repo)

    _refused(client.post(f"{URL}/resolve-conflicts"), IN_PROGRESS)

    assert _state(repo) == before
    assert client.post(f"{URL}/abort-merge").status_code == 200
    assert client.post(f"{URL}/resolve-conflicts").status_code == 200
    assert (repo / f"{SPEC}.txt").exists()
    assert not _merge_head(repo)


@pytest.mark.parametrize("reason", REASONS)
def test_resolve_conflicts_rechecks_before_git_merge(
    client: TestClient, repo: Path, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _task(repo)

    def pins(_path: Path) -> list[str]:
        _pause(spec_dir, reason)
        return []

    monkeypatch.setattr(worktree_merge, "merge_driver_pins", pins)
    calls = _record(monkeypatch)

    _refused(client.post(f"{URL}/resolve-conflicts"), f"task is paused: {reason}")

    assert not any("merge" in argv for argv, _cwd in calls)


@pytest.mark.parametrize(
    "when", ["clean_merge", "during_ai", "after_last_add", "during_listing"]
)
@pytest.mark.parametrize("reason", REASONS)
def test_resolve_conflicts_refuses_a_late_pause(
    client: TestClient,
    repo: Path,
    reason: str,
    when: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec_dir = _task(repo) if when == "clean_merge" else _conflict(repo)
    head = _git(repo, "rev-parse", "HEAD")

    def pause() -> None:
        _pause(spec_dir, reason)

    def before(argv: list[str]) -> Any:
        listing = "--diff-filter=U" in argv or "--porcelain" in argv
        if when == "during_listing" and listing:
            pause()
            return subprocess.CompletedProcess(argv, 0, "", "")
        return None

    def after(argv: list[str]) -> None:
        if (when == "clean_merge" and "merge" in argv) or (
            when == "after_last_add" and "add" in argv
        ):
            pause()

    _fake_ai(monkeypatch, pause if when == "during_ai" else None)
    calls = _record(monkeypatch, before, after)

    _refused(client.post(f"{URL}/resolve-conflicts"), f"task is paused: {reason}")

    assert not _committed(calls)
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _merge_head(repo)


def _replace_merge(repo: Path, how: str) -> None:
    _git(repo, "merge", "--abort")
    if how != "abort_only":
        branch = "other" if how == "other_branch" else f"aifactory/{SPEC}"
        _git(repo, "merge", "--no-commit", "--no-ff", branch, check=False)


@pytest.mark.parametrize("how", ["other_branch", "same_commit", "abort_only"])
def test_resolve_conflicts_refuses_a_merge_replaced_during_ai(
    client: TestClient, repo: Path, how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _other_clash(repo)
    _conflict(repo)
    seen: list[tuple[str, str, bytes, str]] = []

    def swap() -> None:
        _replace_merge(repo, how)
        seen.append(_state(repo))

    _fake_ai(monkeypatch, swap)
    calls = _record(monkeypatch)

    _refused(client.post(f"{URL}/resolve-conflicts"), CHANGED)

    assert not _committed(calls)
    assert [_state(repo)] == seen


def test_resolve_conflicts_refuses_to_stage_a_replaced_merge(
    client: TestClient, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _other_clash(repo)
    _conflict(repo)
    seen: list[tuple[str, str, bytes, str]] = []

    def before(argv: list[str]) -> None:
        if "--diff-filter=U" in argv:
            _replace_merge(repo, "other_branch")
            (repo / "f.txt").write_text("no markers\n")
            seen.append(_state(repo))

    calls = _record(monkeypatch, before)

    _refused(client.post(f"{URL}/resolve-conflicts"), CHANGED)

    assert not _committed(calls)
    assert [_state(repo)] == seen


@pytest.mark.parametrize("when", ["before_write", "before_add"])
def test_resolve_conflicts_rechecks_around_writing_an_ai_result(
    client: TestClient, repo: Path, when: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _other_clash(repo)
    _conflict(repo)
    seen: list[tuple[str, str, bytes, str]] = []

    def swap() -> None:
        _replace_merge(repo, "other_branch")
        seen.append(_state(repo))

    if when == "before_write":
        # Runs between the post-AI check and the write.
        def clean(_content: str) -> str:
            swap()
            return "resolved\n"

        monkeypatch.setattr(worktree_merge, "_clean_conflict_markers", clean)
    else:
        real_write = Path.write_text

        def write(path: Path, data: str, *args: Any, **kwargs: Any) -> int:
            written = real_write(path, data, *args, **kwargs)
            if path == repo / "f.txt" and not seen:
                swap()
            return written

        monkeypatch.setattr(Path, "write_text", write)
    _fake_ai(monkeypatch, content="=======\n")
    calls = _record(monkeypatch)

    _refused(client.post(f"{URL}/resolve-conflicts"), CHANGED)

    assert not _committed(calls)
    assert [_state(repo)] == seen


def test_resolve_conflicts_checks_containment_of_the_commit_it_merged(
    client: TestClient, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _task(repo)

    def after(argv: list[str]) -> None:
        if "merge" in argv:
            # Someone else aborts the merge and rewinds the task branch.
            _git(repo, "merge", "--abort")
            _git(repo, "update-ref", f"refs/heads/aifactory/{SPEC}", "HEAD")

    _record(monkeypatch, after=after)

    _refused(client.post(f"{URL}/resolve-conflicts"), CHANGED)


def test_resolve_conflicts_does_not_call_an_aborted_merge_up_to_date(
    client: TestClient, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _task(repo)

    def abort(argv: list[str]) -> None:
        if "merge" in argv:
            _git(repo, "merge", "--abort")

    _record(monkeypatch, after=abort)

    _refused(client.post(f"{URL}/resolve-conflicts"), CHANGED)


def test_resolve_conflicts_with_nothing_to_merge_commits_nothing(
    client: TestClient, repo: Path
) -> None:
    _task(repo, change=None)
    (repo / "unrelated.txt").write_text("staged\n")
    _git(repo, "add", "unrelated.txt")
    before = _state(repo)

    response = client.post(f"{URL}/resolve-conflicts")

    assert response.status_code == 200
    assert response.json()["data"]["stats"]["message"] == "Already up to date"
    assert _state(repo) == before


def test_resolve_conflicts_in_a_linked_worktree_checkout(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin = _init(tmp_path / "origin")
    linked = tmp_path / "repo"
    _git(origin, "worktree", "add", "-q", "-b", "proj", str(linked))
    assert (linked / ".git").is_file()
    _conflict(linked)
    _git(linked, "merge", "--no-commit", f"aifactory/{SPEC}", check=False)
    _fake_ai(monkeypatch)

    _refused(client.post(f"{URL}/resolve-conflicts"), IN_PROGRESS)

    _git(linked, "merge", "--abort")
    assert client.post(f"{URL}/resolve-conflicts").status_code == 200
    assert (linked / "f.txt").read_text() == "resolved\n"
    assert not _merge_head(linked)

    _git(linked, "reset", "-q", "--hard", "HEAD~1")
    _fake_ai(monkeypatch, lambda: _replace_merge(linked, "abort_only"))
    _refused(client.post(f"{URL}/resolve-conflicts"), CHANGED)


def test_resolve_conflicts_reports_a_task_ref_that_disappears(
    client: TestClient, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _task(repo)
    before = _state(repo)

    def pins(_path: Path) -> list[str]:
        _git(repo, "update-ref", "-d", f"refs/heads/aifactory/{SPEC}")
        return []

    monkeypatch.setattr(worktree_merge, "merge_driver_pins", pins)

    response = client.post(f"{URL}/resolve-conflicts")

    assert response.json()["success"] is False
    assert response.json()["error"].startswith("Git merge failed (reference ")
    assert response.status_code != 500
    assert _state(repo) == before


# -- resolve-git-merge --------------------------------------------------------


@pytest.mark.parametrize("reason", REASONS)
def test_resolve_git_merge_still_refuses_qualified_ids(
    client: TestClient, repo: Path, reason: str
) -> None:
    """This route refuses every HTTP request: its id barrier rejects the colon.

    A change to that parsing must bring the pause check and the own-merge rule
    of ``resolve-conflicts``, with their tests, along with it (#2363).
    """
    _pause(_conflict(repo), reason)
    _git(repo, "merge", "--no-commit", f"aifactory/{SPEC}", check=False)
    before = _state(repo)

    response = client.post(f"{URL}/resolve-git-merge")

    assert response.status_code == 409
    assert response.json() == {"success": False, "error": "Invalid task ID format"}
    assert _state(repo) == before
