"""resolve-uncommitted keeps the work it did not merge (#2374)."""

from __future__ import annotations

import asyncio
import os
import signal
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from server.routes import worktree_merge
from test_merge_paused_guard import (
    SPEC,
    TASK_ID,
    _commit,
    _git,
    _projects,
    _task,
    repo,  # noqa: F401 - fixture
)

Snapshot = tuple[dict[str, tuple[Any, Any]], bytes, str]


@pytest.fixture(autouse=True)
def projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _projects(monkeypatch, {"p": {"path": str(tmp_path / "repo")}})


def snapshot(repo: Path) -> Snapshot:
    """Every file outside ``.git`` and ``.aifactory``, the index and the stashes."""
    files: dict[str, tuple[Any, Any]] = {}
    for path in repo.rglob("*"):
        name = path.relative_to(repo)
        if name.parts[0] in (".git", ".aifactory"):
            continue
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            files[name.as_posix()] = ("link", os.readlink(path))
        elif stat.S_ISREG(mode):
            files[name.as_posix()] = (stat.S_IMODE(mode), path.read_bytes())
    index = (repo / ".git/index").read_bytes()
    return files, index, _git(repo, "stash", "list", "--format=%H")


def changed(before: Snapshot, after: Snapshot) -> set[str]:
    names = before[0].keys() | after[0].keys()
    return {name for name in names if before[0].get(name) != after[0].get(name)}


def assert_only(before: Snapshot, repo: Path, merged: dict[str, bytes]) -> None:
    """Only *merged* differ, with these bytes and the mode they had."""
    after = snapshot(repo)
    assert after[1:] == before[1:]
    assert changed(before, after) == set(merged)
    for name, data in merged.items():
        mode = before[0][name][0] if name in before[0] else 0o644
        assert after[0][name] == (mode, data)


def stub_ai(
    monkeypatch: pytest.MonkeyPatch,
    during: Callable[[str], Any] | None = None,
) -> list[dict[str, str]]:
    """``during(file_path)`` may act as someone else, raise, or answer."""
    calls: list[dict[str, str]] = []

    class Service:
        async def ai_merge_three_way(self, **kw: str) -> dict[str, Any]:
            calls.append(kw)
            if during and (answer := during(kw["file_path"])) is not None:
                return answer
            return {"success": True, "content": f"merged {kw['file_path']}\n"}

    monkeypatch.setattr(
        "server.services.conflict_service.get_conflict_service",
        lambda _path: Service(),
    )
    return calls


def run_route() -> Any:
    return asyncio.run(
        worktree_merge.resolve_uncommitted_conflicts(TASK_ID, _access={})
    )


def make_task(repo: Path, **files: str) -> Path:
    """A task that commits *files* (``__`` stands for a dot). Returns its worktree."""
    _task(repo, change=None)
    worktree = repo / ".aifactory/worktrees/tasks" / SPEC
    for name, text in files.items():
        _commit(worktree, name.replace("__", "."), text)
    return worktree


# -- step 1: never stash -----------------------------------------------------


def mixed_checkout(repo: Path) -> None:
    """Every kind of uncommitted work beside two overlapping files."""
    for name in ("u.txt", "mv.txt", "del.txt", "mode.txt"):
        _commit(repo, name, f"{name}\n")
    make_task(repo, f__txt="task\n", new__txt="task new\n")
    _commit(repo, "f.txt", "base\n")
    (repo / "u.txt").write_text("stashed earlier\n")
    _git(repo, "stash", "push", "-q")

    (repo / "u.txt").write_text("edited\n")
    (repo / "untracked.txt").write_text("untracked\n")
    (repo / "added.txt").write_text("added\n")
    _git(repo, "add", "added.txt")
    _git(repo, "mv", "mv.txt", "moved.txt")
    _git(repo, "rm", "-q", "del.txt")
    (repo / "mode.txt").chmod(0o755)
    (repo / "link").symlink_to("u.txt")
    (repo / ".git/info/exclude").write_text("ignored.bin\n")
    (repo / "ignored.bin").write_bytes(b"\x00ignored")
    (repo / "f.txt").write_text("staged\n")
    _git(repo, "add", "f.txt")
    (repo / "f.txt").write_text("local\n")
    (repo / "new.txt").write_text("local new\n")


MERGED = {"f.txt": b"merged f.txt\n", "new.txt": b"merged new.txt\n"}


def test_only_the_overlapping_files_change(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mixed_checkout(repo)
    calls = stub_ai(monkeypatch)
    before = snapshot(repo)

    result = run_route()

    assert result["success"] is True
    assert result["data"]["resolved"] == ["f.txt", "new.txt"]
    assert [call["local_content"] for call in calls] == ["local\n", "local new\n"]
    assert [call["base_content"] for call in calls] == ["base\n", ""]
    assert [call["task_content"] for call in calls] == ["task\n", "task new\n"]
    assert_only(before, repo, MERGED)


@pytest.mark.parametrize("how", ["fails", "raises", "cancelled"])
def test_a_merge_that_does_not_finish_changes_nothing(
    repo: Path, how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    mixed_checkout(repo)

    def during(_path: str) -> Any:
        if how == "fails":
            return {"success": False, "error": "no answer"}
        if how == "raises":
            raise RuntimeError("the AI call failed")
        raise asyncio.CancelledError

    stub_ai(monkeypatch, during)
    before = snapshot(repo)

    if how == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            run_route()
    else:
        assert run_route().status_code == 409

    assert_only(before, repo, {})


def test_another_stash_made_during_the_merge_is_kept(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mixed_checkout(repo)

    def during(path: str) -> None:
        if path == "f.txt":
            _git(repo, "stash", "push", "-q", "--", "u.txt")

    stub_ai(monkeypatch, during)
    before = snapshot(repo)

    assert run_route()["success"] is True

    after = snapshot(repo)
    stashes = after[2].split()
    assert stashes[1:] == before[2].split()
    assert _git(repo, "show", "stash@{0}:u.txt") == "edited\n"
    assert changed(before, after) == {"f.txt", "new.txt", "u.txt"}
    assert (repo / "u.txt").read_text() == "u.txt\n"


def killed_child(run: Callable[[], Any]) -> None:
    pid = os.fork()
    if pid == 0:
        try:
            run()
        finally:
            os._exit(1)
    assert os.WIFSIGNALED(os.waitpid(pid, 0)[1])


def die() -> None:
    os.kill(os.getpid(), signal.SIGKILL)


def test_a_server_death_between_two_files_loses_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mixed_checkout(repo)
    stub_ai(monkeypatch, lambda path: die() if path == "new.txt" else None)
    before = snapshot(repo)

    killed_child(run_route)

    assert_only(before, repo, {"f.txt": MERGED["f.txt"]})
