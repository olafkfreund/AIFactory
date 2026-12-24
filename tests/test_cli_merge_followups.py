"""#2384: follow-ups to the command-line merge of #2380."""

# The imported #2380 test helpers are not annotated.
# mypy: disable-error-code="no-untyped-call,attr-defined"

import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_cli_merge_keeps_changes import (
    BRANCH,
    _commit,
    _diverged,
    _git,
    _isolated_git,
    _merge,
    _refused,
    _repo,
    _stub_ai,
    _task,
    _write,
    ws_merge,
)

# The autouse fixture is used by pytest, by name.
__all__ = ["_isolated_git"]

BLOB = b"\x89PNG\r\n\x1a\n\x00\xff"


def _task_commit(build: Path) -> None:
    """Commit on the task branch whatever was just put into its worktree."""
    _git(build, "add", "-A")
    _git(build, "commit", "-qm", "task bytes")


def test_ai_path_copies_files_byte_for_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _diverged(tmp_path, **{"old.bin": "old\n"})
    build = repo / ".aifactory" / "worktrees" / "tasks" / "001-feature"
    (build / "old.bin").write_bytes(BLOB)
    (build / "new.bin").write_bytes(BLOB)
    (build / "crlf.txt").write_bytes(b"a\r\nb\r\n")
    (build / "run.sh").write_text("#!/bin/sh\n")
    (build / "run.sh").chmod(0o755)
    (build / "link").symlink_to("other.txt")
    _task_commit(build)
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\ntouch hook-ran\n")
    hook.chmod(0o755)
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is True

    assert (repo / "old.bin").read_bytes() == BLOB
    assert (repo / "new.bin").read_bytes() == BLOB
    assert (repo / "crlf.txt").read_bytes() == b"a\r\nb\r\n"
    assert os.access(repo / "run.sh", os.X_OK)
    assert (repo / "link").readlink() == Path("other.txt")
    assert not (repo / "hook-ran").exists()
    paths = ["old.bin", "new.bin", "crlf.txt", "run.sh", "link"]
    assert _git(repo, "diff", "--cached", BRANCH, "--", *paths) == ""


def test_ai_path_applies_a_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _diverged(tmp_path, **{"old.txt": "same content\n"})
    build = repo / ".aifactory" / "worktrees" / "tasks" / "001-feature"
    _git(build, "mv", "old.txt", "moved.txt")
    _task_commit(build)
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is True

    assert not (repo / "old.txt").exists()
    assert (repo / "moved.txt").read_text() == "same content\n"


def test_ai_path_reports_a_binary_it_cannot_move(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    lines = "".join(f"line {i}\n" for i in range(20))
    repo = _diverged(tmp_path, **{"data.bin": lines})
    build = repo / ".aifactory" / "worktrees" / "tasks" / "001-feature"
    (build / "data.bin").write_bytes(BLOB)
    _task_commit(build)
    _git(repo, "mv", "data.bin", "moved.bin")
    _git(repo, "commit", "-qm", "base renames it")
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False
    assert (repo / "moved.bin").read_text() == lines
    out = capsys.readouterr().out
    assert "require manual resolution" in out and "data.bin" in out


def test_local_changes_reads_only_the_asked_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path)
    calls: list[list[str]] = []
    real = ws_merge.subprocess.run

    def spy(argv: list[str], *args: Any, **kwargs: Any) -> Any:
        calls.append(argv)
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(ws_merge.subprocess, "run", spy)
    assert ws_merge._local_changes(repo, ["app.txt"]) == []
    listed = [argv for argv in calls if "ls-files" in argv]
    assert listed and all(argv[-2:] == ["--", "app.txt"] for argv in listed)


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_local_changes_sees_a_flag_on_a_name_with_a_carriage_return(
    tmp_path: Path, flag: str
) -> None:
    name = "a\rb.txt"
    repo = _repo(tmp_path, **{name: "one\n"})
    _git(repo, "update-index", flag, "--", name)
    _write(repo, name, "mine\n")
    assert ws_merge._local_changes(repo, [name]) == [name]


@pytest.mark.parametrize("entry", ["worktree", "existing"])
def test_flagged_name_with_a_carriage_return_is_read_as_it_is(
    tmp_path: Path, entry: str
) -> None:
    name = "a\rb.txt"
    repo = _repo(tmp_path, **{name: "one\n"})
    _task(repo, **{"new.txt": "new\n"})
    _git(repo, "update-index", "--assume-unchanged", "--", name)

    assert _merge(repo, entry) is True


def test_flagged_and_edited_name_with_a_carriage_return_is_refused(
    tmp_path: Path,
) -> None:
    name = "a\rb.txt"
    repo = _repo(tmp_path, **{name: "one\n"})
    _task(repo, **{"new.txt": "new\n"})
    _git(repo, "update-index", "--assume-unchanged", "--", name)
    _write(repo, name, "mine\n")
    _refused(repo, "existing")


@pytest.mark.parametrize("entry", ["worktree", "existing"])
def test_git_too_old_for_the_merge_check_is_named(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    entry: str,
) -> None:
    repo = _diverged(tmp_path)  # a conflict, so the AI path would be tempting
    real = shutil.which("git")
    fake = tmp_path / "bin" / "git"
    fake.parent.mkdir()
    # git < 2.38 has no merge-tree --write-tree and exits with a usage error.
    fake.write_text(
        '#!/bin/sh\nfor a in "$@"; do [ "$a" = --write-tree ] && exit 129; done\n'
        f'exec "{real}" "$@"\n'
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    _stub_ai(monkeypatch)

    _refused(repo, entry)
    assert "git 2.38 or newer" in capsys.readouterr().out


def test_ai_path_keeps_a_file_whose_required_filter_is_pinned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    attrs = "a.bin filter=x\n"
    repo = _diverged(tmp_path, **{"a.bin": "old\n", ".gitattributes": attrs})
    build = repo / ".aifactory" / "worktrees" / "tasks" / "001-feature"
    _write(build, "a.bin", "task\n")
    _task_commit(build)
    # What `git lfs install` sets up: the smudge is pinned away, required stays.
    for key, value in (("smudge", "cat"), ("clean", "cat"), ("required", "true")):
        _git(repo, "config", "--global", f"filter.x.{key}", value)
    os.utime(repo / "a.bin", (1_000_000_000, 1_000_000_000))  # not racy-clean
    _git(repo, "update-index", "--refresh")
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False
    assert (repo / "a.bin").read_text() == "old\n"
    assert "filter x failed" in capsys.readouterr().out


def test_ai_path_runs_no_content_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attrs = "a.bin filter=m\n"
    repo = _diverged(tmp_path, **{"a.bin": "old\n", ".gitattributes": attrs})
    build = repo / ".aifactory" / "worktrees" / "tasks" / "001-feature"
    _write(build, "a.bin", "task\n")
    _task_commit(build)
    marker = tmp_path / "filter-ran"
    _git(repo, "config", "--global", "filter.m.smudge", f"touch '{marker}'; cat")
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is True
    assert (repo / "a.bin").read_text() == "task\n"
    assert not marker.exists()


@pytest.mark.parametrize("change", ["deleted", "modified", "both modified"])
def test_ai_path_reports_a_name_git_quotes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    name = "caf\u00e9.txt"
    repo = _diverged(tmp_path, **{name: "one\ntwo\nthree\nfour\nfive\n"})
    build = repo / ".aifactory" / "worktrees" / "tasks" / "001-feature"
    if change == "deleted":
        _git(build, "rm", "-q", "--", name)
    else:
        _write(build, name, "one\ntwo\nthree\nfour\ntask\n")
    _task_commit(build)
    if change == "both modified":
        _commit(repo, "base edits it", **{name: "base\ntwo\nthree\nfour\nfive\n"})
    before = (repo / name).read_text()
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False
    assert (repo / name).read_text() == before


@pytest.mark.parametrize("task_had_the_folder", [False, True])
def test_ai_path_keeps_a_folder_the_base_filled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, task_had_the_folder: bool
) -> None:
    files = {"d/x.txt": "x\n"} if task_had_the_folder else {}
    repo = _diverged(tmp_path, **files)
    build = repo / ".aifactory" / "worktrees" / "tasks" / "001-feature"
    if task_had_the_folder:
        _git(build, "rm", "-qr", "--", "d")
    _write(build, "d", "a file\n")
    _task_commit(build)
    _commit(repo, "base fills the folder", **{"d/extra.txt": "extra\n"})
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False
    assert (repo / "d" / "extra.txt").read_text() == "extra\n"
    assert _git(repo, "status", "--porcelain", "--", "d/extra.txt") == ""


LINES = "one\ntwo\nthree\nfour\nfive\n"


def _base_renames(tmp_path: Path, new_name: str, change: str) -> Path:
    """The task deletes or changes old.txt; the base branch renames it."""
    repo = _diverged(tmp_path, **{"old.txt": LINES})
    build = repo / ".aifactory" / "worktrees" / "tasks" / "001-feature"
    if change == "deleted":
        _git(build, "rm", "-q", "--", "old.txt")
    else:
        _write(build, "old.txt", "" if change == "emptied" else LINES + "task\n")
    _task_commit(build)
    _git(repo, "mv", "old.txt", new_name)
    _git(repo, "commit", "-qm", "base renames it")
    return repo


@pytest.mark.parametrize("change", ["deleted", "modified"])
def test_ai_path_reports_a_base_rename_to_a_name_git_quotes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    name = "caf\u00e9.txt"
    repo = _base_renames(tmp_path, name, change)
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False
    assert (repo / name).read_text() == LINES
    assert not [p.name for p in repo.iterdir() if '"' in p.name]


def test_ai_path_applies_an_emptied_file_the_base_renamed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _base_renames(tmp_path, "moved.txt", "emptied")
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is True
    assert (repo / "moved.txt").read_bytes() == b""


def test_ai_path_reports_a_renamed_file_it_cannot_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _base_renames(tmp_path, "moved.txt", "modified")
    real = ws_merge._get_file_content_from_ref

    def unread(project_dir: Path, ref: str, path: str) -> str | None:
        if ref == BRANCH and path == "old.txt":
            return None
        return real(project_dir, ref, path)

    monkeypatch.setattr(ws_merge, "_get_file_content_from_ref", unread)
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False
    assert (repo / "moved.txt").read_text() == LINES


def test_ai_path_reports_a_file_the_base_renamed_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _base_renames(tmp_path, "mid.txt", "modified")
    _git(repo, "mv", "mid.txt", "final.txt")
    _git(repo, "commit", "-qm", "base renames it again")
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False
    assert (repo / "final.txt").read_text() == LINES
    assert not (repo / "mid.txt").exists()


def test_ai_path_reports_an_emptied_file_the_base_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _base_renames(tmp_path, "moved.txt", "emptied")
    _commit(repo, "base changes it", **{"moved.txt": LINES + "base\n"})
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False
    assert (repo / "moved.txt").read_text() == LINES + "base\n"


@pytest.mark.parametrize(
    ("emptied_by", "renamed"), [("task", False), ("base", False), ("base", True)]
)
def test_ai_path_sends_an_emptied_and_edited_file_to_the_conflict_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, emptied_by: str, renamed: bool
) -> None:
    repo = _diverged(tmp_path, **{"old.txt": LINES})
    build = repo / ".aifactory" / "worktrees" / "tasks" / "001-feature"
    ours, theirs = LINES + "base\n", ""
    if emptied_by == "base":
        ours, theirs = "", LINES + "task\n"
    _write(build, "old.txt", theirs)
    _task_commit(build)
    name = "moved.txt" if renamed else "old.txt"
    if renamed:
        _git(repo, "mv", "old.txt", name)
        _git(repo, "commit", "-qm", "base renames it")
    _commit(repo, "base changes it", **{name: ours})
    seen: list[tuple[str, str, str]] = []

    async def resolve(tasks: list[Any], **_kwargs: Any) -> list[Any]:
        seen.extend((t.file_path, t.main_content, t.worktree_content) for t in tasks)
        return []

    monkeypatch.setattr(ws_merge, "_run_parallel_merges", resolve)
    _merge(repo, "existing")

    assert (name, ours, theirs) in seen
    assert (repo / name).read_text() == ours
