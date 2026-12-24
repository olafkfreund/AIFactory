"""An open merge is found where ``.git`` is a file (#2372)."""

from __future__ import annotations

from pathlib import Path

import test_merge_paused_guard as paused
from fastapi.testclient import TestClient

SPEC, URL = paused.SPEC, paused.URL
_commit, _git, _init = paused._commit, paused._git, paused._init
_merge_head, _task = paused._merge_head, paused._task
client = paused.client  # the fixture


def _linked_project(tmp_path: Path) -> Path:
    """The registered checkout is itself a linked worktree, with a merge open."""
    main = _init(tmp_path / "main")
    repo = tmp_path / "repo"
    _git(main, "worktree", "add", "-q", "-b", "checkout", str(repo))
    _task(repo)
    _git(repo, "merge", "--no-commit", "--no-ff", f"aifactory/{SPEC}")
    assert _merge_head(repo)
    return repo


def test_preview_sees_the_merge(client: TestClient, tmp_path: Path) -> None:
    _linked_project(tmp_path)

    body = client.get(f"{URL}/merge-preview").json()

    assert body["data"]["preview"]["gitConflicts"]["mergeInProgress"] is True, body


def test_abort_in_the_project_checkout(client: TestClient, tmp_path: Path) -> None:
    repo = _linked_project(tmp_path)

    body = client.post(f"{URL}/abort-merge").json()

    assert body["data"]["abortedIn"] == ["main project"], body
    assert not _merge_head(repo)


def test_abort_in_the_task_worktree(client: TestClient, tmp_path: Path) -> None:
    """A task worktree is always linked, so this needs no unusual checkout."""
    repo = _init(tmp_path / "repo")
    _task(repo)
    _commit(repo, "base.txt", "base\n")
    worktree = repo / ".aifactory/worktrees/tasks" / SPEC
    _git(worktree, "merge", "--no-commit", "--no-ff", "main")
    assert _merge_head(worktree)

    body = client.post(f"{URL}/abort-merge").json()

    assert body["data"]["abortedIn"] == ["worktree"], body
    assert not _merge_head(worktree)


def test_no_merge_is_reported_as_none(client: TestClient, tmp_path: Path) -> None:
    repo = _linked_project(tmp_path)
    _git(repo, "merge", "--abort")

    preview = client.get(f"{URL}/merge-preview").json()
    body = client.post(f"{URL}/abort-merge").json()

    assert preview["data"]["preview"]["gitConflicts"]["mergeInProgress"] is False
    assert body["data"]["abortedIn"] == [], body


def test_leftover_folder_is_not_a_worktree(client: TestClient, tmp_path: Path) -> None:
    """Git run in a plain folder would answer for the project's own merge."""
    repo = _init(tmp_path / "repo")
    _task(repo)
    worktree = repo / ".aifactory/worktrees/tasks" / SPEC
    _git(repo, "worktree", "remove", str(worktree))
    worktree.mkdir()
    _git(repo, "merge", "--no-commit", "--no-ff", f"aifactory/{SPEC}")

    body = client.post(f"{URL}/abort-merge").json()

    assert body["data"]["abortedIn"] == ["main project"], body
    assert not _merge_head(repo)
