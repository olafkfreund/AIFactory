"""#2414: the command-line merge of a file the task renamed."""

# The imported #2380 test helpers are not annotated.
# mypy: disable-error-code="no-untyped-call,attr-defined"

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from core.workspace.models import ParallelMergeResult, ParallelMergeTask
from test_cli_merge_keeps_changes import (
    _commit,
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

OLD = "".join(f"line {i}\n" for i in range(20))
TASK_EDIT = OLD.replace("line 18\n", "task 18\n")
BASE_EDIT = OLD.replace("line 1\n", "base 1\n")


def _rename(  # noqa: PLR0913 - one flag per thing the base can do
    tmp_path: Path,
    new: str = "new.txt",
    text: str = OLD,
    base_to: str | None = None,
    base_text: str | None = None,
    base_delete: bool = False,
    base_add: str | None = None,
) -> Path:
    """The task renames old.txt; app.txt conflicts so that the AI path runs."""
    repo = _repo(tmp_path, **{"old.txt": OLD})
    wt = _task(repo, **{"app.txt": "task\n"})
    (wt / new).parent.mkdir(parents=True, exist_ok=True)
    _git(wt, "mv", "old.txt", new)
    _write(wt, new, text)
    _git(wt, "add", "-A")
    _git(wt, "commit", "-qm", "rename")
    if base_to:
        (repo / base_to).parent.mkdir(parents=True, exist_ok=True)
        _git(repo, "mv", "old.txt", base_to)
    if base_text is not None:
        _write(repo, base_to or "old.txt", base_text)
    if base_delete:
        _git(repo, "rm", "-q", "old.txt")
    if base_add is not None:
        _write(repo, new, base_add)
    _git(repo, "add", "-A", "--", ".")
    _commit(repo, "main moves", **{"app.txt": "main\n"})
    return repo


def _read(repo: Path, name: str) -> str | None:
    path = repo / name
    return path.read_text() if path.exists() else None


@pytest.mark.parametrize(
    "new, text",
    [("new.txt", OLD), ("new.txt", TASK_EDIT), ("sub/dir/old.txt", OLD)],
    ids=["plain", "with-edit", "into-folder"],
)
def test_a_rename_is_applied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, new: str, text: str
) -> None:
    repo = _rename(tmp_path, new=new, text=text)
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is True
    assert _read(repo, "old.txt") is None
    assert _read(repo, new) == text


@pytest.mark.parametrize(
    "base_text, text", [(None, OLD), (BASE_EDIT, OLD), (BASE_EDIT, TASK_EDIT)]
)
def test_the_same_rename_on_both_sides_merges_from_the_old_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    base_text: str | None,
    text: str,
) -> None:
    repo = _rename(tmp_path, text=text, base_to="new.txt", base_text=base_text)
    sent: list[ParallelMergeTask] = []

    async def resolve(tasks: list[ParallelMergeTask], **_kwargs: object) -> list:
        sent.extend(tasks)
        return [
            ParallelMergeResult(
                file_path=t.file_path, merged_content="merged\n", success=True
            )
            for t in tasks
        ]

    monkeypatch.setattr(ws_merge, "_run_parallel_merges", resolve)

    assert _merge(repo, "existing") is True
    assert _read(repo, "old.txt") is None
    (task,) = [t for t in sent if t.file_path == "new.txt"]
    assert task.base_content == OLD
    assert task.main_content == (base_text or OLD)
    assert task.worktree_content == text


# base arguments, task text, the files the base's work must still be in
CONFLICTS = {
    "base-edited": (
        {"base_text": BASE_EDIT},
        OLD,
        {"old.txt": BASE_EDIT},
        "old.txt",
    ),
    "base-renamed-elsewhere": (
        {"base_to": "theirs.txt"},
        OLD,
        {"theirs.txt": OLD},
        "old.txt",
    ),
    "base-deleted": ({"base_delete": True}, OLD, {"old.txt": None}, "old.txt"),
    "base-deleted-with-edit": (
        {"base_delete": True},
        TASK_EDIT,
        {"old.txt": None},
        "old.txt",
    ),
}


@pytest.mark.parametrize("case", CONFLICTS)
def test_the_base_work_is_never_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    base, text, kept, named = CONFLICTS[case]
    repo = _rename(tmp_path, text=text, **base)
    _stub_ai(monkeypatch)
    result = ws_merge._resolve_git_conflicts_with_ai
    seen: list[str] = []

    def spy(*args: object, **kwargs: object) -> dict:
        out = result(*args, **kwargs)
        seen.extend(c["file"] for c in out.get("remaining_conflicts", []))
        return out

    monkeypatch.setattr(ws_merge, "_resolve_git_conflicts_with_ai", spy)

    assert _merge(repo, "existing") is False
    assert seen == [named]
    for name, content in kept.items():
        assert _read(repo, name) == content
    assert _git(repo, "show", "aifactory/001-feature:new.txt") == text


def test_the_base_added_the_new_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """git reports add/add: the two files go to the AI merge, old.txt goes."""
    repo = _rename(tmp_path, base_add="base file\n")
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is True
    assert _read(repo, "old.txt") is None
    assert _read(repo, "new.txt") == "merged\n"


@pytest.mark.parametrize("base_edit", [True, False], ids=["edited", "moved-only"])
def test_a_delete_and_an_unrelated_add_at_the_base_name_is_a_conflict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    base_edit: bool,
) -> None:
    repo = _repo(tmp_path, **{"old.txt": OLD})
    wt = _task(repo, **{"app.txt": "task\n"})
    _git(wt, "rm", "-q", "old.txt")
    _write(wt, "new.txt", "unrelated\n")
    _git(wt, "add", "-A")
    _git(wt, "commit", "-qm", "delete and add")
    _git(repo, "mv", "old.txt", "new.txt")
    if base_edit:
        _write(repo, "new.txt", BASE_EDIT)
    _git(repo, "add", "-A", "--", ".")
    _commit(repo, "main moves", **{"app.txt": "main\n"})
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False

    assert "old.txt: " in capsys.readouterr().out


@pytest.mark.parametrize(
    "old, new", [("old.txt", "néw.txt"), ("d/x", "d")], ids=["quoted", "folder"]
)
def test_the_old_name_stays_when_the_new_one_is_not_written(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    old: str,
    new: str,
) -> None:
    repo = _repo(tmp_path, **{old: OLD})
    wt = _task(repo, **{"app.txt": "task\n"})
    _git(wt, "mv", old, "tmp")
    if (wt / new).is_dir():
        (wt / new).rmdir()  # the folder git mv left empty
    _git(wt, "mv", "tmp", new)
    _git(wt, "commit", "-qm", "rename")
    _commit(repo, "main moves", **{"app.txt": "main\n"})
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False

    assert f"{old}: " in capsys.readouterr().out
    assert _read(repo, old) == OLD


def _case_blind(monkeypatch: pytest.MonkeyPatch) -> None:
    """The one disk check says yes; Linux cannot mount such a disk here."""
    monkeypatch.setattr(ws_merge, "_ignores_case", lambda _dir: True)


def test_the_disk_check_asks_the_disk(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    assert ws_merge._ignores_case(tmp_path) is False
    (tmp_path / ".GIT").symlink_to(".git")  # one folder under both spellings
    assert ws_merge._ignores_case(tmp_path) is True


# task's old and new name, what the base adds, the two paths the refusal names
CLASHES = {
    "case-only-rename": ("old.txt", "Old.txt", None, ("Old.txt", "old.txt")),
    "folder-renamed-in-case": ("d/x.txt", "D/x.txt", None, ("D", "d")),
    "base-added": ("old.txt", "new.txt", "New.txt", ("new.txt", "New.txt")),
    "base-folder": ("old.txt", "docs/a.txt", "Docs/b.txt", ("docs", "Docs")),
}


@pytest.mark.parametrize("unpaired", [False, True], ids=["renamed", "rewritten"])
@pytest.mark.parametrize("case", CLASHES)
def test_a_case_clash_on_a_case_blind_disk_refuses_the_whole_merge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: str,
    unpaired: bool,
) -> None:
    old, new, base_add, named = CLASHES[case]
    repo = _repo(tmp_path, **{old: OLD})
    wt = _task(repo, **{"app.txt": "task\n", "first.txt": "first\n"})
    _git(wt, "rm", "-q", old)
    # Rewritten: git does not pair the two, so it is a delete and an add.
    _write(wt, new, "unrelated\n" if unpaired else OLD)
    _git(wt, "add", "-A")
    _git(wt, "commit", "-qm", "rename")
    added = {base_add: "base file\n"} if base_add else {}
    _commit(repo, "main moves", **{"app.txt": "main\n", **added})
    _case_blind(monkeypatch)
    _stub_ai(monkeypatch)

    _refused(repo, "existing")

    out = capsys.readouterr().out
    assert "this disk ignores letter case" in out
    assert f"one: {named[0]} and {named[1]}. Nothing was changed." in out


def test_a_deleted_name_that_is_gone_on_the_base_is_no_clash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _rename(tmp_path, new="Old.txt", base_delete=True)
    _case_blind(monkeypatch)
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False
    assert "old.txt: renamed to Old.txt by the task" in capsys.readouterr().out
    assert _read(repo, "Old.txt") == OLD


def test_the_same_case_only_rename_on_both_sides_is_merged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _rename(tmp_path, new="Old.txt", text=OLD + "task\n", base_to="Old.txt")
    _case_blind(monkeypatch)
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is True
    assert _read(repo, "Old.txt")
    assert _read(repo, "old.txt") is None


def test_a_case_clash_between_two_new_names_of_the_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path)
    _task(repo, **{"app.txt": "task\n", "a.txt": "a\n", "A.txt": "A\n"})
    _commit(repo, "main moves", **{"app.txt": "main\n"})
    _case_blind(monkeypatch)
    _stub_ai(monkeypatch)

    _refused(repo, "existing")


@pytest.mark.parametrize("where", ["untracked", "base-only"])
def test_a_case_clash_is_found_in_the_checkout_and_on_the_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    repo = _rename(tmp_path, base_add="base\n" if where == "base-only" else None)
    if where == "base-only":
        _git(repo, "mv", "new.txt", "NEW.txt")
        _git(repo, "commit", "-qm", "case")
        _git(repo, "update-index", "--skip-worktree", "NEW.txt")
        (repo / "NEW.txt").unlink()  # only the branch still names it
    else:
        _write(repo, "NEW.txt", "mine\n")
    _case_blind(monkeypatch)
    _stub_ai(monkeypatch)

    _refused(repo, "existing")


def test_a_case_blind_disk_still_merges_without_a_clash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _rename(tmp_path, new="sub/new.txt")
    _case_blind(monkeypatch)
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is True
    assert _read(repo, "sub/new.txt") == OLD


def test_a_case_only_rename_is_applied_on_a_disk_that_keeps_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _rename(tmp_path, new="Old.txt")
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is True
    assert _read(repo, "old.txt") is None
    assert _read(repo, "Old.txt") == OLD


def test_the_base_deleted_old_and_added_an_unrelated_file_at_the_new_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _rename(tmp_path, base_delete=True, base_add="unrelated base file\n")
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is False
    assert "old.txt: renamed to new.txt by the task" in capsys.readouterr().out


def test_the_same_rename_made_by_the_base_in_two_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Commit by commit git sees no rename; end to end it does."""
    repo = _repo(tmp_path, **{"old.txt": OLD})
    wt = _task(repo, **{"app.txt": "task\n"})
    _git(wt, "mv", "old.txt", "new.txt")
    _git(wt, "commit", "-qm", "rename")
    _git(repo, "rm", "-q", "old.txt")
    _git(repo, "commit", "-qm", "remove")
    _commit(repo, "add later", **{"new.txt": OLD, "app.txt": "main\n"})
    _stub_ai(monkeypatch)

    assert _merge(repo, "existing") is True
    assert "old.txt: " not in capsys.readouterr().out
    assert _read(repo, "old.txt") is None


@pytest.mark.parametrize("how", ["changed-locally", "copy-failed"])
def test_the_old_file_stays_when_writing_the_new_one_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    how: str,
) -> None:
    repo = _rename(tmp_path)
    _stub_ai(monkeypatch)
    local = ws_merge._local_changes
    checkout = ws_merge._checkout_from_ref

    def changed_under_the_run(
        project_dir: Path, paths: list[str], *replaced: frozenset[str]
    ) -> list[str]:
        # The first look, over all files, passes; the one before the copy not.
        return paths if paths == ["new.txt"] else local(project_dir, paths, *replaced)

    def failing(project_dir: Path, ref: str, path: str, pins: list[str]) -> None:
        if path == "new.txt":
            raise RuntimeError("no room")
        checkout(project_dir, ref, path, pins)

    if how == "changed-locally":
        monkeypatch.setattr(ws_merge, "_local_changes", changed_under_the_run)
    else:
        monkeypatch.setattr(ws_merge, "_checkout_from_ref", failing)

    assert _merge(repo, "existing") is False

    out = capsys.readouterr().out
    assert "new.txt: " in out
    assert "old.txt: its new name was not written" in out
    assert _read(repo, "old.txt") == OLD
    assert _read(repo, "new.txt") is None
