"""#2515: the pull request watcher's fixers run in the task's worktree."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(_ROOT / "apps" / "web-server"))
sys.path.insert(0, str(_ROOT / "apps" / "backend"))

from qa.correction import _GUARD_REPORT, _run_fixer_bg  # noqa: E402
from server.services import pr_endgame  # noqa: E402
from server.services.completion_orchestration import (  # noqa: E402
    run_terminal_completion,
)

SPEC = "001-watch"
BRANCH = f"aifactory/{SPEC}"


def git(cwd: Path, *args: str) -> str:
    ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
    return subprocess.run(
        ["git", *ident, *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(cwd: Path, name: str, text: str) -> None:
    (cwd / name).write_text(text)
    git(cwd, "add", name)
    git(cwd, "commit", "-qm", name)


@pytest.fixture(autouse=True)
def identity(monkeypatch: pytest.MonkeyPatch) -> None:
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "t")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "t@t")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    main = tmp_path / "project"
    main.mkdir()
    git(main, "init", "-qb", "main")
    commit(main, ".gitignore", ".aifactory/\n")
    commit(main, "a.txt", "base\n")
    git(tmp_path, "init", "-q", "--bare", "origin.git")
    git(main, "remote", "add", "origin", str(tmp_path / "origin.git"))
    git(main, "push", "-q", "origin", "main")
    return main


def task_tree(project: Path) -> Path:
    tree = project / ".aifactory/worktrees/tasks" / SPEC
    git(project, "worktree", "add", "-qb", BRANCH, str(tree))
    commit(tree, "a.txt", "task\n")
    git(tree, "push", "-q", "origin", "HEAD")
    return tree


def fixers(project: Path, cwd: Path) -> dict[str, Any]:
    """The closures the completion hands to the watcher."""
    spec = project / ".aifactory/specs" / SPEC
    spec.mkdir(parents=True)
    (spec / "implementation_plan.json").write_text(
        json.dumps({"phases": [{"name": "build", "subtasks": []}]})
    )
    # What the completion gate asks for before the endgame starts.
    (spec / "memory").mkdir()
    (spec / "memory/build_commits.json").write_text(
        json.dumps({"commits": [{"hash": "h1", "subtask_id": "1.1"}]})
    )
    report = b"# QA Report\nApproved\n"
    (spec / "qa_evidence_report.md").write_bytes(report)
    reviewer = {"model": "opus", "provider": "claude", "served_model": None}
    (spec / "qa_evidence.json").write_text(
        json.dumps(
            {
                "status": "approved",
                "reviewer": reviewer,
                "reviewed_head": "h1",
                "report_sha256": hashlib.sha256(report).hexdigest(),
                "qa_cycle": 1,
                "override": None,
                "at": "2026-11-25T00:00:00+00:00",
            }
        )
    )
    coder = {"phase": "coding", "subtask_id": "1.1", "model": "sonnet"}
    (spec / "model_identities.json").write_text(
        json.dumps([{**coder, "provider": "claude", "served_model": None}])
    )
    end = AsyncMock(return_value={"ok": True})
    ctx = {"worktree": cwd, "branch": BRANCH, "base": "main", "repo": "o/r"}
    with (
        patch("server.services.completion.emit_terminal_completion"),
        patch(
            "pfactory.tfactory_client.maybe_auto_handoff_tfactory",
            new=AsyncMock(return_value={"sent": False}),
        ),
        patch(
            "server.services.completion_orchestration._build_wrote_nothing",
            return_value=False,
        ),
        patch.object(pr_endgame, "is_auto_pr_enabled", return_value=True),
        patch.object(pr_endgame, "gather_pr_context", return_value=ctx),
        patch("server.services.merger._ref_sha", return_value="h1"),
        patch.object(pr_endgame, "resolve_pr_reviewer", return_value="aifactory"),
        patch.object(pr_endgame, "run_pr_endgame", end),
        patch("server.services.merger.process_one", return_value={}),
    ):
        asyncio.run(
            run_terminal_completion(
                spec_dir=spec,
                project_path=project,
                spec_id=SPEC,
                task_id=f"proj:{SPEC}",
                backend_path=_ROOT / "apps" / "backend",
                is_terminal=True,
                is_completed=True,
                terminal_status="completed",
                logger=logging.getLogger("t"),
            )
        )
    assert end.await_args is not None
    return dict(end.await_args.kwargs)


def fake_agent(
    edit: Callable[[Path], object], status: str = "fixed", ran: list[Path] | None = None
) -> tuple[Any, Any, Any]:
    async def session(
        _client: Any,
        _spec: Path,
        _n: int,
        _verbose: bool,
        project_dir: Path | None = None,
    ) -> tuple[str, str]:
        assert project_dir is not None
        if ran is not None:
            ran.append(project_dir)
        edit(project_dir)
        return status, ""

    return (
        patch("core.client.create_client", return_value=MagicMock()),
        patch("phase_config.infer_provider_from_model", return_value="claude"),
        patch("qa.fixer.run_qa_fixer_session", session),
    )


def run_with(agent: tuple[Any, Any, Any], fn: Callable[..., Any], *args: Any) -> Any:
    a, b, c = agent
    with a, b, c:
        return fn(*args)


@pytest.mark.parametrize("commits", [False, True])
def test_review_fix_is_committed_and_pushed_from_the_worktree(
    project: Path, commits: bool
) -> None:
    tree = task_tree(project)
    main = git(project, "rev-parse", "HEAD")

    def edit(cwd: Path) -> None:
        if commits:
            commit(cwd, "fix.txt", "fix\n")
        else:
            (cwd / "fix.txt").write_text("fix\n")

    fix_fn = fixers(project, tree)["fix_fn"]
    assert run_with(fake_agent(edit), fix_fn, []) is True
    assert git(project, "rev-parse", "HEAD") == main
    assert git(project, "status", "--porcelain") == ""
    assert git(project.parent / "origin.git", "show", f"{BRANCH}:fix.txt") == "fix"
    assert git(tree, "status", "--porcelain") == ""


@pytest.mark.parametrize("works", [True, False])
def test_a_review_fix_goes_out_with_its_lock_or_not_at_all(
    project: Path, monkeypatch: pytest.MonkeyPatch, works: bool
) -> None:
    """#2692: the watcher pushes by itself, so it renews the locks by itself."""
    from agents import coder, gate_runner  # noqa: PLC0415

    tree = task_tree(project)
    head = git(tree, "rev-parse", "HEAD")
    origin = project.parent / "origin.git"

    def lock(_spec: Path, cwd: Path) -> tuple[None, str | None]:
        if works:
            commit(cwd, "uv.lock", git(cwd, "show", "HEAD:fix.txt"))
        return None, None if works else "no httpx==99"

    fix_fn = fixers(project, tree)["fix_fn"]
    committed = {"provisioning": {"committed": True}}
    monkeypatch.setattr(gate_runner, "plan_environment", lambda _s: committed)
    monkeypatch.setattr(coder, "_gate_environment", lock)
    agent = fake_agent(lambda cwd: (cwd / "fix.txt").write_text("fix\n"))

    assert run_with(agent, fix_fn, []) is works
    if works:
        assert git(origin, "show", f"{BRANCH}:uv.lock") == "fix"
        return
    assert git(origin, "rev-parse", BRANCH) == head
    assert git(tree, "rev-parse", "HEAD") == head
    log = project / ".aifactory/specs" / SPEC / "task_logs.json"
    assert "no httpx==99" in log.read_text()


@pytest.mark.parametrize("commits", [False, True])
def test_a_failed_fix_is_not_pushed_later(project: Path, commits: bool) -> None:
    tree = task_tree(project)
    head = git(tree, "rev-parse", "HEAD")
    fix_fn = fixers(project, tree)["fix_fn"]
    origin = project.parent / "origin.git"

    def half(cwd: Path) -> None:
        if commits:
            commit(cwd, "half.txt", "x\n")
        else:
            (cwd / "half.txt").write_text("x\n")

    assert run_with(fake_agent(half, "error"), fix_fn, []) is False
    assert git(origin, "rev-parse", BRANCH) == head
    assert git(tree, "rev-parse", "HEAD") == head

    good = fake_agent(lambda cwd: (cwd / "fix.txt").write_text("fix\n"))
    assert run_with(good, fix_fn, []) is True
    assert "half.txt" not in git(origin, "ls-tree", "--name-only", BRANCH)
    # The failed work is kept, not thrown away.
    kept = git(tree, "for-each-ref", "--format=%(refname)", "refs/aifactory/")
    assert git(tree, "show", f"{kept}:half.txt") == "x"


@pytest.mark.parametrize(
    "case",
    ["no_worktree", "plain_folder", "other_branch", "other_clone", "linked_main"],
)
def test_no_fixer_without_the_task_worktree(
    project: Path, case: str, caplog: pytest.LogCaptureFixture
) -> None:
    cwd = project
    if case == "plain_folder":
        cwd = project / ".aifactory/worktrees/tasks" / SPEC
        cwd.mkdir(parents=True)
    elif case == "linked_main":
        git(project, "checkout", "-qb", BRANCH)
        cwd = project / ".aifactory/worktrees/tasks" / SPEC
        cwd.parent.mkdir(parents=True)
        cwd.symlink_to(project)
    elif case == "other_branch":
        cwd = task_tree(project)
        git(cwd, "checkout", "-qb", "other")
    elif case == "other_clone":  # a Job-built task: the build clone
        task_tree(project)
        cwd = project.parent / "clone"
        git(
            project.parent,
            "clone",
            "-qb",
            "main",
            str(project.parent / "origin.git"),
            "clone",
        )
        git(cwd, "checkout", "-q", BRANCH)
    main = git(project, "rev-parse", "HEAD")
    hooks = fixers(project, cwd)
    ran: list[Path] = []
    agent = fake_agent(lambda d: (d / "fix.txt").write_text("x"), ran=ran)
    with caplog.at_level(logging.WARNING):
        assert run_with(agent, hooks["fix_fn"], []) is False
        assert run_with(agent, hooks["conflict_fixer"], ["a.txt"], str(cwd)) is False
    assert ran == []
    assert git(project, "rev-parse", "HEAD") == main
    assert git(project, "status", "--porcelain") == ""
    assert "not the task's worktree" in caplog.text


def move_main(project: Path) -> str:
    commit(project, "a.txt", "moved\n")
    git(project, "push", "-q", "origin", "main")
    return git(project, "rev-parse", "HEAD")


def test_a_failed_conflict_fixer_does_not_resolve(project: Path) -> None:
    tree = task_tree(project)
    head = git(tree, "rev-parse", "HEAD")
    move_main(project)

    # The markers are gone, but the fixer reports no fix.
    def half(_cwd: Path) -> None:
        (tree / "a.txt").write_text("half\n")
        (tree / "helper.txt").write_text("x\n")

    agent = fake_agent(half, "error")
    result = run_with(
        agent,
        lambda: pr_endgame.resolve_pr_conflicts(
            str(tree), "main", fixer=fixers(project, tree)["conflict_fixer"]
        ),
    )
    assert not result.resolved
    assert git(tree, "rev-parse", "HEAD") == head
    assert git(tree, "status", "--porcelain") == ""


def test_a_fix_with_markers_left_leaves_no_new_file(project: Path) -> None:
    tree = task_tree(project)
    move_main(project)

    # The fixer reports a fix, but a.txt still has its conflict markers.
    def half(_cwd: Path) -> None:
        (tree / "helper.txt").write_text("x\n")

    result = run_with(
        fake_agent(half),
        lambda: pr_endgame.resolve_pr_conflicts(
            str(tree), "main", fixer=fixers(project, tree)["conflict_fixer"]
        ),
    )
    assert not result.resolved
    assert git(tree, "status", "--porcelain") == ""


@pytest.mark.parametrize("case", ["switches_branch", "commit_fails"])
def test_nothing_is_pushed_after(project: Path, case: str) -> None:
    tree = task_tree(project)
    head = git(tree, "rev-parse", "HEAD")

    def edit(cwd: Path) -> None:
        if case == "switches_branch":
            commit(cwd, "mine.txt", "x\n")
            git(cwd, "checkout", "-qb", "elsewhere")
        else:
            (cwd / git(cwd, "rev-parse", "--git-path", "index.lock")).touch()
        (cwd / "fix.txt").write_text("fix\n")

    fix_fn = fixers(project, tree)["fix_fn"]
    assert run_with(fake_agent(edit), fix_fn, []) is False
    refs = git(project.parent / "origin.git", "for-each-ref", "--format=%(refname)")
    assert "elsewhere" not in refs
    assert git(project.parent / "origin.git", "rev-parse", BRANCH) == head
    assert git(tree, "rev-parse", BRANCH) == head


@pytest.mark.parametrize("renamed", [False, True])
def test_an_env_file_is_not_committed(
    project: Path, renamed: bool, caplog: pytest.LogCaptureFixture
) -> None:
    # Same content as the env file: git pairs the two as a rename.
    commit(project, ".env.example", "SECRET=1\n")
    git(project, "push", "-q", "origin", "main")
    tree = task_tree(project)
    (tree / ".env.local").write_text("SECRET=1\n")

    def edit(cwd: Path) -> None:
        (cwd / "fix.txt").write_text("fix\n")
        if renamed:
            (cwd / ".env.example").unlink()

    fix_fn = fixers(project, tree)["fix_fn"]
    assert run_with(fake_agent(edit), fix_fn, []) is True
    assert "not committed: .env.local" in caplog.text
    pushed = git(project.parent / "origin.git", "ls-tree", "--name-only", BRANCH)
    assert "fix.txt" in pushed
    assert ".env.local" not in pushed


def checks(*numbers: int) -> str:
    return "def test_a():\n" + "".join(f"    assert {n}\n" for n in numbers)


@pytest.mark.parametrize("commits", [False, True])
@pytest.mark.parametrize("weakens", [False, True])
def test_a_fix_that_weakens_a_test_is_not_pushed(
    project: Path, weakens: bool, commits: bool
) -> None:
    (project / "tests").mkdir()
    commit(project, "tests/test_a.py", checks(1, 2))
    git(project, "push", "-q", "origin", "main")
    tree = task_tree(project)
    # The pull request's own earlier change does not count against the fixer.
    commit(tree, "tests/test_a.py", checks(1))
    git(tree, "push", "-q", "origin", "HEAD")
    head = git(tree, "rev-parse", "HEAD")
    fix_fn = fixers(project, tree)["fix_fn"]
    after = checks() + "    pass\n" if weakens else checks(3)

    def edit(cwd: Path) -> None:
        (cwd / "tests/test_a.py").write_text(after)
        if commits:
            git(cwd, "commit", "-qam", "fix")

    assert run_with(fake_agent(edit), fix_fn, []) is not weakens
    report = project / ".aifactory/specs" / SPEC / _GUARD_REPORT
    assert json.loads(report.read_text())["ok"] is not weakens
    origin = project.parent / "origin.git"
    if weakens:
        assert git(origin, "rev-parse", BRANCH) == head
        assert git(tree, "rev-parse", "HEAD") == head
        kept = git(tree, "for-each-ref", "--format=%(refname)", "refs/aifactory/")
        assert git(tree, "show", f"{kept}:tests/test_a.py") == after.strip()
    else:
        assert git(origin, "show", f"{BRANCH}:tests/test_a.py") == after.strip()


# What main and the pull request did to a test file that held asserts 1, 2, 3,
# and what the fixer leaves.
REBASES = {
    "keeps_both_sides": (checks(11, 2, 3, 4), checks(10, 2), checks(11, 2, 4), True),
    "drops_the_bases_test": (checks(11, 2, 3, 4), checks(10, 2), checks(10, 2), False),
    "drops_the_prs_new_test": (
        checks(11, 2, 3),
        checks(10, 2, 3, 5),
        checks(11, 2, 3),
        False,
    ),
}


@pytest.mark.parametrize("case", list(REBASES))
def test_a_rebase_is_compared_with_both_sides(project: Path, case: str) -> None:
    base, pr, result_text, ok = REBASES[case]
    (project / "tests").mkdir()
    commit(project, "tests/test_a.py", checks(1, 2, 3))
    git(project, "push", "-q", "origin", "main")
    tree = task_tree(project)
    # One commit each, so the rebase stops once.
    for where, text, how in ((tree, pr, "--amend"), (project, base, "--no-amend")):
        (where / "tests/test_a.py").write_text(text)
        git(where, "add", "tests/test_a.py")
        git(where, "commit", how, "-qm", "test")
    head = git(tree, "rev-parse", "HEAD")
    move_main(project)

    def edit(cwd: Path) -> None:
        (cwd / "a.txt").write_text("both\n")
        (cwd / "tests/test_a.py").write_text(result_text)

    result = run_with(
        fake_agent(edit),
        lambda: pr_endgame.resolve_pr_conflicts(
            str(tree), "main", fixer=fixers(project, tree)["conflict_fixer"]
        ),
    )
    assert result.resolved is ok, result.reason
    if not ok:
        assert result.reason == "fixer did not resolve the conflicts"
        assert git(tree, "rev-parse", "HEAD") == head
        assert git(tree, "status", "--porcelain") == ""


def test_a_rebase_fixer_may_not_delete_a_test_the_base_brought(project: Path) -> None:
    tree = task_tree(project)
    head = git(tree, "rev-parse", "HEAD")
    (project / "tests").mkdir()
    commit(project, "tests/test_new.py", checks(1))
    move_main(project)

    def edit(cwd: Path) -> None:
        (cwd / "a.txt").write_text("both\n")
        (cwd / "tests/test_new.py").unlink()

    result = run_with(
        fake_agent(edit),
        lambda: pr_endgame.resolve_pr_conflicts(
            str(tree), "main", fixer=fixers(project, tree)["conflict_fixer"]
        ),
    )
    assert result.reason == "fixer did not resolve the conflicts"
    assert git(tree, "rev-parse", "HEAD") == head


def test_no_watcher_fixer_runs_without_a_baseline(project: Path) -> None:
    tree = task_tree(project)
    spec = project / ".aifactory/specs" / SPEC
    spec.mkdir(parents=True)
    ran: list[Path] = []
    agent = fake_agent(lambda _d: None, ran=ran)
    assert run_with(agent, lambda: asyncio.run(_run_fixer_bg(spec, tree=tree))) is False
    assert ran == []


@pytest.mark.parametrize("commits", [False, True])
def test_conflict_fixer_resolves_in_the_worktree(project: Path, commits: bool) -> None:
    tree = task_tree(project)
    git(tree, "commit", "-q", "--amend", "--no-edit", "--author=Dev <d@d>")
    main = move_main(project)
    env_file = tree / ".env.local"
    env_file.write_text("SECRET=1\n")
    ran: list[Path] = []

    def edit(cwd: Path) -> None:
        request = project / ".aifactory/specs" / SPEC / "QA_FIX_REQUEST.md"
        assert "Do not run git rebase --continue" in request.read_text()
        (cwd / "a.txt").write_text("both\n")
        if commits:  # the fixer prompt asks it to commit, also mid-rebase
            git(cwd, "commit", "-qam", "resolve")

    result = run_with(
        fake_agent(edit, ran=ran),
        lambda: pr_endgame.resolve_pr_conflicts(
            str(tree), "main", fixer=fixers(project, tree)["conflict_fixer"]
        ),
    )
    assert ran == [tree]
    assert result.resolved, result.detail
    assert (tree / "a.txt").read_text() == "both\n"
    assert git(tree, "rev-parse", "--abbrev-ref", "HEAD") == BRANCH
    assert git(tree, "merge-base", "HEAD", "main") == main
    # The replayed commit keeps its message and author.
    assert git(tree, "log", "--format=%s by %an", "main..HEAD") == "a.txt by Dev"
    assert ".env.local" not in git(tree, "ls-files")
    assert env_file.exists()
    assert git(project, "rev-parse", "HEAD") == main
    assert git(project, "status", "--porcelain") == ""


@pytest.mark.parametrize("case", ["stops_again", "completes", "skips"])
def test_a_fixer_that_moves_the_rebase_loses_no_commit(
    project: Path, case: str
) -> None:
    tree = task_tree(project)
    # A second commit: one that conflicts too, or one that replays cleanly.
    name = "b.txt" if case == "stops_again" else "c.txt"
    commit(tree, name, "task two\n")
    head = git(tree, "rev-parse", "HEAD")
    if case == "stops_again":
        commit(project, "b.txt", "moved b\n")
    move_main(project)

    def rebase(step: str) -> None:
        subprocess.run(
            ["git", "-c", "core.editor=true", "rebase", step],
            cwd=tree,
            capture_output=True,
            check=False,
        )

    def edit(_cwd: Path) -> None:
        if case == "skips":
            rebase("--skip")
            return
        (tree / "a.txt").write_text("both\n")
        git(tree, "add", "a.txt")
        rebase("--continue")
        if case == "stops_again":
            (tree / "b.txt").write_text("both b\n")
            git(tree, "add", "b.txt")

    result = run_with(
        fake_agent(edit),
        lambda: pr_endgame.resolve_pr_conflicts(
            str(tree), "main", fixer=fixers(project, tree)["conflict_fixer"]
        ),
    )
    assert not result.resolved
    assert git(tree, "rev-parse", "--abbrev-ref", "HEAD") == BRANCH
    assert git(tree, "rev-parse", "HEAD") == head


@pytest.mark.parametrize("case", ["build_clone", "plain_folder"])
def test_the_watch_does_not_rebase_another_folder(project: Path, case: str) -> None:
    task_tree(project)
    if case == "build_clone":  # a Job-built task: the clone is on the base branch
        cwd = project.parent / "clone"
        git(
            project.parent,
            "clone",
            "-qb",
            "main",
            str(project.parent / "origin.git"),
            "clone",
        )
        commit(cwd, "local.txt", "local\n")
    else:
        cwd = project / ".aifactory/worktrees/tasks" / "plain"
        cwd.mkdir()
    # The base moves on the remote; the folder's repository is behind it.
    other = project.parent / "other"
    git(
        project.parent,
        "clone",
        "-qb",
        "main",
        str(project.parent / "origin.git"),
        "other",
    )
    commit(other, "new.txt", "new\n")
    git(other, "push", "-q", "origin", "main")
    remote = git(other, "rev-parse", "HEAD")
    if case == "plain_folder":
        shutil.rmtree(project / ".aifactory/worktrees/tasks" / SPEC)
        git(project, "worktree", "prune")
        cwd = cwd.rename(cwd.with_name(SPEC))
    head = git(cwd, "rev-parse", "HEAD")
    hooks = fixers(project, cwd)

    def runner(argv: list[str], where: str | None = None) -> Any:
        if argv[0] != "gh":
            return pr_endgame._default_runner(argv, where)
        joined = " ".join(argv)
        if "pr merge" in joined:
            return pr_endgame.CmdResult(1, "", "merge conflict")
        dirty = '{"mergeable": "CONFLICTING", "mergeStateStatus": "DIRTY"}'
        return pr_endgame.CmdResult(0, dirty if "mergeable" in joined else "", "")

    result = asyncio.run(
        pr_endgame.watch_and_finish(
            owner="o",
            repo="r",
            pr=1,
            auto_merge=True,
            require_copilot=False,
            review_fn=lambda: pr_endgame.ReviewState(verdict="approved"),
            worktree=str(cwd),
            poll_interval=0,
            runner=runner,
            **{k: v for k, v in hooks.items() if k.startswith("conflict_")},
        )
    )
    assert git(cwd, "rev-parse", "HEAD") == head
    assert git(project.parent / "origin.git", "rev-parse", "main") == remote
    assert result["reason"] == "merge_conflict_unresolved"
