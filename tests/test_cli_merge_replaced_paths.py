"""#2419: a submodule only the task moved, and a file the task made a folder."""
# mypy: disable-error-code="no-untyped-call,attr-defined"

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_cli_merge_keeps_changes import (
    SPEC,
    WorktreeManager,
    _commit,
    _git,
    _isolated_git,
    _merge,
    _repo,
    _stub_ai,
    _task,
    _write,
    snapshot,
    ws_merge,
)
from test_cli_merge_not_a_file import _submodule


def _worktree(repo: Path) -> Path:
    return Path(WorktreeManager(repo, base_branch="main").get_worktree_info(SPEC).path)


# An autouse fixture: importing it is what applies it here.
__all__ = ["_isolated_git"]


def _printed_command(out: str) -> str:
    """The command the merge told the user to run."""
    return re.sub(r"\x1b\[[0-9;]*m", "", out).split("run: ", 1)[1].split("\n")[0]


def _run_printed(repo: Path, command: str, env: dict[str, str] | None = None) -> bool:
    """Run the printed ``a && b || (c && d)`` as a shell would, without one."""

    def ok(leg: str) -> bool:
        argv = shlex.split(leg)
        return subprocess.run(argv, cwd=repo, env=env, check=False).returncode == 0

    return any(
        all(ok(leg) for leg in part.removeprefix("(").removesuffix(")").split(" && "))
        for part in command.split(" || ")
    )


def _run_as_the_user(repo: Path, command: str) -> None:
    # The test's remote is a local folder, which git's submodule clone refuses
    # by default. Allowed here only, in this one environment.
    env = {
        **os.environ,
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "protocol.file.allow",
        "GIT_CONFIG_VALUE_0": "always",
    }
    assert _run_printed(repo, command, env)


def _moved_only_by_the_task(tmp_path: Path, name: str = "sub") -> tuple[Path, str]:
    """A real submodule the task repinned; ``app.txt`` conflicts."""
    repo, build, _ = _submodule(tmp_path, name)
    # Take the base's own repin back out: only the task moved it.
    _git(repo, "reset", "-q", "--hard", "HEAD~1")
    _git(repo / name, "checkout", "-q", "HEAD~1")
    _commit(build, "task edits", **{"app.txt": "task\n"})
    _commit(repo, "base edits", **{"app.txt": "base\n"})
    return repo, _git(build, "rev-parse", f"HEAD:{name}").strip()


def test_a_submodule_moved_by_the_task_is_taken_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, new = _moved_only_by_the_task(tmp_path)
    old = _git(repo / "sub", "rev-parse", "HEAD")
    # The user already has the commit, as after a fetch from a remote.
    _git(
        repo / "sub",
        "fetch",
        "-q",
        str(_worktree(repo) / "sub"),
        f"{new}:refs/heads/have",
    )
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is True

    assert _git(repo, "ls-files", "-s", "--", "sub").split()[1] == new
    # The submodule's own folder is not touched.
    assert _git(repo / "sub", "rev-parse", "HEAD") == old
    assert (repo / "sub" / "lib.txt").read_text() == "one\n"
    assert "git submodule update --init -- sub" in capsys.readouterr().out


# A space in both the folder and the submodule's name: the commands must quote.
@pytest.mark.parametrize(("folder", "name"), [(".", "sub"), ("a dir", "my sub")])
def test_a_commit_only_the_task_worktree_has_is_not_reported_as_merged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    folder: str,
    name: str,
) -> None:
    (tmp_path / folder).mkdir(exist_ok=True)
    repo, new = _moved_only_by_the_task(tmp_path / folder, name)
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False

    assert _git(repo, "ls-files", "-s", "--", name).split()[1] == new
    out = capsys.readouterr().out
    assert "Keep the task worktree" in out and "has no branch with it" in out
    _run_as_the_user(repo, _printed_command(out))
    assert _git(repo / name, "rev-parse", "HEAD").strip() == new


@pytest.mark.parametrize("state", ["deinit", "never-cloned"])
def test_an_uninitialised_submodule_gets_no_git_and_is_set_up_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    state: str,
) -> None:
    repo, new = _moved_only_by_the_task(tmp_path)
    _git(repo, "submodule", "deinit", "-q", "-f", "sub")
    if state == "never-cloned":
        shutil.rmtree(repo / ".git" / "modules" / "sub")
    assert list((repo / "sub").iterdir()) == []
    _stub_ai(monkeypatch)
    ran_in: list[str] = []
    run = subprocess.run

    def spy(*args, **kwargs):
        ran_in.append(str(kwargs.get("cwd")))
        return run(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", spy)
        assert _merge(repo, "existing") is False

    assert str(repo) in ran_in and str(repo / "sub") not in ran_in
    command = _printed_command(capsys.readouterr().out)
    assert command.startswith(
        "git submodule update --init -- sub || (test -e sub/.git && git -C sub fetch "
    )
    _run_as_the_user(repo, command)
    assert _git(repo / "sub", "rev-parse", "HEAD").strip() == new


def test_the_printed_command_never_fetches_into_the_superproject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, _ = _moved_only_by_the_task(tmp_path)
    _git(repo, "submodule", "deinit", "-q", "-f", "sub")
    shutil.rmtree(repo / ".git" / "modules" / "sub")
    _stub_ai(monkeypatch)
    assert _merge(repo, "existing") is False
    command = _printed_command(capsys.readouterr().out)
    # The clone fails here: git refuses a local remote by default.
    assert not _run_printed(repo, command)

    assert _git(repo, "for-each-ref", "refs/aifactory") == ""


def test_a_submodule_with_local_changes_is_left_alone_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, _ = _moved_only_by_the_task(tmp_path)
    (repo / "sub" / "lib.txt").write_text("mine\n")
    _stub_ai(monkeypatch)
    before = snapshot(repo)

    assert _merge(repo, "existing") is False

    assert snapshot(repo) == before
    assert "\n  sub\n" in capsys.readouterr().out


def _file_to_folder(tmp_path: Path, mode: int = 0o644) -> Path:
    repo = _repo(tmp_path, f="file\n")
    if mode != 0o644:
        (repo / "f").chmod(mode)
        _git(repo, "commit", "-qam", "mode")
    build = _task(repo, delete=["f"])
    _commit(
        build,
        "folder",
        **{"f/a.txt": "aaa\n", "f/d/b.txt": "bbb\n", "app.txt": "task\n"},
    )
    _commit(repo, "base edits", **{"app.txt": "base\n"})
    return repo


def test_a_file_the_task_made_a_folder_is_merged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _file_to_folder(tmp_path)
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is True

    assert (repo / "f" / "a.txt").read_text() == "aaa\n"
    assert (repo / "f" / "d" / "b.txt").read_text() == "bbb\n"
    staged = _git(repo, "diff", "--cached", "--no-renames", "--name-status")
    assert staged.splitlines() == ["M\tapp.txt", "D\tf", "A\tf/a.txt", "A\tf/d/b.txt"]


def test_the_file_stays_when_a_path_under_the_folder_is_in_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _file_to_folder(tmp_path)
    _stub_ai(monkeypatch)
    check = ws_merge._check_git_conflicts

    def with_conflict(*args: object) -> dict:
        found = check(*args)
        return {
            **found,
            "conflicting_files": [*found["conflicting_files"], "f/a.txt", "f/d/b.txt"],
        }

    monkeypatch.setattr(ws_merge, "_check_git_conflicts", with_conflict)
    before = snapshot(repo)

    assert _merge(repo, "existing") is False

    assert snapshot(repo) == before


def test_the_file_stays_when_the_folder_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _file_to_folder(tmp_path, mode=0o755)
    # f/a.txt is written, then f/d/b.txt fails.
    checkout = ws_merge._checkout_from_ref

    def failing(project_dir, ref, path, pins):
        if path == "f/d/b.txt":
            raise RuntimeError("no space left")
        checkout(project_dir, ref, path, pins)

    monkeypatch.setattr(ws_merge, "_checkout_from_ref", failing)
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False

    assert (repo / "f").read_text() == "file\n"
    assert (repo / "f").stat().st_mode & 0o111
    assert _git(repo, "status", "--porcelain", "--", "f") == ""
    out = capsys.readouterr().out
    assert "f/a.txt" in out and "f/d/b.txt" in out


# These two need #2414: before it a rename arrives as one "R" entry.
@pytest.mark.parametrize("moved", ["the-file-itself", "another-file"])
def test_a_move_into_the_new_folder_is_merged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, moved: str
) -> None:
    repo = _repo(tmp_path, f="file\n", **{"x.txt": "xxx\n"})
    build = _task(repo, **{"app.txt": "task\n"})
    old = "f" if moved == "the-file-itself" else "x.txt"
    if old != "f":
        _git(build, "rm", "-q", "f")
    (build / old).rename(build / "tmp")
    (build / "f").mkdir(exist_ok=True)
    (build / "tmp").rename(build / "f" / "moved")
    _commit(build, "folder", **{"f/new": "new\n"})
    _git(build, "add", "-A")
    _git(build, "commit", "-qm", "move")
    _commit(repo, "base edits", **{"app.txt": "base\n"})
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is True

    assert (repo / "f" / "moved").read_text() == ("file\n" if old == "f" else "xxx\n")
    assert (repo / "f" / "new").read_text() == "new\n"
    assert not (repo / old).is_file()


@pytest.mark.parametrize("state", ["base-changed", "edited", "mode-changed"])
def test_a_file_that_is_not_the_tasks_to_delete_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    repo = _file_to_folder(tmp_path)
    if state == "base-changed":
        _commit(repo, "base edits f", f="base\n")
    elif state == "edited":
        (repo / "f").write_text("mine\n")
    else:
        (repo / "f").chmod(0o755)
    _stub_ai(monkeypatch)
    before = snapshot(repo)

    assert _merge(repo, "existing") is False

    assert snapshot(repo) == before


def test_the_file_stays_when_a_name_under_it_is_quoted_by_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, f="file\n")
    build = _task(repo, delete=["f"])
    _commit(build, "folder", **{"f/é.txt": "e\n", "app.txt": "task\n"})
    _commit(repo, "base edits", **{"app.txt": "base\n"})
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False

    assert (repo / "f").read_text() == "file\n"
    out = capsys.readouterr().out
    assert "not all files under it can be applied" in out


def test_the_file_and_every_new_name_stay_when_one_name_is_quoted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, f="file\n")
    build = _task(repo, delete=["f"])
    _commit(build, "folder", **{"f/a.txt": "a\n", "f/é.txt": "e\n", "app.txt": "t\n"})
    _commit(repo, "base edits", **{"app.txt": "base\n"})
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False

    assert (repo / "f").read_text() == "file\n"
    assert _git(repo, "status", "--porcelain", "--", "f") == ""
    out = capsys.readouterr().out
    assert "f/a.txt: could not replace the file f" in out
    # Neither the copy loop nor the delete loop looked at them again.
    assert "changed locally" not in out
    # The quoted name is listed once, not once more by the replacement.
    assert sum("✗" in line and "303" in line for line in out.splitlines()) == 1


def test_the_file_is_restored_when_the_first_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _file_to_folder(tmp_path)

    def failing(project_dir, ref, path, pins):
        raise RuntimeError("no space left")

    monkeypatch.setattr(ws_merge, "_checkout_from_ref", failing)
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False

    assert (repo / "f").read_text() == "file\n"
    assert _git(repo, "status", "--porcelain", "--", "f") == ""


def test_the_file_stays_when_it_changes_while_merging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _file_to_folder(tmp_path)
    check = ws_merge._local_changes

    def racing(project_dir, paths, *replaced):
        found = check(project_dir, paths, *replaced)
        if len(paths) > 1:  # the first, whole-merge check
            (project_dir / "f").write_text("mine\n")
        return found

    monkeypatch.setattr(ws_merge, "_local_changes", racing)
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False

    assert (repo / "f").read_text() == "mine\n"


# The base's ``f`` is a new file with the old content: not the task's to delete.
@pytest.mark.parametrize("edit", ["", "mine\n"], ids=["clean", "edited"])
def test_a_file_the_base_renamed_and_made_again_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edit: str
) -> None:
    repo = _file_to_folder(tmp_path)
    _git(repo, "mv", "f", "f2")
    _git(repo, "commit", "-qm", "rename")
    _commit(repo, "a new f", f="file\n")
    if edit:
        (repo / "f").write_text(edit)
    _stub_ai(monkeypatch)
    before = snapshot(repo)

    assert _merge(repo, "existing") is False

    assert snapshot(repo) == before


# _case_clash (#2414) refuses this before the file is looked at.
def test_a_folder_that_differs_only_in_case_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, f="file\n")
    build = _task(repo, delete=["f"])
    _commit(build, "folder", **{"F/x": "x\n", "app.txt": "task\n"})
    _commit(repo, "base edits", **{"app.txt": "base\n"})
    monkeypatch.setattr(ws_merge, "_ignores_case", lambda _dir: True)
    _stub_ai(monkeypatch)
    before = snapshot(repo)

    assert _merge(repo, "existing") is False

    assert snapshot(repo) == before
    assert "ignores letter case" in capsys.readouterr().out


def test_a_plainly_deleted_file_is_still_staged_as_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, f="file\n")
    build = _task(repo, delete=["f"])
    _commit(build, "task edits", **{"app.txt": "task\n"})
    _commit(repo, "base edits", **{"app.txt": "base\n"})
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is True

    staged = _git(repo, "diff", "--cached", "--name-status")
    assert staged.splitlines() == ["M\tapp.txt", "D\tf"]


# Only a regular file is swapped: a submodule's folder is never read as one.
def test_a_submodule_the_task_made_a_folder_is_not_swapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, build, _ = _submodule(tmp_path)
    _git(repo, "reset", "-q", "--hard", "HEAD~1")
    _git(repo / "sub", "checkout", "-q", "HEAD~1")
    _git(build, "rm", "-q", "-f", "sub")
    _commit(build, "folder", **{"sub/a.txt": "a\n", "app.txt": "task\n"})
    _commit(repo, "base edits", **{"app.txt": "base\n"})
    _stub_ai(monkeypatch)

    _merge(repo, "existing")

    assert "could not replace the file sub" not in capsys.readouterr().out
    assert (repo / "sub" / "lib.txt").read_text() == "one\n"


# The submodule step is for a submodule on both sides and nothing else.
@pytest.mark.parametrize("change", ["made-a-file", "made-a-submodule"])
def test_a_path_that_changes_kind_is_not_taken_over_as_a_submodule(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    change: str,
) -> None:
    repo, build, _ = _submodule(tmp_path)
    _git(repo, "reset", "-q", "--hard", "HEAD~1")
    _git(repo / "sub", "checkout", "-q", "HEAD~1")
    name = "sub"
    if change == "made-a-file":
        _git(build, "rm", "-q", "-f", "sub")
        _commit(build, "file", sub="file\n")
    else:
        name = "plain"
        _commit(repo, "a file", **{name: "new\n"})
        _git(build, "reset", "-q", "--hard", "main")
        _git(build, "rm", "-q", name)
        commit = _git(repo, "rev-parse", "HEAD").strip()
        _git(build, "update-index", "--add", "--cacheinfo", f"160000,{commit},{name}")
        _git(build, "commit", "-qm", "gitlink")
    _commit(build, "task edits", **{"app.txt": "task\n"})
    _commit(repo, "base edits", **{"app.txt": "base\n"})
    _stub_ai(monkeypatch)

    _merge(repo, "existing")

    out = capsys.readouterr().out
    assert "submodule moved" not in out and "is staged, but" not in out
