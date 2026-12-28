"""#2535: a correction fixer runs in the task's worktree and leaves no unchecked commit."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

TEST_FILE = "def test_a():\n    assert 1 == 1\n    assert 2 == 2\n"


def _git(cwd: Path, *args: str) -> str:
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args]
    return subprocess.run(  # noqa: S603
        cmd, cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _project(tmp_path: Path, *, worktree: bool) -> tuple[Path, Path]:
    """A project with a handback record, and with or without the task worktree."""
    project = tmp_path / "project"
    project.mkdir()
    _git(project, "init", "-q", "-b", "main")
    (project / ".gitignore").write_text(".aifactory/\n")
    (project / "test_a.py").write_text(TEST_FILE)
    _git(project, "add", "-A")
    _git(project, "commit", "-qm", "base")
    spec = project / ".aifactory/specs/001"
    spec.mkdir(parents=True)
    (spec / "handback_received.json").write_text('{"tfactory_task_id":"t1"}')
    tree = project / ".aifactory/worktrees/tasks/001"
    if worktree:
        _git(project, "worktree", "add", "-q", "-b", "aifactory/001", str(tree))
    return spec, tree


@pytest.fixture
def fixer_session(monkeypatch: pytest.MonkeyPatch):
    """Replace the agent: ``do(project_dir)`` is what the fixer does."""
    import phase_config
    from core import client as client_module
    from core import contract_trust
    from qa import correction, fixer

    state: dict = {"ran_in": [], "published": []}

    class Client:
        async def __aenter__(self) -> Client:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

    async def run(*_args: object, project_dir: Path, **_kwargs: object):
        state["ran_in"].append(project_dir)
        return state["do"](project_dir), None

    async def publish(*args: object) -> bool:
        state["published"].append(args)
        return True

    state["real_publish"] = correction.publish_correction
    monkeypatch.setattr(
        contract_trust, "trusted_contract", lambda *_a: ("legacy", None, "")
    )
    monkeypatch.setattr(client_module, "create_client", lambda *_a, **_k: Client())
    monkeypatch.setattr(phase_config, "get_phase_model", lambda *_a: "claude")
    monkeypatch.setattr(phase_config, "get_phase_thinking_budget", lambda *_a: None)
    monkeypatch.setattr(phase_config, "infer_provider_from_model", lambda *_a: "claude")
    monkeypatch.setattr(fixer, "run_qa_fixer_session", run)
    monkeypatch.setattr(correction, "publish_correction", publish)
    return state


@pytest.mark.asyncio
async def test_handback_without_a_worktree_starts_no_fixer(
    tmp_path: Path, fixer_session: dict
) -> None:
    from qa import correction

    spec, _tree = _project(tmp_path, worktree=False)
    project = spec.parents[2]
    _git(project, "checkout", "-qb", "aifactory/001")  # the checkout to protect
    fixer_session["do"] = lambda _d: "fixed"
    assert not await correction._run_fixer_bg(spec)
    assert fixer_session["ran_in"] == []


@pytest.mark.parametrize(
    "how", ["weakens a test", "reports no fix", "crashes", "weakens then crashes"]
)
@pytest.mark.asyncio
async def test_refused_handback_leaves_nothing_on_the_task_branch(
    tmp_path: Path, fixer_session: dict, how: str
) -> None:
    from qa import correction

    spec, tree = _project(tmp_path, worktree=True)
    base = _git(tree, "rev-parse", "HEAD")

    def do(project_dir: Path) -> str:
        weak = how.startswith("weakens")
        if weak:
            (project_dir / "test_a.py").write_text("def test_a():\n    pass\n")
        (project_dir / "committed.txt").write_text("x")
        _git(project_dir, "add", "-A")
        _git(project_dir, "commit", "-qm", "fixer")
        (project_dir / "leftover.txt").write_text("y")
        if how.endswith("crashes"):
            raise RuntimeError("boom")
        return "fixed" if weak else "error"

    fixer_session["do"] = do
    assert not await correction._run_fixer_bg(spec)
    assert fixer_session["published"] == []
    assert _git(tree, "rev-parse", "HEAD") == base
    assert _git(tree, "status", "--porcelain") == ""
    # Nothing is lost: the fixer's work is kept under a ref.
    ref = _git(tree, "for-each-ref", "--format=%(refname)", "refs/aifactory/failed-fix")
    kept = _git(tree, "ls-tree", "--name-only", "-r", ref)
    assert {"committed.txt", "leftover.txt"} <= set(kept.split())
    # The report describes the fixer's tree, not the one put back.
    report = json.loads((spec / "handback_assertion_guard.json").read_text())
    assert report["ok"] is not how.startswith("weakens")


@pytest.mark.asyncio
async def test_handback_whose_guard_cannot_run_is_not_published(
    tmp_path: Path, fixer_session: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qa import correction

    spec, _tree = _project(tmp_path, worktree=True)
    monkeypatch.setattr(
        correction,
        "check_fix_cycle_assertions",
        lambda *_a: {"ok": True, "violations": [], "skipped": "error"},
    )
    fixer_session["do"] = lambda _d: "fixed"
    assert not await correction._run_fixer_bg(spec)
    assert fixer_session["published"] == []


@pytest.mark.asyncio
async def test_good_handback_is_published_from_the_worktree(
    tmp_path: Path, fixer_session: dict
) -> None:
    from qa import correction

    spec, tree = _project(tmp_path, worktree=True)

    def do(project_dir: Path) -> str:
        (project_dir / "fix.txt").write_text("x")
        return "fixed"

    fixer_session["do"] = do
    assert await correction._run_fixer_bg(spec)
    assert fixer_session["ran_in"] == [tree]
    assert [a[1] for a in fixer_session["published"]] == [tree]
    assert (tree / "fix.txt").exists()


@pytest.mark.asyncio
async def test_handback_never_publishes_what_was_left_in_the_worktree(
    tmp_path: Path, fixer_session: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refused note leaves its files; the next hand-back must not push them."""
    from pfactory import tfactory_client
    from qa import correction

    async def sent(*_args: object, **_kwargs: object) -> dict:
        return {"sent": True}

    monkeypatch.setattr(correction, "publish_correction", fixer_session["real_publish"])
    monkeypatch.setattr(tfactory_client, "send_fix_completed", sent)
    monkeypatch.setattr(tfactory_client, "_build_branch", lambda *_a: "aifactory/001")
    spec, tree = _project(tmp_path, worktree=True)
    remote = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(remote))
    _git(tree, "remote", "add", "origin", str(remote))
    (tree / "test_a.py").write_text("def test_a():\n    pass\n")
    (tree / ".env.local").write_text("X=1\n")

    def do(project_dir: Path) -> str:
        (project_dir / "fix.txt").write_text("x")
        return "fixed"

    fixer_session["do"] = do
    assert await correction._run_fixer_bg(spec)
    pushed = _git(remote, "ls-tree", "--name-only", "-r", "aifactory/001").split()
    assert "fix.txt" in pushed and ".env.local" not in pushed
    assert _git(remote, "show", "aifactory/001:test_a.py") == TEST_FILE.strip()
    # Kept, not lost.
    ref = _git(tree, "for-each-ref", "--format=%(refname)", "refs/aifactory/failed-fix")
    assert _git(tree, "show", f"{ref}:test_a.py") == "def test_a():\n    pass"
    assert (tree / ".env.local").exists()
