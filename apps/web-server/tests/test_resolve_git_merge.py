"""#2373: resolve-git-merge finishes only this task's own conflicted merge."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import test_merge_paused_guard as paused
from fastapi.testclient import TestClient
from server.routes import worktree_merge

CHANGED = paused.CHANGED
REASONS = paused.REASONS
SPEC = paused.SPEC
URL = paused.URL
_commit = paused._commit
_committed = paused._committed
_conflict = paused._conflict
_fake_ai = paused._fake_ai
_git = paused._git
_merge_head = paused._merge_head
_other_clash = paused._other_clash
_pause = paused._pause
_projects = paused._projects
_record = paused._record
_refused = paused._refused
_state = paused._state
_task = paused._task

client = paused.client
repo = paused.repo
BRANCH = f"aifactory/{SPEC}"
NOT_OURS = "the merge in progress is not of this task's current branch; abort it first"
NOTHING = "the merge has no unmerged files; commit or abort it yourself"
NO_MERGE = "no merge is in progress in the project checkout"
ROUTE = f"{URL}/resolve-git-merge"


def _open(repo: Path, ref: str = BRANCH, *args: str) -> None:
    _git(repo, "merge", *args, ref, check=False)


def _message(repo: Path) -> str:
    return (repo / ".git/MERGE_MSG").read_text()


def _everything(repo: Path) -> tuple[Any, ...]:
    message = repo / ".git/MERGE_MSG"
    return (*_state(repo), message.read_text() if message.exists() else None)


def _assert_refused(client: TestClient, repo: Path, monkeypatch, detail: str) -> None:
    before = _everything(repo)
    calls = _record(monkeypatch)
    _refused(client.post(ROUTE), detail)
    assert _everything(repo) == before
    assert not _committed(calls)


def test_a_qualified_id_resolves_and_commits(client, repo, monkeypatch) -> None:
    _conflict(repo)
    _open(repo)
    tip = _git(repo, "rev-parse", BRANCH).strip()
    _fake_ai(monkeypatch)

    response = client.post(ROUTE)

    assert response.status_code == 200, response.text
    assert response.json()["data"]["resolved"] == ["f.txt"]
    assert _git(repo, "rev-parse", "HEAD^2").strip() == tip
    assert not _merge_head(repo)


def test_the_named_project_is_used(client, repo, tmp_path, monkeypatch) -> None:
    other = tmp_path / "other"
    (other / ".aifactory/specs" / SPEC).mkdir(parents=True)
    _projects(monkeypatch, {"o": {"path": str(other)}, "p": {"path": str(repo)}})
    _conflict(repo)
    _open(repo)
    _fake_ai(monkeypatch)

    assert client.post(ROUTE).json()["data"]["resolved"] == ["f.txt"]


def test_a_linked_project_checkout_resolves(client, repo, tmp_path, monkeypatch):
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", "-b", "side", str(linked))
    _conflict(linked)
    _open(linked)
    _projects(monkeypatch, {"p": {"path": str(linked)}})
    _fake_ai(monkeypatch)

    assert client.post(ROUTE).json()["data"]["resolved"] == ["f.txt"]
    assert (linked / "f.txt").read_text() == "resolved\n"


def test_the_pushed_tip_is_accepted_too(client, repo, monkeypatch) -> None:
    _conflict(repo)
    pushed = _git(repo, "rev-parse", BRANCH).strip()
    _git(repo, "update-ref", f"refs/remotes/origin/{BRANCH}", pushed)
    _commit(repo / ".aifactory/worktrees/tasks" / SPEC, "g.txt", "later\n")
    _open(repo, pushed)
    _fake_ai(monkeypatch)

    assert client.post(ROUTE).json()["data"]["resolved"] == ["f.txt"]


def test_a_bare_id_is_refused(client, repo) -> None:
    _conflict(repo)
    _open(repo)
    before = _everything(repo)

    response = client.post(f"/api/tasks/{SPEC}/worktree/resolve-git-merge")

    assert "must include project ID" in response.json()["error"]
    assert response.status_code >= 400
    assert _everything(repo) == before


@pytest.mark.parametrize("reason", REASONS)
def test_a_paused_task_is_refused_on_entry(client, repo, monkeypatch, reason) -> None:
    _pause(_conflict(repo), reason)
    _open(repo)
    _assert_refused(client, repo, monkeypatch, f"task is paused: {reason}")


def test_a_pause_during_the_ai_step_stops_the_writes(client, repo, monkeypatch):
    spec_dir = _conflict(repo)
    _open(repo)
    before = _state(repo)
    _fake_ai(monkeypatch, during=lambda: _pause(spec_dir, "needs_input"))
    calls = _record(monkeypatch)

    _refused(client.post(ROUTE), "task is paused: needs_input")

    assert _state(repo) == before
    assert not _committed(calls)


def test_a_merge_replaced_during_the_ai_step_is_left_alone(client, repo, monkeypatch):
    _other_clash(repo)
    _conflict(repo)
    _open(repo)
    after: list[Any] = []

    def replace() -> None:
        _git(repo, "merge", "--abort")
        _open(repo, "other")
        after.append(_everything(repo))

    _fake_ai(monkeypatch, during=replace)

    _refused(client.post(ROUTE), CHANGED)
    assert _everything(repo) == after[0]


def test_an_earlier_token_is_replaced(client, repo, monkeypatch) -> None:
    _conflict(repo)
    _git(repo, "merge", "-m", f"M [resolve {'a' * 32}]", BRANCH, check=False)
    seen: list[str] = []
    _fake_ai(monkeypatch, during=lambda: seen.append(_message(repo)))

    assert client.post(ROUTE).status_code == 200
    assert seen[0].count("[resolve ") == 1
    assert "a" * 32 not in seen[0]


def test_no_merge_writes_nothing(client, repo, monkeypatch) -> None:
    _conflict(repo)
    (repo / "f.txt").write_text("<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> b\n")
    _assert_refused(client, repo, monkeypatch, NO_MERGE)


def test_another_branch_is_refused(client, repo, monkeypatch) -> None:
    _other_clash(repo)
    _conflict(repo)
    _open(repo, "other")
    _assert_refused(client, repo, monkeypatch, NOT_OURS)


def test_an_old_tip_of_the_branch_is_refused(client, repo, monkeypatch) -> None:
    _conflict(repo)
    _open(repo)
    _commit(repo / ".aifactory/worktrees/tasks" / SPEC, "g.txt", "later\n")
    _assert_refused(client, repo, monkeypatch, NOT_OURS)


def test_a_clean_uncommitted_merge_is_refused(client, repo, monkeypatch) -> None:
    """What /merge with stage-only leaves: the person commits it."""
    _task(repo)
    _git(repo, "merge", "--no-commit", "--no-ff", BRANCH)
    _assert_refused(client, repo, monkeypatch, NOTHING)


def test_a_merge_resolved_by_hand_is_refused(client, repo, monkeypatch) -> None:
    _conflict(repo)
    _open(repo)
    (repo / "f.txt").write_text("by hand\n")
    _git(repo, "add", "f.txt")
    _assert_refused(client, repo, monkeypatch, NOTHING)


def _clash(
    repo: Path,
    name: str,
    ours: bytes | None,
    theirs: bytes | None,
    base: bytes = b"base\0\n",
) -> None:
    """One file changed (None: deleted) on main and on the task branch, merge open."""
    (repo / name).write_bytes(base)
    _git(repo, "add", name)
    _git(repo, "commit", "-qm", "base")
    _task(repo)
    worktree = repo / ".aifactory/worktrees/tasks" / SPEC
    _git(worktree, "merge", "-q", "main")
    for cwd, content in ((worktree, theirs), (repo, ours)):
        if content is None:
            _git(cwd, "rm", "-q", name)
        else:
            (cwd / name).write_bytes(content)
            _git(cwd, "add", name)
        _git(cwd, "commit", "-qm", "side")
    _open(repo)


@pytest.mark.parametrize(
    ("ours", "theirs"),
    [(b"a\0main\n", b"a\0task\n"), (b"main\n", None), (None, b"task\n")],
    ids=["binary", "deleted_by_task", "deleted_by_main"],
)
def test_a_conflict_without_markers_is_left_to_the_person(
    client, repo, monkeypatch, ours, theirs
) -> None:
    _clash(repo, "b.bin", ours, theirs)
    head = _git(repo, "rev-parse", "HEAD")
    _fake_ai(monkeypatch)

    response = client.post(ROUTE)

    assert response.status_code >= 400, response.text
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _git(repo, "ls-files", "-u", "--", "b.bin")


def test_a_hand_edit_without_markers_is_staged(client, repo, monkeypatch) -> None:
    _clash(repo, "b.bin", b"a\0main\n", b"a\0task\n")
    (repo / "b.bin").write_bytes(b"a\0both\n")
    _fake_ai(monkeypatch)

    assert client.post(ROUTE).json()["data"]["resolved"] == ["b.bin"]
    assert _git(repo, "show", "HEAD:b.bin") == "a\0both\n"


def test_a_non_ascii_name_resolves(client, repo, monkeypatch) -> None:
    _clash(repo, "\u00e9.txt", b"main\n", b"task\n", base=b"base\n")
    _fake_ai(monkeypatch)

    assert client.post(ROUTE).json()["data"]["resolved"] == ["\u00e9.txt"]


def test_an_octopus_merge_is_refused(client, repo, monkeypatch) -> None:
    _conflict(repo)
    _open(repo)
    head = _git(repo, "rev-parse", "HEAD").strip()
    merge_head = repo / ".git/MERGE_HEAD"
    merge_head.write_text(merge_head.read_text() + head + "\n")
    _assert_refused(client, repo, monkeypatch, NOT_OURS)


def test_a_pause_before_the_merge_is_adopted_writes_nothing(
    client, repo, monkeypatch
) -> None:
    _conflict(repo)
    _open(repo)
    real = worktree_merge.merge_driver_pins

    def pause_then_pins(path):
        _pause(repo / ".aifactory/specs" / SPEC, "needs_input")
        return real(path)

    monkeypatch.setattr(worktree_merge, "merge_driver_pins", pause_then_pins)
    before = _everything(repo)

    _refused(client.post(ROUTE), "task is paused: needs_input")
    assert _everything(repo) == before


def test_a_merge_replaced_during_the_branch_lookup_is_refused(
    client, repo, monkeypatch
) -> None:
    _other_clash(repo)
    _conflict(repo)
    _open(repo)
    after: list[Any] = []
    lookup = worktree_merge.resolve_work_ref

    def replace(**kwargs: Any) -> Any:
        found = lookup(**kwargs)
        _git(repo, "merge", "--abort")
        _open(repo, "other")
        after.append(_everything(repo))
        return found

    monkeypatch.setattr(worktree_merge, "resolve_work_ref", replace)
    _fake_ai(monkeypatch)

    _refused(client.post(ROUTE), NOT_OURS)
    assert _everything(repo) == after[0]


def test_a_partly_resolved_merge_is_not_a_success(client, repo, monkeypatch) -> None:
    _conflict(repo)
    _commit(repo / ".aifactory/worktrees/tasks" / SPEC, "b.bin", "a\0task\n")
    _commit(repo, "b.bin", "a\0main\n")
    _open(repo)
    head = _git(repo, "rev-parse", "HEAD")
    _fake_ai(monkeypatch)

    response = client.post(ROUTE)

    assert response.status_code == 409, response.text
    body = response.json()
    assert body["success"] is False
    assert "b.bin" in body["error"]
    assert body["data"]["resolved"] == ["f.txt"]
    assert body["data"]["remaining"] == ["b.bin"]
    assert _git(repo, "rev-parse", "HEAD") == head


@pytest.mark.parametrize("raises", [False, True])
def test_a_failed_commit_is_not_a_success(client, repo, monkeypatch, raises) -> None:
    _conflict(repo)
    _open(repo)
    _fake_ai(monkeypatch)
    run = subprocess.run

    def failing(argv: list[str], *args: Any, **kwargs: Any) -> Any:
        if "commit" not in argv:
            return run(argv, *args, **kwargs)
        if raises:
            raise OSError("no git")
        return subprocess.CompletedProcess(argv, 1, "", "index.lock exists")

    with monkeypatch.context() as patch:
        patch.setattr(worktree_merge.subprocess, "run", failing)
        response = client.post(ROUTE)

    assert response.status_code == 409, response.text
    assert "NOT committed" in response.json()["error"]
    assert _merge_head(repo)


def test_a_merge_aborted_before_it_is_adopted_writes_nothing(
    client, repo, monkeypatch
) -> None:
    _conflict(repo)
    _open(repo)
    listed = worktree_merge._git_bytes

    def aborted(cwd: Path, *args: str) -> Any:
        found = listed(cwd, *args)
        if "--unmerged" in args:
            _git(repo, "merge", "--abort")
        return found

    monkeypatch.setattr(worktree_merge, "_git_bytes", aborted)
    _fake_ai(monkeypatch)
    head = _git(repo, "rev-parse", "HEAD")

    _refused(client.post(ROUTE), CHANGED)
    assert not (repo / ".git/MERGE_MSG").exists()
    assert _git(repo, "rev-parse", "HEAD") == head
