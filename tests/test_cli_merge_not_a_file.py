"""#2416: a changed path that is not a regular file does not stop the smart merge."""
# mypy: disable-error-code="no-untyped-call,attr-defined"

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from merge.file_evolution.tracker import FileEvolutionTracker  # noqa: E402
from merge.timeline_tracker import FileTimelineTracker  # noqa: E402
from merge.types import compute_content_hash  # noqa: E402
from test_cli_merge_keeps_changes import (
    SPEC,
    _commit,
    _git,
    _isolated_git,
    _merge,
    _repo,
    _stub_ai,
    _task,
    snapshot,
    ws_merge,
)

# An autouse fixture: importing it is what applies it here.
__all__ = ["_isolated_git"]


def _file_to_directory(tmp_path: Path) -> tuple[Path, Path]:
    repo = _repo(tmp_path, f="file\n")
    build = _task(repo, delete=["f"])
    (build / "f").mkdir()
    _commit(build, "directory", **{"f/a.txt": "a\n", "app.txt": "task\n"})
    return repo, build


@pytest.mark.parametrize("diverged", [False, True], ids=["clean", "diverged"])
def test_directory_in_place_of_a_file_reaches_the_smart_merge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    diverged: bool,
) -> None:
    repo, _ = _file_to_directory(tmp_path)
    if diverged:
        _commit(repo, "main moves", **{"app.txt": "main\n"})
    _stub_ai(monkeypatch)
    before = snapshot(repo)

    # With a conflict, the AI path will not write under what is still a file.
    assert _merge(repo, "existing") is not diverged

    out = capsys.readouterr().out
    assert "Smart merge error" not in out
    if diverged:
        assert "merge refused" in out and "f/a.txt" in out
        assert snapshot(repo) == before
    else:
        assert (repo / "f" / "a.txt").read_text() == "a\n"


def _submodule(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A real submodule ``sub``, checked out in the task worktree and repinned."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "config", "user.email", "test@example.invalid")
    _git(origin, "config", "user.name", "Test User")
    _commit(origin, "one", **{"lib.txt": "one\n"})
    repo = _repo(tmp_path)
    allow = ("-c", "protocol.file.allow=always")
    _git(repo, *allow, "submodule", "add", "-q", str(origin), "sub")
    _git(repo, "commit", "-qm", "submodule")

    build = _task(repo, **{"new.txt": "new\n"})
    _git(build, *allow, "submodule", "update", "--init", "-q")
    for root, text in ((build, "task"), (repo, "base")):
        sub = root / "sub"
        _git(sub, "config", "user.email", "test@example.invalid")
        _git(sub, "config", "user.name", "Test User")
        _commit(sub, text, **{"lib.txt": f"{text}\n"})
        _git(root, "add", "--", "sub")
        _git(root, "commit", "-qm", f"repin: {text}")
    return repo, build, origin


def test_changed_submodule_is_left_for_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, build, _ = _submodule(tmp_path)
    assert (build / "sub" / "lib.txt").is_file()
    kept = _git(repo, "ls-files", "-s", "--", "sub")
    _stub_ai(monkeypatch)
    results = []
    resolve = ws_merge._resolve_git_conflicts_with_ai

    def record(*args, **kwargs):
        results.append(resolve(*args, **kwargs))
        return results[-1]

    monkeypatch.setattr(ws_merge, "_resolve_git_conflicts_with_ai", record)

    assert _merge(repo, "existing") is False

    assert "Smart merge error" not in capsys.readouterr().out
    assert [c["file"] for c in results[0]["remaining_conflicts"]] == ["sub"]
    assert _git(repo, "ls-files", "-s", "--", "sub") == kept


LINKS = {"to-file": "other.txt", "to-directory": "d", "broken": "nowhere"}


@pytest.mark.parametrize("diverged", [False, True], ids=["clean", "diverged"])
@pytest.mark.parametrize("target", LINKS.values(), ids=LINKS)
def test_a_link_changed_by_the_task_is_merged_as_a_link(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    target: str,
    diverged: bool,
) -> None:
    repo = _repo(tmp_path, **{"d/x.txt": "x\n"})
    (repo / "link").symlink_to("gone.txt")
    _git(repo, "add", "--", "link")
    _git(repo, "commit", "-qm", "link")
    build = _task(repo, **{"app.txt": "task\n"})
    (build / "link").unlink()
    (build / "link").symlink_to(target)
    _git(build, "commit", "-qam", "repoint")
    if diverged:
        _commit(repo, "main moves", **{"app.txt": "main\n"})
    _stub_ai(monkeypatch)

    before = snapshot(repo)

    # With a conflict, the AI path refuses to write a link (#2380).
    assert _merge(repo, "existing") is not diverged

    assert "Smart merge error" not in capsys.readouterr().out
    if diverged:
        assert snapshot(repo) == before
    else:
        assert (repo / "link").is_symlink()
        assert str((repo / "link").readlink()) == target


def test_refresh_and_timeline_capture_pass_over_a_directory(tmp_path: Path) -> None:
    repo, build = _file_to_directory(tmp_path)

    tracker = FileEvolutionTracker(repo)
    tracker.capture_baselines(SPEC, files=["f", "app.txt"])
    tracker.refresh_from_git(SPEC, build, target_branch="main")
    # "f" is a directory now: recorded as deleted, and the files after it too.
    for name, text in (("f", ""), ("app.txt", "task\n")):
        snap = tracker.get_file_evolution(name).get_task_snapshot(SPEC)
        assert snap.content_hash_after == compute_content_hash(text), name

    timeline = FileTimelineTracker(repo)
    seen: list[str] = []
    timeline.on_task_worktree_change = lambda _task_id, name, _content: seen.append(
        name
    )
    timeline.capture_worktree_state(SPEC, build)
    # A file listed after the directory: capture logs errors, it does not raise.
    assert "f/a.txt" in seen
    assert timeline.git.get_worktree_file_content(SPEC, "f") == ""


def test_refresh_reads_a_link_to_a_file_as_its_target(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "link").symlink_to("gone.txt")
    _git(repo, "add", "--", "link")
    _git(repo, "commit", "-qm", "link")
    build = _task(repo, **{"app.txt": "task\n"})
    (build / "link").unlink()
    (build / "link").symlink_to("other.txt")
    _git(build, "commit", "-qam", "repoint")

    tracker = FileEvolutionTracker(repo)
    tracker.capture_baselines(SPEC, files=["link"])
    tracker.refresh_from_git(SPEC, build, target_branch="main")
    snap = tracker.get_file_evolution("link").get_task_snapshot(SPEC)
    assert snap.content_hash_after == compute_content_hash("other\n")


@pytest.mark.parametrize("known", [True, False], ids=["changed", "new"])
@pytest.mark.parametrize("target", ["d", "app.txt"], ids=["to-directory", "to-file"])
@pytest.mark.parametrize("linker", ["task", "base"])
def test_a_link_changed_on_both_sides_is_left_for_the_user(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    linker: str,
    target: str,
    known: bool,
) -> None:
    repo = _repo(tmp_path, **{"d/x.txt": "x\n"}, **({"l": "one\n"} if known else {}))
    build = _task(repo, **{"app.txt": "task\n"})
    link, other = (build, repo) if linker == "task" else (repo, build)
    (link / "l").unlink(missing_ok=True)
    (link / "l").symlink_to(target)
    _git(link, "add", "--", "l")
    _git(link, "commit", "-qm", "link")
    _commit(other, "file", l="two\n")
    _commit(repo, "base", **{"app.txt": "base\n"})
    kept = _git(repo, "ls-files", "-s", "--", "l")
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False

    # A link on the base is refused before that, as a path not safe to write.
    reason = "a symbolic link changed on both sides" if linker == "task" else "not safe"
    assert reason in capsys.readouterr().out
    assert _git(repo, "ls-files", "-s", "--", "l") == kept
    assert (repo / "l").is_symlink() is (linker == "base")


@pytest.mark.parametrize("target", ["d", "app.txt"], ids=["to-directory", "to-file"])
def test_a_link_in_place_of_a_file_the_base_renamed_is_left_for_the_user(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    target: str,
) -> None:
    text = "one\ntwo\nthree\n"
    repo = _repo(tmp_path, **{"d/x.txt": "x\n", "l": text})
    build = _task(repo, **{"app.txt": "task\n"})
    (build / "l").unlink()
    (build / "l").symlink_to(target)
    _git(build, "commit", "-qam", "link")
    _git(repo, "mv", "l", "l2")
    _git(repo, "commit", "-qm", "rename")
    _commit(repo, "base", **{"app.txt": "base\n"})
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False

    assert "l: a symbolic link changed on both sides" in capsys.readouterr().out
    assert (repo / "l2").read_text() == text
    assert not (repo / "l").exists()


def test_a_new_link_is_not_mapped_through_an_unrelated_rename(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _repo(tmp_path)
    build = _task(repo, **{"app.txt": "task\n"})
    (build / "l").symlink_to("app.txt")
    _git(build, "add", "--", "l")
    _git(build, "commit", "-qm", "link")
    _commit(repo, "base", **{"app.txt": "base\n", "l": "one\ntwo\nthree\n"})
    _git(repo, "mv", "l", "l2")
    _git(repo, "commit", "-qm", "rename")
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is True

    assert "symbolic link changed on both sides" not in capsys.readouterr().out
    assert (repo / "l").is_symlink()
    assert (repo / "l2").read_text() == "one\ntwo\nthree\n"


@pytest.mark.parametrize("dirty", [False, True], ids=["clean", "renamed-file-edited"])
def test_a_new_file_never_lands_in_a_file_the_base_renamed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dirty: bool
) -> None:
    text = "one\ntwo\nthree\n"
    repo = _repo(tmp_path)
    _task(repo, **{"l": "task\n"})
    _commit(repo, "add", **{"l": text})
    _git(repo, "mv", "l", "l2")
    _git(repo, "commit", "-qm", "rename")
    _commit(repo, "another", **{"l": "base\n"})
    if dirty:
        text += "local\n"
        (repo / "l2").write_text(text)
    _stub_ai(monkeypatch)

    _merge(repo, "existing")

    assert (repo / "l2").read_text() == text
    assert _git(repo, "diff", "--cached", "--name-only").split() in ([], ["l"])
