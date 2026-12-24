"""#2411: a file one side deleted and the other changed is left for the user."""
# mypy: disable-error-code="no-untyped-call,attr-defined"

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_cli_merge_keeps_changes import (  # noqa: F401 - fixture
    _commit,
    _git,
    _isolated_git,
    _merge,
    _repo,
    _stub_ai,
    _task,
    ws_merge,
)

TEXT = "".join(f"line {i}\n" for i in range(20))


def _run(repo: Path, monkeypatch: pytest.MonkeyPatch):
    """Merge; return (success, remaining conflicts of the AI merge route)."""
    _stub_ai(monkeypatch)
    resolve = ws_merge._resolve_git_conflicts_with_ai
    results = []

    def record(*args, **kwargs):
        results.append(resolve(*args, **kwargs))
        return results[-1]

    monkeypatch.setattr(ws_merge, "_resolve_git_conflicts_with_ai", record)
    ok = _merge(repo, "existing")
    assert results, "the AI merge route was not reached"
    return ok, results[0].get("remaining_conflicts", [])


@pytest.mark.parametrize("name", ["f.txt", "uv.lock"])
@pytest.mark.parametrize("deleter", ["task", "base"])
def test_delete_against_change_is_left_for_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deleter: str, name: str
) -> None:
    repo = _repo(tmp_path, **{name: TEXT})
    if deleter == "task":
        _task(repo, delete=[name])
        _commit(repo, "base edits", **{name: TEXT + "base\n"})
        reason = "deleted by the task, changed on the base"
    else:
        _task(repo, **{name: TEXT + "task\n"})
        _git(repo, "rm", "-q", "--", name)
        _git(repo, "commit", "-qm", "base deletes")
        reason = "deleted on the base, changed by the task"
    kept = _git(repo, "ls-files", "-s", "--", name)

    ok, remaining = _run(repo, monkeypatch)

    assert ok is False
    assert [(c["file"], c["reason"]) for c in remaining] == [(name, reason)]
    assert _git(repo, "ls-files", "-s", "--", name) == kept
    assert _git(repo, "status", "--porcelain", "--", name) == ""
    assert (repo / name).exists() is (deleter == "task")


@pytest.mark.parametrize("edit", [True, False], ids=["edited", "moved-only"])
def test_task_delete_of_a_file_the_base_renamed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edit: bool
) -> None:
    repo = _repo(tmp_path, **{"f.txt": TEXT})
    _task(repo, delete=["f.txt"])
    _git(repo, "mv", "f.txt", "g.txt")
    _commit(repo, "base renames", **{"g.txt": TEXT + ("base\n" if edit else "")})

    ok, remaining = _run(repo, monkeypatch)

    assert ok is False
    assert [c["file"] for c in remaining] == ["f.txt"]
    assert (repo / "g.txt").read_text().startswith(TEXT)
    assert _git(repo, "status", "--porcelain", "--", "g.txt") == ""


def test_base_delete_after_rename_is_a_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, **{"f.txt": TEXT})
    _task(repo, **{"f.txt": TEXT + "task\n"})
    _git(repo, "mv", "f.txt", "g.txt")
    _git(repo, "commit", "-qm", "base renames")
    _git(repo, "rm", "-q", "--", "g.txt")
    _git(repo, "commit", "-qm", "then deletes")

    ok, remaining = _run(repo, monkeypatch)

    assert ok is False
    assert [c["file"] for c in remaining] == ["f.txt"]
    assert not (repo / "g.txt").exists()
    assert not (repo / "f.txt").exists()


def test_task_delete_of_a_file_the_base_moved_in_two_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, **{"f.txt": TEXT})
    _task(repo, delete=["f.txt"], **{"app.txt": "task\n"})
    _git(repo, "rm", "-q", "--", "f.txt")
    _git(repo, "commit", "-qm", "base removes")
    _commit(repo, "base adds elsewhere", **{"g.txt": TEXT + "base\n"})
    _commit(repo, "base edits", **{"app.txt": "base\n"})

    ok, remaining = _run(repo, monkeypatch)

    assert ok is False
    assert ("f.txt", "deleted by the task, changed on the base") in [
        (c["file"], c["reason"]) for c in remaining
    ]
    assert (repo / "g.txt").read_text() == TEXT + "base\n"


def test_task_delete_of_a_file_the_base_made_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, **{"f.txt": TEXT})
    _task(repo, delete=["f.txt"])
    _git(repo, "update-index", "--chmod=+x", "f.txt")
    (repo / "f.txt").chmod(0o755)
    _git(repo, "commit", "-qm", "base chmod")

    ok, remaining = _run(repo, monkeypatch)

    assert ok is False
    assert [c["file"] for c in remaining] == ["f.txt"]
    assert (repo / "f.txt").exists()


@pytest.mark.parametrize("ref", ["merge-base", "base"])
def test_a_failed_listing_is_left_for_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ref: str
) -> None:
    repo = _repo(tmp_path, **{"f.txt": TEXT})
    _task(repo, **{"f.txt": TEXT + "task\n"})
    _git(repo, "rm", "-q", "--", "f.txt")
    _git(repo, "commit", "-qm", "base deletes")
    run = subprocess.run

    def broken(cmd, *args, **kwargs):
        # the merge-base is asked by id, the base by branch name
        if "ls-tree" in cmd and (cmd[3] == "main") == (ref == "base"):
            if not cmd[3].startswith("aifactory/"):
                return subprocess.CompletedProcess(cmd, 128, "", "fatal")
        return run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", broken)

    ok, remaining = _run(repo, monkeypatch)

    assert ok is False
    assert [c["reason"] for c in remaining] == [
        "git could not list it, so it was not applied"
    ]
    assert not (repo / "f.txt").exists()


@pytest.mark.parametrize("deleter", ["task", "base", "both"])
def test_delete_of_an_untouched_file_is_a_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deleter: str
) -> None:
    repo = _repo(tmp_path)
    delete = ["gone.txt"] if deleter != "base" else []
    _task(repo, delete=delete, **{"app.txt": "task\n"})
    if deleter != "task":
        _git(repo, "rm", "-q", "--", "gone.txt")
        _git(repo, "commit", "-qm", "base deletes")
    _commit(repo, "base edits", **{"app.txt": "base\n"})

    ok, remaining = _run(repo, monkeypatch)

    assert ok is True
    assert remaining == []
    assert not (repo / "gone.txt").exists()


def test_task_edit_of_a_file_the_base_moved_in_two_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, **{"f.txt": TEXT})
    _task(repo, **{"f.txt": TEXT + "task\n", "app.txt": "task\n"})
    _git(repo, "rm", "-q", "--", "f.txt")
    _git(repo, "commit", "-qm", "base removes")
    _commit(repo, "base adds elsewhere", **{"g.txt": TEXT})
    _commit(repo, "base edits", **{"app.txt": "base\n"})

    ok, remaining = _run(repo, monkeypatch)

    assert ok is False
    assert ("f.txt", "moved on the base, changed by the task") in [
        (c["file"], c["reason"]) for c in remaining
    ]
    assert not (repo / "f.txt").exists()


def test_a_name_that_looks_like_git_magic_can_be_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = ":(x)f.txt"
    monkeypatch.setenv("GIT_LITERAL_PATHSPECS", "1")
    repo = _repo(tmp_path, **{name: TEXT})
    _task(repo, delete=[name])
    _commit(repo, "base edits", **{name: TEXT + "base\n"})
    monkeypatch.delenv("GIT_LITERAL_PATHSPECS")

    ok, remaining = _run(repo, monkeypatch)

    assert ok is False
    assert (name, "deleted by the task, changed on the base") in [
        (c["file"], c["reason"]) for c in remaining
    ]


def test_a_file_deleted_on_both_sides_may_become_a_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, **{"f": TEXT})
    _task(repo, delete=["f"], **{"app.txt": "task\n"})
    _git(repo, "rm", "-q", "--", "f")
    _commit(repo, "base deletes", **{"app.txt": "base\n"})
    _commit(repo, "base adds a directory", **{"f/a.txt": "new\n"})

    _ok, remaining = _run(repo, monkeypatch)

    assert "f" not in [c["file"] for c in remaining]
    assert (repo / "f/a.txt").read_text() == "new\n"


@pytest.mark.parametrize("task_deletes", [True, False], ids=["deleted", "edited"])
def test_a_rename_the_base_took_back_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, task_deletes: bool
) -> None:
    repo = _repo(tmp_path, **{"f.txt": TEXT})
    edit = {} if task_deletes else {"f.txt": TEXT + "task\n"}
    _task(
        repo, delete=["f.txt"] if task_deletes else [], **{"app.txt": "task\n"}, **edit
    )
    _commit(repo, "base edits", **{"app.txt": "base\n"})
    _git(repo, "mv", "f.txt", "g.txt")
    _git(repo, "commit", "-qm", "base renames")
    _git(repo, "rm", "-q", "--", "g.txt")
    _git(repo, "commit", "-qm", "base removes")
    _commit(repo, "base writes it again", **{"f.txt": "base\n" + TEXT})

    _ok, remaining = _run(repo, monkeypatch)

    assert not (repo / "g.txt").exists()
    lost = ("f.txt", "deleted by the task, changed on the base")
    assert (lost in [(c["file"], c["reason"]) for c in remaining]) is task_deletes
    if task_deletes:
        assert (repo / "f.txt").read_text() == "base\n" + TEXT
    else:
        assert "deleted" not in str(remaining)
