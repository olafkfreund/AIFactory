"""A merge open only in the task worktree is reported and abortable (#2449)."""

from __future__ import annotations

import shutil
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
import test_merge_paused_guard as paused
from fastapi.testclient import TestClient
from server.services import agent_service

SPEC, URL = paused.SPEC, paused.URL
_commit, _git, _init = paused._commit, paused._git, paused._init
_merge_head, _task = paused._merge_head, paused._task
client = paused.client  # the fixture


def _worktree_merge(tmp_path: Path) -> tuple[Path, Path]:
    """A conflicted merge of main, open only in the task worktree."""
    repo = _init(tmp_path / "repo")
    _task(repo, change="clash")
    _commit(repo, "f.txt", "base\n")
    worktree = repo / ".aifactory/worktrees/tasks" / SPEC
    _git(worktree, "merge", "main", check=False)
    assert _merge_head(worktree)
    return repo, worktree


def _flags(client: TestClient) -> tuple[bool, bool]:
    git = client.get(f"{URL}/merge-preview").json()["data"]["preview"]["gitConflicts"]
    return git["mergeInProgress"], git["worktreeMergeInProgress"]


def _blocked(client: TestClient) -> bool:
    preview = client.get(f"{URL}/merge-preview").json()["data"]["preview"]
    return bool(preview["gitConflicts"]["abortMergeBlocked"])


def test_worktree_merge_is_reported_and_aborted(
    client: TestClient, tmp_path: Path
) -> None:
    repo, worktree = _worktree_merge(tmp_path)
    (repo / "f.txt").write_text("my edit\n")
    (worktree / "notes.txt").write_text("untracked\n")

    assert _flags(client) == (False, True)
    body = client.post(f"{URL}/abort-merge").json()

    assert body["data"]["abortedIn"] == ["worktree"], body
    assert not _merge_head(worktree)
    assert (worktree / "notes.txt").exists()
    assert (repo / "f.txt").read_text() == "my edit\n"


def test_project_merge_leaves_the_worktree_alone(
    client: TestClient, tmp_path: Path
) -> None:
    repo = _init(tmp_path / "repo")
    _task(repo)
    worktree = repo / ".aifactory/worktrees/tasks" / SPEC
    (worktree / "f.txt").write_text("my edit\n")
    _git(repo, "merge", "--no-commit", "--no-ff", f"aifactory/{SPEC}")

    assert _flags(client) == (True, False)
    body = client.post(f"{URL}/abort-merge").json()

    assert body["data"]["abortedIn"] == ["main project"], body
    assert (worktree / "f.txt").read_text() == "my edit\n"


def test_cherry_pick_is_refused(client: TestClient, tmp_path: Path) -> None:
    repo = _init(tmp_path / "repo")
    _task(repo, change="clash")
    _commit(repo, "f.txt", "base\n")
    worktree = repo / ".aifactory/worktrees/tasks" / SPEC
    _git(worktree, "cherry-pick", "main", check=False)

    assert _blocked(client)
    response = client.post(f"{URL}/abort-merge")

    assert response.status_code == 409, response.json()
    assert "cherry-pick" in response.json()["error"]
    assert _git(worktree, "status", "--porcelain").startswith("UU")


def test_revert_in_the_project_is_refused(client: TestClient, tmp_path: Path) -> None:
    repo = _init(tmp_path / "repo")
    _task(repo)
    _commit(repo, "f.txt", "a\n")
    _commit(repo, "f.txt", "b\n")
    _git(repo, "revert", "--no-edit", "HEAD~1", check=False)

    response = client.post(f"{URL}/abort-merge")

    assert response.status_code == 409, response.json()
    assert "revert is open in the project checkout" in response.json()["error"]


def test_apply_rebase_is_refused(client: TestClient, tmp_path: Path) -> None:
    repo = _init(tmp_path / "repo")
    _task(repo, change="clash")
    _commit(repo, "f.txt", "base\n")
    worktree = repo / ".aifactory/worktrees/tasks" / SPEC
    _git(worktree, "rebase", "--apply", "main", check=False)

    response = client.post(f"{URL}/abort-merge")

    assert response.status_code == 409, response.json()
    assert "rebase" in response.json()["error"]


def test_rebase_elsewhere_does_not_block(client: TestClient, tmp_path: Path) -> None:
    repo, worktree = _worktree_merge(tmp_path)
    _git(repo, "checkout", "-q", "-b", "side", "HEAD~1")
    _commit(repo, "f.txt", "side\n")
    _git(repo, "rebase", "main", check=False)

    assert not _blocked(client)
    body = client.post(f"{URL}/abort-merge").json()

    assert body["data"]["abortedIn"] == ["worktree"], body
    assert not _merge_head(worktree)
    assert (repo / ".git/rebase-merge").exists()


def _break_worktree(worktree: Path, how: str) -> None:
    if how == "missing folder":
        shutil.rmtree(worktree)
    elif how == "no .git":
        (worktree / ".git").unlink()
    else:
        (worktree / ".git").write_text("gitdir: /nowhere\n")


BROKEN = ["missing folder", "no .git", "broken pointer"]


@pytest.mark.parametrize("how", BROKEN)
def test_unusable_worktree_does_not_break_the_preview(
    client: TestClient, tmp_path: Path, how: str
) -> None:
    repo = _init(tmp_path / "repo")
    _task(repo)
    _git(repo, "merge", "--no-commit", "--no-ff", f"aifactory/{SPEC}")
    _break_worktree(repo / ".aifactory/worktrees/tasks" / SPEC, how)

    response = client.get(f"{URL}/merge-preview")

    assert response.status_code < 500, response.json()
    if how == "missing folder":  # the preview ends early: nothing to merge
        assert "preview" not in response.json().get("data", {}), response.json()
    else:
        assert _flags(client) == (True, False)
        assert not _blocked(client)


@pytest.mark.parametrize("how", BROKEN)
def test_unusable_worktree_does_not_break_the_abort(
    client: TestClient, tmp_path: Path, how: str
) -> None:
    repo = _init(tmp_path / "repo")
    _task(repo)
    _git(repo, "merge", "--no-commit", "--no-ff", f"aifactory/{SPEC}")
    _break_worktree(repo / ".aifactory/worktrees/tasks" / SPEC, how)

    response = client.post(f"{URL}/abort-merge")
    body = response.json()

    assert body["data"]["abortedIn"] == ["main project"], body
    assert not _merge_head(repo)
    if how == "broken pointer":  # that checkout could not be checked: say so
        assert response.status_code == 409, body
        assert "Worktree:" in body["error"]
    else:
        assert response.status_code == 200, body


def test_one_failed_abort_is_reported(client: TestClient, tmp_path: Path) -> None:
    repo, worktree = _worktree_merge(tmp_path)
    _git(repo, "checkout", "-q", "-b", "side", "HEAD~1")
    _commit(repo, "g.txt", "side\n")
    _git(repo, "merge", "--no-commit", "--no-ff", "main")
    (repo / "f.txt").write_text("unstaged on a merged file\n")  # git refuses

    response = client.post(f"{URL}/abort-merge")
    body = response.json()

    assert response.status_code == 409, body
    assert body["success"] is False
    assert body["data"]["abortedIn"] == ["worktree"]
    assert "Main project: error:" in body["error"], body
    assert not _merge_head(worktree)
    assert _merge_head(repo)


def test_merge_beside_a_blocked_one_offers_no_button(
    client: TestClient, tmp_path: Path
) -> None:
    repo, worktree = _worktree_merge(tmp_path)
    _git(repo, "merge", "--no-commit", "--no-ff", f"aifactory/{SPEC}", check=False)
    (repo / ".git/REVERT_HEAD").write_text(_git(repo, "rev-parse", "HEAD"))

    assert _flags(client) == (True, True)
    assert _blocked(client)
    assert client.post(f"{URL}/abort-merge").status_code == 409
    assert _merge_head(worktree)


def test_merge_inside_a_rebase_is_refused(client: TestClient, tmp_path: Path) -> None:
    repo = _init(tmp_path / "repo")
    _task(repo, change="clash")
    worktree = repo / ".aifactory/worktrees/tasks" / SPEC
    _commit(repo, "f.txt", "base\n")
    _git(worktree, "merge", "main", check=False)
    _commit(worktree, "f.txt", "both\n")  # the person's resolution
    # Replaying the merge conflicts again: MERGE_HEAD inside an open rebase.
    _git(worktree, "rebase", "-r", "-f", "main~1", check=False)
    assert _merge_head(worktree)

    assert _flags(client) == (False, False)
    assert _blocked(client)
    response = client.post(f"{URL}/abort-merge")

    assert response.status_code == 409, response.json()
    assert "rebase" in response.json()["error"]
    assert _merge_head(worktree)


def test_running_build_is_refused(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, worktree = _worktree_merge(tmp_path)
    service = MagicMock(is_running_anywhere=AsyncMock(return_value=True))
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: service)

    response = client.post(f"{URL}/abort-merge")

    assert response.status_code == 409, response.json()
    assert _merge_head(worktree)
    service.is_running_anywhere.assert_awaited_once_with(f"p:{SPEC}")
