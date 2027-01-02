"""#2692: a correction is published with lock files that fit it, or not at all.

Real git against a local bare repository; the agent, the Nix Job and TFactory are stand-ins.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

_ROOT = Path(__file__).parent.parent
for _p in (_ROOT / "apps" / "web-server", _ROOT / "apps" / "backend", _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from agents import gate_runner  # noqa: E402 # type: ignore[import-not-found]
from qa import correction  # noqa: E402 # type: ignore[import-not-found]
from server.services import agent_job_backend  # noqa: E402
from test_committed_env import (  # noqa: E402,F401 # type: ignore[import-not-found]
    _env,
    job,
)
from test_correction_worktree import (  # noqa: E402,F401 # type: ignore[import-not-found]
    _git,
    _project,
    fixer_session,
)
from test_paused_correction import (  # noqa: E402,F401 # type: ignore[import-not-found]
    BRANCH,
    _kept,
    _log_text,
    _origin,
    report,
)

LOCK = "tr a-z A-Z < pyproject.toml > uv.lock"  # it shows which project file it was made from
FIX = "needs httpx"


@pytest.fixture
def app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    job: Any,  # noqa: F811
    fixer_session: dict[str, Any],  # noqa: F811
) -> tuple[Path, Path, Path, Any]:
    """A pushed task whose fixer adds a dependency: spec, worktree, origin, the Job."""
    for name in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{name}_NAME", "t")
        monkeypatch.setenv(f"{name}_EMAIL", "t@example.test")
    for name, value in (("GATES", "true"), ("BACKEND", "nixjob"), ("IMAGE", "img")):
        monkeypatch.setenv(f"AIFACTORY_SANDBOX_{name}", value)
    monkeypatch.setattr(gate_runner, "_nix_kube_runner", lambda *_a, **_k: job)
    monkeypatch.setattr(correction, "publish_correction", fixer_session["real_publish"])
    spec, tree = _project(tmp_path, worktree=True)
    (spec / "implementation_plan.json").write_text(json.dumps({"environment": _env()}))
    (tree / "pyproject.toml").write_text("")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-qm", "app")

    def do(project_dir: Path) -> str:
        (project_dir / "pyproject.toml").write_text(FIX)
        return "fixed"

    fixer_session["do"] = do
    return spec, tree, _origin(tmp_path, tree), job


async def _correct(how: str, spec: Path, tree: Path, monkeypatch: Any) -> bool:
    if how == "a hand-back":
        return bool(await correction._run_fixer_bg(spec))
    if how == "a hand-back from a Job":
        clone = tree.parent / "clone"
        _git(tree.parent, "clone", "-q", "-b", BRANCH, _url(tree), str(clone))
        (clone / "pyproject.toml").write_text(FIX)
        return bool(
            await correction.publish_correction(spec, clone, BRANCH, ["pyproject.toml"])
        )
    (spec / "handback_received.json").write_text("{}")
    monkeypatch.setattr(correction, "check_note_assertions", lambda *_a: True)
    if how == "a note":
        return bool(await correction._run_fixer_bg(spec, human=True))

    from core import workspace_fetch

    def fetch(target: Path, _id: str, _cancel: Any, applied: list[str]) -> bool:
        (target / "pyproject.toml").write_text(FIX)
        applied.append("pyproject.toml")
        return True

    monkeypatch.setattr(workspace_fetch, "fetch_correction", fetch)
    return await agent_job_backend._apply_in_tree(spec, tree, "id", Any, [])  # type: ignore[arg-type]


def _url(tree: Path) -> str:
    return _git(tree, "remote", "get-url", "origin")


HOW = ["a hand-back", "a hand-back from a Job", "a note", "a note from a Job"]


@pytest.mark.parametrize("how", HOW)
@pytest.mark.asyncio
async def test_the_fix_is_pushed_with_its_lock(
    how: str,
    app: tuple[Path, Path, Path, Any],
    report: AsyncMock,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec, tree, remote, nix_job = app
    nix_job.add("uv", LOCK)

    assert await _correct(how, spec, tree, monkeypatch)

    assert _git(remote, "show", f"{BRANCH}:pyproject.toml") == FIX
    assert _git(remote, "show", f"{BRANCH}:uv.lock") == FIX.upper()
    assert _git(remote, "show", f"{BRANCH}:flake.lock")
    if report.await_count:  # TFactory tests the commit that has the lock
        sent = report.await_args.kwargs["head_sha"]
        assert sent == _git(remote, "rev-parse", BRANCH)


@pytest.mark.parametrize("how", HOW)
@pytest.mark.asyncio
async def test_a_fix_without_a_lock_is_held_back(
    how: str,
    app: tuple[Path, Path, Path, Any],
    report: AsyncMock,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec, tree, remote, nix_job = app
    nix_job.add("uv", "echo 'no httpx==99'; exit 1")
    base = _git(remote, "rev-parse", BRANCH)

    assert not await _correct(how, spec, tree, monkeypatch)

    assert _git(remote, "rev-parse", BRANCH) == base
    report.assert_not_awaited()
    assert _git(tree, "rev-parse", "HEAD") == base
    assert _git(tree, "show", f"{_kept(spec.parents[2])}:pyproject.toml") == FIX
    assert "no httpx==99" in _log_text(spec)


@pytest.mark.asyncio
async def test_unsaved_edits_stay_out_of_the_lock(
    app: tuple[Path, Path, Path, Any], tmp_path: Path
) -> None:
    spec, tree, remote, nix_job = app
    nix_job.add("uv", LOCK)
    (tree / "pyproject.toml").write_text("unsaved")
    (tree / "fix.txt").write_text("x")

    assert correction.land_correction(spec, tree, ["fix.txt"])

    assert _git(remote, "show", f"{BRANCH}:fix.txt") == "x"
    assert _git(remote, "show", f"{BRANCH}:uv.lock") == ""
    assert (tree / "pyproject.toml").read_text() == "unsaved"
    assert str(tmp_path) in _git(tree, "worktree", "list")
    assert "env-" not in _git(tree, "worktree", "list")  # the checkout is gone


def test_a_commit_made_in_the_meantime_is_not_pushed(
    app: tuple[Path, Path, Path, Any],
) -> None:
    spec, tree, remote, nix_job = app
    base = _git(remote, "rev-parse", BRANCH)
    nix_job.add("uv", f"{LOCK}; git -C {tree} commit -q --allow-empty -m other")
    (tree / "pyproject.toml").write_text(FIX)

    assert not correction.land_correction(spec, tree)

    assert _git(remote, "rev-parse", BRANCH) == base


@pytest.mark.asyncio
async def test_a_cancelled_hand_back_without_a_lock_is_set_aside(
    app: tuple[Path, Path, Path, Any],
    report: AsyncMock,  # noqa: F811
) -> None:
    spec, tree, _remote, nix_job = app
    base = _git(tree, "rev-parse", "HEAD")
    nix_job.add("uv", f"touch {spec}/started; sleep 1; exit 1")

    task = asyncio.create_task(correction._run_fixer_bg(spec))
    while not (spec / "started").exists():
        await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert _git(tree, "rev-parse", "HEAD") == base
    assert _git(tree, "show", f"{_kept(spec.parents[2])}:pyproject.toml") == FIX
    report.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_cancelled_fixer_ends_after_its_lock_step() -> None:
    started, release = threading.Event(), threading.Event()

    def step() -> None:
        started.set()
        release.wait(5)

    task = asyncio.create_task(correction.in_thread(step))
    await asyncio.to_thread(started.wait, 5)
    for _ in range(2):  # an impatient caller cancels again
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_an_app_without_a_committed_environment_gets_no_files(
    app: tuple[Path, Path, Path, Any],
    report: AsyncMock,  # noqa: F811,ARG001
) -> None:
    spec, _tree, remote, _job = app
    (spec / "implementation_plan.json").write_text(
        json.dumps({"environment": _env(committed=False)})
    )

    assert await correction._run_fixer_bg(spec)

    files = _git(remote, "ls-tree", "--name-only", BRANCH).split()
    assert files == [".gitignore", "pyproject.toml", "test_a.py"]
