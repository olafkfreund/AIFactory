"""Updating a clone never removes work that is in it (#2381).

``clone_or_update`` used to answer any failed pull with ``git reset --hard`` and
``git clean -fd``. It now fast-forwards or leaves the clone as it is, and still
succeeds on a dirty clone, so that registering it works (#738).
"""

import subprocess
from pathlib import Path

import pytest
from server.services import project_workspace_service as pws

URL = "https://example.test/repo.git"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed argv
        ["git", *args],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _commit(cwd: Path, name: str, text: str) -> None:
    (cwd / name).write_text(text)
    _git(cwd, "add", "-f", name)
    _git(cwd, "commit", "-qm", f"change {name}")


def _identity(repo: Path) -> None:
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")


@pytest.fixture
def origin(tmp_path, monkeypatch) -> Path:
    # `_run_git` allows https/ssh/git only; the fetch here is from a directory.
    real = pws.child_env

    def child_env(extra=None, **kw):
        return real(extra={**(extra or {}), "GIT_ALLOW_PROTOCOL": "file"}, **kw)

    monkeypatch.setattr(pws, "child_env", child_env)
    path: Path = tmp_path / "origin"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    _identity(path)
    _commit(path, ".gitignore", "*.env\n")
    _commit(path, "a.txt", "a\n")
    _commit(path, "gone.txt", "gone\n")
    _git(path, "branch", "other")
    return path


@pytest.fixture
def clone(origin, tmp_path) -> Path:
    """A clone that is one commit behind on both branches."""
    path: Path = tmp_path / "ws"
    _git(tmp_path, "clone", "-q", "--branch", "main", str(origin), str(path))
    _identity(path)
    _commit(origin, "a.txt", "newer\n")
    _git(origin, "rm", "-q", "gone.txt")
    _commit(origin, "local.env", "theirs\n")
    return path


def _state(repo: Path) -> dict[str, object]:
    return {
        "head": _git(repo, "rev-parse", "HEAD"),
        "branch": _git(repo, "rev-parse", "--abbrev-ref", "HEAD"),
        "index": _git(repo, "ls-files", "-s"),
        "files": {
            str(p.relative_to(repo)): p.read_bytes()
            for p in repo.rglob("*")
            if p.is_file() and ".git" not in p.relative_to(repo).parts
        },
    }


async def _update(clone: Path, branch: str | None = "main") -> Path:
    path: Path = await pws.clone_or_update(URL, branch, clone.name, root=clone.parent)
    return path


@pytest.mark.asyncio
@pytest.mark.parametrize("branch", ["main", None])
async def test_a_clean_clone_moves_to_the_newest_commit(origin, clone, branch):
    (clone / "notes.txt").write_text("untracked\n")
    assert await _update(clone, branch) == clone
    assert _git(clone, "rev-parse", "HEAD") == _git(origin, "rev-parse", "main")
    assert (clone / "notes.txt").read_text() == "untracked\n"


def _edited(clone: Path) -> None:
    (clone / "a.txt").write_text("mine\n")


def _staged(clone: Path) -> None:
    _edited(clone)
    _git(clone, "add", "a.txt")


def _deleted(clone: Path) -> None:
    (clone / "a.txt").unlink()


def _untracked_in_the_way(clone: Path) -> None:
    (clone / ".gitignore").write_text("")
    _git(clone, "commit", "-qam", "track env files")
    (clone / "local.env").write_text("mine\n")


def _ignored_in_the_way(clone: Path) -> None:
    (clone / "local.env").write_text("mine\n")


def _local_commit(clone: Path) -> None:
    _commit(clone, "merged.txt", "a task merge nobody pushed\n")


STATES = [
    _edited,
    _staged,
    _deleted,
    _untracked_in_the_way,
    _ignored_in_the_way,
    _local_commit,
]


@pytest.mark.asyncio
@pytest.mark.parametrize("branch", ["main", None])
@pytest.mark.parametrize("change", STATES)
async def test_local_work_is_left_alone(clone, change, branch, caplog):
    change(clone)
    (clone / "notes.txt").write_text("untracked\n")
    before = _state(clone)
    assert await _update(clone, branch) == clone  # #738: still succeeds
    assert _state(clone) == before
    assert "was not updated" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [_edited, _staged, _deleted])
async def test_a_dirty_clone_is_not_switched_to_another_branch(clone, change):
    change(clone)
    before = _state(clone)
    with pytest.raises(pws.GitOperationError, match="another branch"):
        await _update(clone, "other")
    assert _state(clone) == before


@pytest.mark.asyncio
async def test_a_switch_does_not_replace_an_ignored_file(origin, clone):
    _git(origin, "switch", "-q", "other")
    _commit(origin, "other.env", "theirs\n")
    (clone / "other.env").write_text("mine\n")
    before = _state(clone)
    with pytest.raises(pws.GitOperationError):
        await _update(clone, "other")
    assert _state(clone) == before


@pytest.mark.asyncio
async def test_a_clean_clone_is_switched_and_updated(origin, clone):
    assert await _update(clone, "other") == clone
    assert _git(clone, "rev-parse", "HEAD") == _git(origin, "rev-parse", "other")


@pytest.mark.asyncio
async def test_a_failed_fetch_changes_nothing(origin, clone):
    _edited(clone)
    before = _state(clone)
    origin.rename(origin.with_name("moved"))
    with pytest.raises(pws.GitOperationError):
        await _update(clone)
    assert _state(clone) == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("touched", "cause", "fails"),
    [(True, None, True), (False, TimeoutError(), True), (False, None, False)],
)
async def test_an_update_that_dies_midway_is_an_error(
    clone, monkeypatch, touched, cause, fails
):
    real = pws._run_git

    async def run(args, **kw):
        if args[0] != "merge":
            return await real(args, **kw)
        if touched:
            (clone / "a.txt").write_text("half\n")
        raise pws.GitOperationError("git merge failed") from cause

    monkeypatch.setattr(pws, "_run_git", run)
    if fails:
        with pytest.raises(pws.GitOperationError, match="git merge failed"):
            await _update(clone)
    else:
        assert await _update(clone) == clone
