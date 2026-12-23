"""resolve-uncommitted keeps the work it did not merge (#2374)."""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import signal
import stat
import subprocess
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
    _init,
    _projects,
    _task,
)

Snapshot = tuple[dict[str, tuple[Any, Any]], bytes, str]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return _init(tmp_path / "repo")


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
            files[name.as_posix()] = ("link", str(path.readlink()))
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
            answer: dict[str, Any] | None = None
            if during:
                answer = during(kw["file_path"])
            if answer is None:
                answer = {"success": True, "content": f"merged {kw['file_path']}\n"}
            return answer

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


# -- step 2: unsafe files are left and named ----------------------------------


def body(result: Any) -> dict[str, Any]:
    answer: dict[str, Any] = (
        result if isinstance(result, dict) else json.loads(result.body)
    )
    return answer


def failures(result: Any) -> dict[str, str]:
    return {item["file"]: item["error"] for item in body(result)["data"]["failed"]}


def drop_and_commit(worktree: Path, name: str) -> None:
    _git(worktree, "rm", "-q", name)
    _git(worktree, "commit", "-q", "-m", f"remove {name}")


def commit_link(worktree: Path, name: str, target: str) -> None:
    (worktree / name).unlink()
    (worktree / name).symlink_to(target)
    _git(worktree, "add", name)
    _git(worktree, "commit", "-q", "-m", f"link {name}")


def ignore(repo: Path, pattern: str) -> None:
    (repo / ".git/info/exclude").write_text(f"{pattern}\n")


def deleted_locally(repo: Path) -> dict[str, str]:
    make_task(repo, f__txt="task\n")
    (repo / "f.txt").unlink()
    return {"f.txt": "missing in the checkout"}


def deleted_on_the_task_branch(repo: Path) -> dict[str, str]:
    drop_and_commit(make_task(repo), "f.txt")
    (repo / "f.txt").write_text("local\n")
    return {"f.txt": "the task branch has no regular file"}


def task_makes_a_symlink(repo: Path) -> dict[str, str]:
    commit_link(make_task(repo), "f.txt", "elsewhere")
    (repo / "f.txt").write_text("local\n")
    return {"f.txt": "the task branch has no regular file"}


def local_not_utf8(repo: Path) -> dict[str, str]:
    make_task(repo, f__txt="task\n")
    (repo / "f.txt").write_bytes(b"\xff\xfe local")
    return {"f.txt": "not UTF-8"}


def task_not_utf8(repo: Path) -> dict[str, str]:
    worktree = make_task(repo)
    (worktree / "f.txt").write_bytes(b"\xff\xfe task")
    _git(worktree, "commit", "-q", "-a", "-m", "binary")
    (repo / "f.txt").write_text("local\n")
    return {"f.txt": "not UTF-8"}


def symlink_at_the_path(repo: Path) -> dict[str, str]:
    make_task(repo, f__txt="task\n")
    (repo / "target.txt").write_text("target\n")
    (repo / "f.txt").unlink()
    (repo / "f.txt").symlink_to("target.txt")
    return {"f.txt": "not a regular file"}


def renamed_locally(repo: Path) -> dict[str, str]:
    make_task(repo, f__txt="task\n")
    _git(repo, "mv", "f.txt", "g.txt")
    return {"f.txt": "renamed or copied"}


def renamed_with_status_renames_off(repo: Path) -> dict[str, str]:
    _git(repo, "config", "status.renames", "false")
    return renamed_locally(repo)


def unmerged(repo: Path) -> dict[str, str]:
    make_task(repo, f__txt="task\n")
    _git(repo, "checkout", "-q", "-b", "side")
    _commit(repo, "f.txt", "side\n")
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "f.txt", "base\n")
    _git(repo, "merge", "side", check=False)
    return {"f.txt": "unresolved merge conflicts"}


def ignored_file_the_task_adds(repo: Path) -> dict[str, str]:
    make_task(repo, local__env="task\n")
    ignore(repo, "local.env")
    (repo / "local.env").write_text("local\n")
    return {"local.env": "ignored by git"}


def file_where_the_task_adds_a_directory(repo: Path) -> dict[str, str]:
    worktree = make_task(repo)
    (worktree / "dir").mkdir()
    _commit(worktree, "dir/file", "task\n")
    (repo / "dir").write_text("local\n")
    return {"dir/file": "a parent is not a directory"}


def ignored_file_under_a_directory_the_task_replaces(repo: Path) -> dict[str, str]:
    (repo / "dir").mkdir()
    _commit(repo, "dir/a", "a\n")
    worktree = make_task(repo)
    drop_and_commit(worktree, "dir/a")
    _commit(worktree, "dir", "task\n")
    ignore(repo, "junk")
    (repo / "dir/junk").write_text("local\n")
    return {"dir": "not a regular file"}


def modified_file_where_the_task_needs_a_directory(repo: Path) -> dict[str, str]:
    _commit(repo, "x", "seed\n")
    worktree = make_task(repo)
    drop_and_commit(worktree, "x")
    (worktree / "x").mkdir()
    _commit(worktree, "x/y", "task\n")
    (repo / "x").write_text("local\n")
    return {
        "x": "the task branch has no regular file",
        "x/y": "a parent is not a directory",
    }


@pytest.mark.parametrize(
    "setup",
    [
        deleted_locally,
        deleted_on_the_task_branch,
        task_makes_a_symlink,
        local_not_utf8,
        task_not_utf8,
        symlink_at_the_path,
        renamed_locally,
        renamed_with_status_renames_off,
        unmerged,
        ignored_file_the_task_adds,
        file_where_the_task_adds_a_directory,
        ignored_file_under_a_directory_the_task_replaces,
        modified_file_where_the_task_needs_a_directory,
    ],
)
def test_an_unsafe_file_is_left_and_named(
    repo: Path,
    setup: Callable[[Path], dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected = setup(repo)
    calls = stub_ai(monkeypatch)
    before = snapshot(repo)

    result = run_route()

    assert result.status_code == 409
    reasons = failures(result)
    assert set(reasons) == set(expected)
    for name, reason in expected.items():
        assert reason in reasons[name]
    assert calls == []
    assert_only(before, repo, {})


def test_a_symlinked_parent_is_left(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / "d").mkdir()
    _commit(repo, "d/f.txt", "seed\n")
    make_task(repo).joinpath("d/f.txt").write_text("task\n")
    worktree = repo / ".aifactory/worktrees/tasks" / SPEC
    _git(worktree, "commit", "-q", "-a", "-m", "task")
    outside = tmp_path / "outside"
    (repo / "d").rename(outside)
    (repo / "d").symlink_to(outside)
    (outside / "f.txt").write_text("local\n")
    calls = stub_ai(monkeypatch)
    before = snapshot(repo)

    result = run_route()

    assert "a parent directory is a symlink" in failures(result)["d/f.txt"]
    assert calls == []
    assert (outside / "f.txt").read_text() == "local\n"
    assert_only(before, repo, {})


def test_a_name_with_a_space_and_non_ascii_is_merged(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "a b é.txt"
    _commit(repo, name, "seed\n")
    worktree = make_task(repo)
    _commit(worktree, name, "task\n")
    (repo / name).write_text("local\n")
    stub_ai(monkeypatch)
    before = snapshot(repo)

    assert run_route()["data"]["resolved"] == [name]

    assert_only(before, repo, {name: f"merged {name}\n".encode()})


def test_an_ai_failure_without_a_message_is_not_a_success(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_task(repo, f__txt="task\n")
    (repo / "f.txt").write_text("local\n")
    stub_ai(monkeypatch, lambda _path: {"success": False, "error": ""})
    before = snapshot(repo)

    result = run_route()

    assert result.status_code == 409
    assert failures(result) == {"f.txt": "Unknown error"}
    assert_only(before, repo, {})


@pytest.mark.parametrize(
    "answer", [{"success": True, "content": ""}, {"success": True}]
)
def test_an_empty_ai_result_is_refused(
    repo: Path, answer: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    make_task(repo, f__txt="task\n")
    (repo / "f.txt").write_text("local\n")
    stub_ai(monkeypatch, lambda _path: answer)
    before = snapshot(repo)

    assert "empty result" in failures(run_route())["f.txt"]

    assert_only(before, repo, {})


def fail_git(
    monkeypatch: pytest.MonkeyPatch, wanted: Callable[[list[str]], bool]
) -> None:
    real = subprocess.run

    def run(argv: list[str], *args: Any, **kwargs: Any) -> Any:
        if wanted(argv):
            raise subprocess.CalledProcessError(128, argv, b"", b"broken")
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)


@pytest.mark.parametrize("command", ["status", "diff", "ls-tree"])
def test_a_failing_listing_changes_nothing(
    repo: Path, command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_task(repo, f__txt="task\n")
    (repo / "f.txt").write_text("local\n")
    calls = stub_ai(monkeypatch)
    before = snapshot(repo)
    fail_git(monkeypatch, lambda argv: command in argv)

    result = run_route()

    assert result.status_code == 409
    assert calls == []
    monkeypatch.undo()
    assert_only(before, repo, {})


def test_a_failing_base_read_is_not_read_as_absent(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_task(repo, f__txt="task\n")
    (repo / "f.txt").write_text("local\n")
    calls = stub_ai(monkeypatch)
    before = snapshot(repo)
    base = _git(repo, "rev-parse", "HEAD:f.txt").strip()
    fail_git(monkeypatch, lambda argv: "cat-file" in argv and base in argv)

    result = run_route()

    assert result.status_code == 409
    assert set(failures(result)) == {"f.txt"}
    assert calls == []
    assert_only(before, repo, {})


def test_an_index_that_needs_a_refresh_is_not_rewritten(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(repo, "u.txt", "u\n")
    make_task(repo, f__txt="task\n")
    (repo / "f.txt").write_text("local\n")
    os.utime(repo / "u.txt", (1, 1))
    stub_ai(monkeypatch)
    before = snapshot(repo)

    assert run_route()["success"] is True

    assert_only(before, repo, {"f.txt": b"merged f.txt\n"})


def test_a_project_below_the_checkout_root_is_refused(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sub = repo / "sub"
    (sub / ".aifactory/specs" / SPEC).mkdir(parents=True)
    (sub / ".aifactory/worktrees/tasks" / SPEC).mkdir(parents=True)
    _git(repo, "branch", f"aifactory/{SPEC}")
    _projects(monkeypatch, {"p": {"path": str(sub)}})
    calls = stub_ai(monkeypatch)
    before = snapshot(repo)

    result = run_route()

    assert "not the root of its git checkout" in body(result)["error"]
    assert calls == []
    assert_only(before, repo, {})


# -- step 3: replaced files are kept -------------------------------------------


def overlap(repo: Path, local: str = "local\n") -> Path:
    """``f.txt`` changed on both sides. Returns the path."""
    make_task(repo, f__txt="task\n")
    (repo / "f.txt").write_text(local)
    return repo / "f.txt"


def kept_copies(repo: Path, name: str = "f.txt") -> list[Path]:
    return list((repo / ".aifactory/replaced").rglob(name))


def leftovers(repo: Path) -> list[Path]:
    return list(repo.rglob(".aifactory-merge-*"))


def test_the_replaced_file_is_kept_with_its_bytes_and_mode(
    repo: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    (repo / "sub").mkdir()
    _commit(repo, "sub/g.sh", "seed\n")
    worktree = make_task(repo, f__txt="task\n")
    _commit(worktree, "sub/g.sh", "task\n")
    (repo / "f.txt").write_bytes(b"local\r\n")
    (repo / "f.txt").chmod(0o640)
    (repo / "sub/g.sh").write_text("local\n")
    (repo / "sub/g.sh").chmod(0o755)
    stub_ai(monkeypatch)

    with caplog.at_level(logging.INFO, logger=worktree_merge.__name__):
        data = run_route()["data"]

    assert data["keptIn"].startswith(f".aifactory/replaced/{SPEC}/")
    assert data["keptIn"] in caplog.text
    kept = repo / data["keptIn"]
    assert stat.S_IMODE(kept.stat().st_mode) == 0o700
    assert (kept / "f.txt").read_bytes() == b"local\r\n"
    assert stat.S_IMODE((kept / "f.txt").stat().st_mode) == 0o640
    assert stat.S_IMODE((repo / "f.txt").stat().st_mode) == 0o640
    assert (kept / "sub/g.sh").read_text() == "local\n"
    assert stat.S_IMODE((repo / "sub/g.sh").stat().st_mode) == 0o755
    assert (repo / "sub/g.sh").read_text() == "merged sub/g.sh\n"
    assert leftovers(repo) == []


def test_a_kept_file_is_not_committable_when_aifactory_is_not_ignored(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(repo, ".gitignore", "\n")
    overlap(repo)
    stub_ai(monkeypatch)

    assert run_route()["success"] is True

    status = _git(repo, "status", "--porcelain", "--untracked-files=all")
    assert ".aifactory/replaced" not in status
    assert kept_copies(repo)


def test_a_write_through_an_open_handle_lands_in_the_kept_file(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = overlap(repo)
    stub_ai(monkeypatch)

    with target.open("a") as handle:
        assert run_route()["success"] is True
        handle.write("late\n")

    assert kept_copies(repo)[0].read_text() == "local\nlate\n"
    assert target.read_text() == "merged f.txt\n"


@pytest.mark.parametrize("act", ["edit", "chmod", "delete"])
def test_a_change_during_the_ai_call_is_kept_and_reported(
    repo: Path, act: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = overlap(repo)

    def during(_path: str) -> None:
        if act == "edit":
            target.write_text("newer\n")
        elif act == "chmod":
            target.chmod(0o755)
        else:
            target.unlink()

    stub_ai(monkeypatch, during)

    assert "changed while merging" in failures(run_route())["f.txt"]

    if act == "delete":
        assert not target.exists()
    else:
        assert target.read_text() == ("newer\n" if act == "edit" else "local\n")
        assert bool(target.stat().st_mode & 0o100) is (act == "chmod")
    assert leftovers(repo) == []


def test_a_save_just_before_the_move_stays_at_the_path(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = overlap(repo)
    stub_ai(monkeypatch)
    real = os.rename

    def rename(src: Any, dst: Any) -> None:
        if Path(src) == target:
            target.write_text("saved just now\n")
        real(src, dst)

    monkeypatch.setattr(os, "rename", rename)

    assert "changed while merging" in failures(run_route())["f.txt"]

    assert target.read_text() == "saved just now\n"
    assert leftovers(repo) == []


def test_a_directory_appearing_before_the_move_stays_in_the_kept_place(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = overlap(repo)
    stub_ai(monkeypatch)
    real = os.rename
    done: list[bool] = []

    def rename(src: Any, dst: Any) -> None:
        if Path(src) == target and not done:
            done.append(True)
            target.unlink()
            target.mkdir()
            (target / "inside").write_text("theirs\n")
        real(src, dst)
        if Path(src) == target:
            target.mkdir()  # and another one takes its place

    monkeypatch.setattr(os, "rename", rename)

    reason = failures(run_route())["f.txt"]

    assert "your file is in the kept place" in reason
    assert list(target.iterdir()) == []  # not replaced by the moved one
    assert (kept_copies(repo)[0] / "inside").read_text() == "theirs\n"


def test_a_file_at_the_probe_name_survives(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlap(repo)
    stub_ai(monkeypatch)
    real = os.link
    taken: list[Path] = []

    def link(src: Any, dst: Any, **kwargs: Any) -> None:
        if str(dst).endswith("-link"):
            taken.append(Path(dst))
            Path(dst).write_text("theirs\n")
        real(src, dst, **kwargs)

    monkeypatch.setattr(os, "link", link)

    assert "f.txt" in failures(run_route())

    assert taken[0].read_text() == "theirs\n"
    assert (repo / "f.txt").read_text() == "local\n"


def test_a_file_created_before_the_publish_is_not_overwritten(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = overlap(repo)
    stub_ai(monkeypatch)
    real = os.link

    def link(src: Any, dst: Any, **kwargs: Any) -> None:
        if Path(dst) == target and not target.exists():
            target.write_text("someone else\n")
        real(src, dst, **kwargs)

    monkeypatch.setattr(os, "link", link)

    reason = failures(run_route())["f.txt"]

    assert "changed while merging" in reason
    assert "your file is in the kept place" in reason
    assert target.read_text() == "someone else\n"
    assert kept_copies(repo)[0].read_text() == "local\n"
    assert leftovers(repo) == []


def test_without_hard_links_the_original_stays_at_the_path(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = overlap(repo)
    stub_ai(monkeypatch)

    def link(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "link", link)
    before = snapshot(repo)

    assert "hard links are not supported" in failures(run_route())["f.txt"]

    assert target.read_text() == "local\n"
    assert_only(before, repo, {})
    assert kept_copies(repo) == []


def test_a_restore_never_replaces_a_save(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = overlap(repo)
    stub_ai(monkeypatch)
    real_link, real_rename = os.link, os.rename

    def link(src: Any, dst: Any, **kwargs: Any) -> None:
        if Path(dst) == target:  # both the publish and the restore
            raise PermissionError(errno.EPERM, "Operation not permitted")
        real_link(src, dst, **kwargs)

    def rename(src: Any, dst: Any) -> None:
        if Path(dst) == target:  # another writer, at the worst moment
            target.write_text("saved meanwhile\n")
        real_rename(src, dst)

    monkeypatch.setattr(os, "link", link)
    monkeypatch.setattr(os, "rename", rename)

    reason = failures(run_route())["f.txt"]

    assert "your file is in the kept place" in reason
    assert not target.exists()  # nothing was renamed onto the path
    assert kept_copies(repo)[0].read_text() == "local\n"
    assert leftovers(repo) == []


@pytest.mark.parametrize(
    "damage",
    [
        "read-only",
        "symlink",
        "symlinked-aifactory",
        "file",
        "gitignore",
        "empty-gitignore",
        "fifo-gitignore",
    ],
)
def test_an_unusable_kept_place_writes_nothing(
    repo: Path, tmp_path: Path, damage: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlap(repo)
    replaced = repo / ".aifactory/replaced"
    if damage == "read-only":
        replaced.mkdir(mode=0o500)
    elif damage == "symlink":
        (tmp_path / "elsewhere").mkdir()
        replaced.symlink_to(tmp_path / "elsewhere")
    elif damage == "symlinked-aifactory":
        (repo / ".aifactory").rename(tmp_path / "elsewhere")
        (repo / ".aifactory").symlink_to(tmp_path / "elsewhere")
    elif damage == "gitignore":
        replaced.mkdir()
        (replaced / ".gitignore").write_text("*.log\n")
    elif damage == "empty-gitignore":  # may be a link to a file of the user's
        replaced.mkdir()
        (tmp_path / "mine").touch()
        os.link(tmp_path / "mine", replaced / ".gitignore")
    elif damage == "fifo-gitignore":
        replaced.mkdir()
        os.mkfifo(replaced / ".gitignore")
    else:
        replaced.write_text("not a directory\n")
    calls = stub_ai(monkeypatch)
    before = snapshot(repo)

    result = run_route()

    assert result.status_code == 409
    assert "nothing was changed" in body(result)["error"]
    assert calls == []
    assert_only(before, repo, {})
    assert damage != "empty-gitignore" or (tmp_path / "mine").read_bytes() == b""
    assert not list((tmp_path / "elsewhere").glob("replaced/*"))
    assert damage != "symlink" or not list((tmp_path / "elsewhere").iterdir())


def test_a_death_between_the_move_and_the_publish_keeps_the_original(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = overlap(repo)
    stub_ai(monkeypatch)
    real = os.link

    def link(src: Any, dst: Any, **kwargs: Any) -> None:
        if Path(dst) == target:
            die()
        real(src, dst, **kwargs)

    monkeypatch.setattr(os, "link", link)

    killed_child(run_route)

    assert not target.exists()
    assert kept_copies(repo)[0].read_text() == "local\n"


# -- step 4: the answer --------------------------------------------------------


def two_overlaps(repo: Path) -> None:
    worktree = make_task(repo, f__txt="task\n")
    _commit(worktree, "g.txt", "task\n")
    (repo / "f.txt").write_text("local\n")
    (repo / "g.txt").write_text("local\n")


@pytest.mark.parametrize("failing", [["g.txt"], ["f.txt", "g.txt"]])
def test_a_refused_file_answers_409_with_names_and_the_kept_place(
    repo: Path, failing: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    two_overlaps(repo)
    stub_ai(
        monkeypatch,
        lambda path: {"success": False, "error": "no answer"}
        if path in failing
        else None,
    )

    result = run_route()

    assert result.status_code == 409
    answer = body(result)
    merged = [name for name in ("f.txt", "g.txt") if name not in failing]
    assert answer["data"]["resolved"] == merged
    assert list(failures(result)) == failing
    for name in failing:
        assert f"{name}: no answer" in answer["error"]
    assert f"Merged: {', '.join(merged) or 'none'}. " in answer["error"]
    assert answer["data"]["keptIn"] in answer["error"]
    assert answer["data"]["message"]


def test_all_merged_answers_with_the_kept_place(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    two_overlaps(repo)
    stub_ai(monkeypatch)

    result = run_route()

    assert result["success"] is True
    assert result["data"]["failed"] == []
    assert (repo / result["data"]["keptIn"] / "g.txt").read_text() == "local\n"


def test_a_name_that_is_not_utf8_can_be_answered(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = os.fsdecode(b"caf\xe9.txt")
    worktree = make_task(repo)
    _commit(worktree, name, "task\n")
    (repo / name).write_text("local\n")
    stub_ai(monkeypatch, lambda _path: {"success": True, "content": "merged\n"})

    answer = run_route()

    assert answer["data"]["resolved"] == ["caf\\udce9.txt"]
    json.dumps(answer, ensure_ascii=False).encode()
    assert (repo / name).read_text() == "merged\n"
