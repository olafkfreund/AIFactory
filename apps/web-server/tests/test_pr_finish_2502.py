"""#2502: newer commits after a merged PR, and a failed merge in the endgame.

Part 1 uses real local git repositories and a fake ``gh``; part 2 a fake runner.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from server.project_registry import save_projects
from server.routes import pr
from server.services import approval, merger
from server.services.pr_endgame import CmdResult, ReviewState, watch_and_finish

SPEC_ID = "001-task"
BRANCH = "aifactory/001-task"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed git argv on a temp repo
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],  # noqa: S607 - git from PATH, as the code under test
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name)
    _git(repo, "add", name)
    _git(repo, "commit", "-qm", name)
    return _git(repo, "rev-parse", "HEAD")


class Repos:
    """origin + the project checkout; PR #50 was squash-merged at ``pr_head``."""

    def __init__(self, tmp_path: Path) -> None:
        self.origin = tmp_path / "origin.git"
        self.project = tmp_path / "repo"
        _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(self.origin))
        _git(tmp_path, "clone", "-q", str(self.origin), str(self.project))
        _commit(self.project, "base")
        _git(self.project, "push", "-q", "origin", "HEAD:main")
        _git(self.project, "checkout", "-qb", BRANCH)
        self.first = _commit(self.project, "f")
        self.pr_head = _commit(self.project, "f2")
        _git(self.project, "push", "-q", "origin", BRANCH)
        # GitHub keeps the PR head under refs/pull even after the branch goes.
        _git(self.origin, "update-ref", "refs/pull/50/head", self.pr_head)
        _git(self.project, "checkout", "-q", "main")
        _git(self.project, "merge", "-q", "--squash", BRANCH)
        _git(self.project, "commit", "-qm", "squash")
        _git(self.project, "push", "-q", "origin", "main")

    def add(self, name: str, *, push: bool) -> None:
        _git(self.project, "checkout", "-q", BRANCH)
        _commit(self.project, name)
        if push:
            _git(self.project, "push", "-q", "origin", BRANCH)
        _git(self.project, "checkout", "-q", "main")

    def delete_remote_branch(self) -> None:
        _git(self.project, "push", "-q", "origin", "--delete", BRANCH)


class Gh:
    def __init__(self, head: str) -> None:
        self.head = head
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], **_: Any) -> dict[str, Any]:
        self.calls.append(args)
        if args[:2] == ["pr", "list"]:
            found = {"number": 50, "state": "MERGED", "url": "u/50"}
            return {
                "success": True,
                "output": json.dumps([{**found, "headRefOid": self.head}]),
            }
        if args[:2] == ["pr", "create"]:
            return {"success": True, "output": "https://github.com/o/r/pull/51"}
        return {"success": True, "output": ""}


def _merge(repos: Repos) -> tuple[bool, str]:
    spec_dir = repos.project / ".aifactory" / "specs" / SPEC_ID
    spec_dir.mkdir(parents=True, exist_ok=True)
    with patch.object(approval, "run_gh_command", Gh(repos.pr_head)):
        result: tuple[bool, str] = approval.merge_pull_request(
            repos.project, BRANCH, spec_dir
        )
        return result


def test_merged_pr_covering_the_branch_counts(tmp_path: Path) -> None:
    assert _merge(Repos(tmp_path))[0] is True


@pytest.mark.parametrize("push", [False, True])
def test_newer_commit_is_not_reported_as_merged(tmp_path: Path, push: bool) -> None:
    repos = Repos(tmp_path)
    repos.add("g", push=push)
    merged, detail = _merge(repos)
    assert merged is False
    assert "newer commits" in detail


def test_newer_commit_only_on_origin_is_seen(tmp_path: Path) -> None:
    repos = Repos(tmp_path)
    repos.add("g", push=True)
    _git(repos.project, "branch", "-f", BRANCH, repos.pr_head)
    assert "newer commits" in _merge(repos)[1]


def test_deleted_remote_branch_and_stale_local_head_count(tmp_path: Path) -> None:
    repos = Repos(tmp_path)
    repos.delete_remote_branch()
    # A checkout that never had the PR head: it must come from refs/pull.
    fresh = tmp_path / "fresh"
    _git(tmp_path, "clone", "-q", "--no-local", str(repos.origin), str(fresh))
    _git(fresh, "fetch", "-q", str(repos.project), repos.first)
    _git(fresh, "branch", BRANCH, repos.first)
    repos.project = fresh
    assert _merge(repos)[0] is True


def test_deleted_remote_branch_with_local_commit_is_refused(tmp_path: Path) -> None:
    repos = Repos(tmp_path)
    repos.delete_remote_branch()
    repos.add("g", push=False)
    assert "newer commits" in _merge(repos)[1]


def test_unreadable_origin_is_not_reported_as_merged(tmp_path: Path) -> None:
    repos = Repos(tmp_path)
    repos.origin.rename(tmp_path / "gone")
    merged, detail = _merge(repos)
    assert merged is False
    assert "could not confirm" in detail


def test_newer_commit_only_in_the_task_clone_is_seen(tmp_path: Path) -> None:
    repos = Repos(tmp_path)
    clone = tmp_path / "task"
    _git(tmp_path, "clone", "-q", "-b", BRANCH, str(repos.origin), str(clone))
    _commit(clone, "g")
    with patch.object(approval, "task_repo_dir", return_value=clone):
        assert "newer commits" in _merge(repos)[1]


@pytest.mark.parametrize(("newer", "action"), [(True, "skipped"), (False, "merged")])
def test_merger_marks_done_only_a_covering_merged_pr(
    tmp_path: Path, newer: bool, action: str
) -> None:
    repos = Repos(tmp_path)
    if newer:
        repos.add("g", push=False)
    ctx = {
        "provider": "github",
        "repo": "o/r",
        "branch": BRANCH,
        "base": "main",
        "worktree": repos.project,
    }
    found = (True, 50, "MERGED", repos.pr_head)
    with (
        patch.object(merger.pe, "gather_pr_context", return_value=ctx),
        patch.object(merger.pe, "_is_github", return_value=True),
        patch.object(merger, "_find_pr", return_value=found),
    ):
        out = merger.process_one("proj", repos.project, tmp_path / SPEC_ID)
    assert out["action"] == action, out


def _create_pr(repos: Repos, gh: Gh, worktree: bool = True) -> dict[str, Any]:
    spec_dir = repos.project / ".aifactory" / "specs" / SPEC_ID
    spec_dir.mkdir(parents=True, exist_ok=True)
    save_projects({"proj": {"path": str(repos.project), "name": "proj"}})
    with (
        patch.object(pr, "resolve_task_branch_fetching", return_value=(BRANCH, None)),
        patch.object(
            pr, "task_repo_dir", return_value=repos.project if worktree else None
        ),
        patch.object(pr.qa_gate, "check", return_value=None),
        patch("server.routes.github.run_gh_command", gh),
        patch("server.services.approval.run_gh_command", gh),
        patch("server.routes.github._use_provider_api", return_value=False),
    ):
        out = asyncio.run(pr.create_pr_from_task(f"proj:{SPEC_ID}", _access={}))
    # A refusal comes back as a JSONResponse (honest_status).
    return out if isinstance(out, dict) else json.loads(out.body)


def test_create_pr_opens_a_new_pr_for_newer_commits(tmp_path: Path) -> None:
    repos = Repos(tmp_path)
    repos.add("g", push=False)
    gh = Gh(repos.pr_head)
    body = _create_pr(repos, gh)
    assert body["success"] is True, body
    assert body["data"]["prUrl"].endswith("/51")
    assert _git(repos.origin, "rev-parse", BRANCH) == _git(
        repos.project, "rev-parse", BRANCH
    )


def test_create_pr_pushes_nothing_when_the_branch_diverged(tmp_path: Path) -> None:
    repos = Repos(tmp_path)
    repos.add("g", push=True)
    _git(repos.project, "branch", "-f", BRANCH, repos.pr_head)
    repos.add("h", push=False)
    remote = _git(repos.origin, "rev-parse", BRANCH)
    gh = Gh(repos.pr_head)
    body = _create_pr(repos, gh)
    assert body["success"] is False
    assert "diverged" in body["error"]
    assert _git(repos.origin, "rev-parse", BRANCH) == remote
    assert not any(c[:2] == ["pr", "create"] for c in gh.calls)


def test_create_pr_still_returns_a_covering_merged_pr(tmp_path: Path) -> None:
    repos = Repos(tmp_path)
    gh = Gh(repos.pr_head)
    body = _create_pr(repos, gh)
    assert body["data"]["existing"] is True
    assert not any(c[:2] == ["pr", "create"] for c in gh.calls)


def test_create_pr_without_a_worktree_says_what_to_do(tmp_path: Path) -> None:
    repos = Repos(tmp_path)
    repos.add("g", push=True)
    _git(repos.project, "checkout", "-q", "main")
    body = _create_pr(repos, Gh(repos.pr_head), worktree=False)
    assert body["success"] is False
    assert "open the pull request on GitHub" in body["error"]


def test_create_pr_pushes_nothing_when_origin_is_unreadable(tmp_path: Path) -> None:
    repos = Repos(tmp_path)
    repos.origin.rename(tmp_path / "gone")
    gh = Gh(repos.pr_head)
    body = _create_pr(repos, gh)
    assert body["success"] is False
    assert "could not confirm" in body["error"]
    assert not any(c[:2] == ["pr", "create"] for c in gh.calls)


def test_broken_task_worktree_is_not_reported_as_merged(tmp_path: Path) -> None:
    repos = Repos(tmp_path)
    repos.delete_remote_branch()
    broken = repos.project / ".aifactory" / "worktrees" / "tasks" / SPEC_ID
    broken.mkdir(parents=True)
    (broken / ".git").write_text("gitdir: /nonexistent\n")
    merged, detail = _merge(repos)
    assert merged is False
    assert "could not confirm" in detail


# --- part 2 -----------------------------------------------------------------


class Runner:
    def __init__(self, merges: list[CmdResult | Exception], view: CmdResult) -> None:
        self.merges = merges
        self.view = view
        self.calls: list[str] = []

    def __call__(self, argv: list[str], cwd: str | None = None) -> CmdResult:  # noqa: ARG002 - Runner signature
        joined = " ".join(argv)
        self.calls.append(joined)
        if joined.startswith("gh pr merge"):
            res = self.merges.pop(0) if len(self.merges) > 1 else self.merges[0]
            if isinstance(res, Exception):
                raise res
            return res
        if "mergeStateStatus" in joined:
            return self.view
        return CmdResult(0, "", "")

    def count(self, marker: str) -> int:
        return sum(marker in c for c in self.calls)


_OK = CmdResult(0, "", "")
_RATE = CmdResult(1, "", "HTTP 403: API rate limit exceeded")


_PROTECTED = CmdResult(
    1, "", "Pull request is not mergeable: the base branch policy prohibits it"
)


def _state(mergeable: str, status: str) -> CmdResult:
    return CmdResult(
        0, json.dumps({"mergeable": mergeable, "mergeStateStatus": status}), ""
    )


async def _watch(runner: Runner, **kwargs: Any) -> dict[str, Any]:
    out: dict[str, Any] = await watch_and_finish(
        owner="o",
        repo="r",
        pr=7,
        auto_merge=True,
        review_fn=lambda: ReviewState(verdict="approved", copilot_approved=True),
        conflict_fixer=lambda _files, _wt: True,
        worktree="/wt",
        runner=runner,
        poll_interval=0,
        max_minutes=1,
        **kwargs,
    )
    return out


@pytest.mark.parametrize(
    ("failure", "view"),
    [
        (_RATE, _state("MERGEABLE", "CLEAN")),
        (_RATE, _RATE),
        (subprocess.TimeoutExpired("gh", 1), _state("UNKNOWN", "UNKNOWN")),
    ],
)
@pytest.mark.parametrize("gated", [False, True])
def test_temporary_error_is_retried_without_rewriting(
    failure: CmdResult | Exception, view: CmdResult, gated: bool
) -> None:
    runner = Runner([failure, _OK], view)
    if gated:
        with patch("server.services.pr_endgame._pr_head", return_value="approved-head"):
            out = asyncio.run(_watch(runner, merge_gate=lambda _head: True))
    else:
        out = asyncio.run(_watch(runner))
    assert out["merged"] is True
    assert runner.count("gh pr merge") == 2
    assert runner.count("git rebase") == runner.count("git push") == 0


@pytest.mark.parametrize("refusal", [_RATE, _PROTECTED])
def test_lasting_refusal_ends_as_merge_failed(refusal: CmdResult) -> None:
    runner = Runner([refusal], _state("MERGEABLE", "BLOCKED"))
    out = asyncio.run(_watch(runner))
    assert (out["merged"], out["reason"]) == (False, "merge_failed")
    assert runner.count("git rebase") == runner.count("git push") == 0
    assert runner.count("update-branch") == 0


def test_later_pending_review_is_not_reported_as_merge_failed() -> None:
    states = [ReviewState(verdict="approved", copilot_approved=True)]

    def review() -> ReviewState:
        return states.pop() if states else ReviewState(verdict="pending")

    out = asyncio.run(
        watch_and_finish(
            owner="o",
            repo="r",
            pr=7,
            auto_merge=True,
            review_fn=review,
            runner=Runner([_RATE], _state("MERGEABLE", "CLEAN")),
            poll_interval=0,
            max_minutes=1,
        )
    )
    assert out["verdict"] == "pending"
    assert out["reason"].startswith("review_timeout")


@pytest.mark.parametrize(
    "view", [_state("CONFLICTING", "DIRTY"), _state("MERGEABLE", "BEHIND")]
)
def test_conflict_or_out_of_date_rebases(view: CmdResult) -> None:
    runner = Runner([_RATE, _OK], view)
    out = asyncio.run(_watch(runner))
    assert out["merged"] is True
    assert runner.count("git rebase") == 1
    assert runner.count("git push --force-with-lease") == 1
