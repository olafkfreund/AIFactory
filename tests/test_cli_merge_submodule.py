"""#2407: a path git cannot read as text is a conflict, not an absent file."""
# mypy: disable-error-code="no-untyped-call,attr-defined"

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_cli_merge_keeps_changes import (
    _commit,
    _git,
    _isolated_git,
    _merge,
    _repo,
    _stub_ai,
    _task,
    ws_merge,
)

# An autouse fixture: importing it is what applies it here.
__all__ = ["_isolated_git"]


def _set(root: Path, state: str) -> None:
    """Commit ``sub`` as a gitlink (a digit), a file (other text) or "gone"."""
    path = root / "sub"
    _git(root, "rm", "-rqf", "--cached", "--ignore-unmatch", "--", "sub")
    if path.is_dir():
        path.rmdir()
    elif path.exists():
        path.unlink()
    if state.isdigit():
        # A gitlink whose commit is not here, with the usual empty folder.
        path.mkdir()
        _git(root, "update-index", "--add", "--cacheinfo", f"160000,{state * 40},sub")
    elif state != "gone":
        path.write_text(state)
        _git(root, "add", "--", "sub")
    _git(root, "commit", "-qm", f"sub: {state}")


@pytest.mark.parametrize(
    ("start", "base", "task"),
    [
        pytest.param("1", "3", "2", id="both-repin"),
        pytest.param("1", "gone", "2", id="base-removes-task-repins"),
        pytest.param("1", "3", "gone", id="base-repins-task-removes"),
        pytest.param("old\n", "base\n", "2", id="base-edits-task-makes-submodule"),
        pytest.param("1", "base\n", "2", id="base-makes-file-task-repins"),
    ],
)
def test_submodule_conflict_is_left_for_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: str, base: str, task: str
) -> None:
    repo = _repo(tmp_path)
    _set(repo, start)
    build = _task(repo, **{"new.txt": "new\n"})
    _set(build, task)
    # With the directory there, the evolution refresh fails to read it and the
    # plain merge runs instead; without it the conflict step is reached.
    if (build / "sub").is_dir():
        (build / "sub").rmdir()
    _set(repo, base)
    kept = _git(repo, "ls-files", "-s", "--", "sub")
    _stub_ai(monkeypatch)
    results = []
    resolve = ws_merge._resolve_git_conflicts_with_ai

    def record(*args, **kwargs):
        results.append(resolve(*args, **kwargs))
        return results[-1]

    monkeypatch.setattr(ws_merge, "_resolve_git_conflicts_with_ai", record)

    assert _merge(repo, "existing") is False

    assert [c["file"] for c in results[0]["remaining_conflicts"]] == ["sub"]
    assert _git(repo, "ls-files", "-s", "--", "sub") == kept


@pytest.mark.parametrize(
    ("name", "listing_fails"),
    [("gone.txt", False), ("gone.txt", True), ("-x.txt", False)],
)
def test_file_deleted_on_both_sides_is_a_success_only_if_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, listing_fails: bool
) -> None:
    repo = _repo(tmp_path, **{name: "x\n"})
    literal = f":(literal){name}"
    _task(repo, delete=[literal], **{"app.txt": "task\n"})
    _git(repo, "rm", "-q", "--", literal)
    _git(repo, "commit", "-qm", "base deletes it too")
    _commit(repo, "base edits", **{"app.txt": "base\n"})
    _stub_ai(monkeypatch)
    # git does not report a delete on both sides, so list it as a conflict.
    check = ws_merge._check_git_conflicts

    def listed(*args):
        result = check(*args)
        result["conflicting_files"].append(name)
        return result

    monkeypatch.setattr(ws_merge, "_check_git_conflicts", listed)

    if listing_fails:
        run = subprocess.run

        def broken(cmd, *args, **kwargs):
            if "ls-tree" in cmd:
                return subprocess.CompletedProcess(cmd, 128, "", "fatal")
            return run(cmd, *args, **kwargs)

        monkeypatch.setattr(subprocess, "run", broken)

    assert _merge(repo, "existing") is not listing_fails

    assert not (repo / name).exists()
