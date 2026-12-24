"""`--merge` with a dirty base working tree (#485, #2380).

The smart-merge step rewrites .gitignore in the base working tree before the
git merge. #485 stashed and dropped that edit, which also dropped the user's own
work (#2380). The merge is now refused and the file is kept; committing it is
enough to continue.
"""

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "apps" / "backend"))

from worktree import WorktreeManager  # noqa: E402


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def test_merge_refuses_and_keeps_dirty_gitignore_in_base(temp_git_repo: Path):
    # Base main: commit a tracked .gitignore.
    (temp_git_repo / ".gitignore").write_text("*.log\n")
    _git(temp_git_repo, "add", ".gitignore")
    _git(temp_git_repo, "commit", "-m", "add gitignore")

    mgr = WorktreeManager(temp_git_repo, base_branch="main")
    info = mgr.create_worktree("001-feature")
    wt = Path(info.path)

    # Worktree branch: add new files + change .gitignore, then commit.
    (wt / "main.go").write_text("package main\nfunc main() {}\n")
    (wt / ".gitignore").write_text("*.log\n/bin\n")
    _git(wt, "add", ".")
    _git(wt, "commit", "-m", "feature: main.go + gitignore")

    # Simulate the smart-merge dirtying the base working tree's .gitignore.
    (temp_git_repo / ".gitignore").write_text("*.log\n# touched by smart-merge\n")
    assert _git(temp_git_repo, "status", "--porcelain").stdout.strip(), (
        "base should be dirty"
    )

    assert mgr.merge_worktree("001-feature", delete_after=True) is False

    assert (
        temp_git_repo / ".gitignore"
    ).read_text() == "*.log\n# touched by smart-merge\n"
    assert not (temp_git_repo / "main.go").exists(), "nothing was merged"
    assert _git(temp_git_repo, "stash", "list").stdout == ""
    assert wt.exists()


def _merge_with_spec(repo: Path):
    mgr = WorktreeManager(repo, base_branch="main")
    info = mgr.create_worktree("001-feature")
    wt = Path(info.path)
    (wt / "f.txt").write_text("x\n")
    _git(wt, "add", "f.txt")
    _git(wt, "commit", "-m", "feature")
    spec = repo / ".aifactory" / "specs" / "001-feature"
    spec.mkdir(parents=True)
    (spec / "requirements.json").write_text(
        json.dumps(
            {
                "agent_identity": "coder-1",
                "originator": "alice",
                "intake": {"autonomy_tier": "medium"},
            }
        )
    )
    assert mgr.merge_worktree("001-feature", delete_after=False, no_commit=False)
    return info.branch


def test_merge_commit_carries_trailers_when_flag_on(temp_git_repo, monkeypatch):
    monkeypatch.setenv("AIFACTORY_AGENT_COMMIT_TRAILERS", "1")
    branch = _merge_with_spec(temp_git_repo)
    assert (
        _git(temp_git_repo, "log", "-1", "--format=%s").stdout.strip()
        == f"aifactory: Merge {branch}"
    )
    assert _git(temp_git_repo, "log", "-1", "--format=%(trailers:only)").stdout.split(
        "\n"
    )[:3] == [
        "Agent-Identity: coder-1",
        "Autonomy-Tier: medium",
        "Originator: alice",
    ]


def test_merge_commit_has_no_trailers_when_flag_off(temp_git_repo, monkeypatch):
    monkeypatch.delenv("AIFACTORY_AGENT_COMMIT_TRAILERS", raising=False)
    branch = _merge_with_spec(temp_git_repo)
    assert (
        _git(temp_git_repo, "log", "-1", "--format=%B").stdout.strip()
        == f"aifactory: Merge {branch}"
    )
