"""A signed task's parallel wave runs, and refused steps are not lost (#2622).

The other wave tests replace ``WorktreeManager``; these use real git, because
the refusal sat in it. Only the agent session is faked.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "backend"))

import agents.parallel_integration as wave  # noqa: E402
from agents.questions import start_question_run  # noqa: E402
from core.contract_trust import ENV, contract_digest  # noqa: E402
from core.progress import (  # noqa: E402
    get_next_subtask,
    requeue_unfinished_subtasks,
)
from core.worktree import WorktreeError, WorktreeManager  # noqa: E402
from implementation_plan.plan import ImplementationPlan  # noqa: E402

TASK = "001-app"
WORKER = f"{TASK}__w__A"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=a@b", "-c", "user.name=a", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _statuses(spec: Path) -> dict[str, str]:
    plan = json.loads((spec / "implementation_plan.json").read_text())
    return {s["id"]: s["status"] for p in plan["phases"] for s in p["subtasks"]}


@pytest.fixture
def task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """The task worktree as a Job has it: one local commit ahead of origin."""
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    repo = tmp_path / "work"
    _git(tmp_path, "init", "-q", "-b", "main", str(repo))
    for key, value in {"user.email": "a@b", "user.name": "a"}.items():
        _git(repo, "config", key, value)
    (repo / ".gitignore").write_text(".aifactory/\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "checkout", "-qb", f"aifactory/{TASK}")
    _git(repo, "push", "-q", "origin", "main", f"aifactory/{TASK}")
    (repo / "phase1.py").write_text("x = 1\n")
    _git(repo, "add", "phase1.py")
    _git(repo, "commit", "-qm", "phase 1")

    spec = repo / ".aifactory" / "specs" / TASK
    (spec / "context").mkdir(parents=True)
    contract = {"feature": "app", "approval": {"signature": "s"}, "provenance": {}}
    _contract(monkeypatch, spec, contract)
    subtasks = [
        {
            "id": i,
            "description": i,
            "status": "pending",
            "files_to_create": [f"{i.lower()}.py"],
        }
        for i in ("A", "B")
    ]
    plan = {"feature": "app", "phases": [{"phase": 1, "name": "Core"}]}
    plan["phases"][0].update({"parallel_safe": True, "subtasks": subtasks})
    (spec / "implementation_plan.json").write_text(json.dumps(plan))
    start_question_run(spec)
    return repo, spec


def _contract(
    monkeypatch: pytest.MonkeyPatch, spec: Path, contract: dict[str, Any]
) -> None:
    (spec / "context" / "task_contract.json").write_text(json.dumps(contract))
    monkeypatch.setenv(ENV, contract_digest(contract))


async def _run_wave(
    repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, list[bool]]:
    saw_phase1: list[bool] = []

    async def session(_client: Any, prompt: str, child_spec: Path, *_a: Any, **_k: Any):
        child = child_spec.parents[2]
        saw_phase1.append((child / "phase1.py").exists())
        name = "a.py" if "a.py" in prompt else "b.py"
        (child / name).write_text("y = 2\n")
        return "complete", "", {}

    for name, repl in {
        "create_client": MagicMock(),
        "get_graphiti_context": AsyncMock(return_value=""),
        "run_session_guarded": session,
        "check_git_metadata": MagicMock(),
        "completion_refusal": MagicMock(return_value=None),
        "_capture_memory": AsyncMock(),
    }.items():
        monkeypatch.setattr(wave, name, repl)
    plan = ImplementationPlan.load(spec / "implementation_plan.json")
    result = await wave.run_parallel_coding_phase(
        plan=plan,
        phase=plan.phases[0],
        project_dir=repo,
        spec_dir=spec,
        model="claude-sonnet-4-5",
        workers=2,
    )
    return result, saw_phase1


async def test_wave_of_a_verified_task_lands_on_the_task_branch(
    task: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, spec = task
    result, saw_phase1 = await _run_wave(repo, spec, monkeypatch)
    assert result.completed_ids == ["A", "B"]
    # origin has the task branch without phase 1; workers must not start there.
    assert saw_phase1 == [True, True]
    assert {"a.py", "b.py", "phase1.py"} <= set(_git(repo, "ls-files").split())
    assert _statuses(spec) == {"A": "completed", "B": "completed"}


async def test_refused_wave_goes_back_to_the_serial_queue(
    task: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, spec = task
    monkeypatch.setenv(ENV, "hold")
    result, sessions = await _run_wave(repo, spec, monkeypatch)
    assert (result.completed_ids, sessions) == ([], [])
    assert _statuses(spec) == {"A": "in_progress", "B": "in_progress"}
    assert get_next_subtask(spec) is None
    assert requeue_unfinished_subtasks(spec) == ["A", "B"]
    nxt = get_next_subtask(spec)
    assert nxt is not None and nxt["id"] == "A"


@pytest.mark.parametrize("case", ["hold", "changed", "missing"])
def test_worker_of_an_untrusted_task_is_refused(
    task: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    repo, spec = task
    contract = spec / "context" / "task_contract.json"
    if case == "hold":
        monkeypatch.setenv(ENV, "hold")
    elif case == "changed":
        contract.write_text(json.dumps({"feature": "other"}))
    else:
        contract.unlink()
    manager = WorktreeManager(repo, base_branch=f"aifactory/{TASK}")
    with pytest.raises(WorktreeError, match="Unverified"):
        manager.create_worktree(WORKER)


def test_worker_never_takes_the_adopted_branch(
    task: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, spec = task
    head = _git(repo, "rev-parse", "HEAD")
    adopted = {"source_branch": "factory/7", "approved_head_sha": head}
    adopted.update({"pr_number": 7, "repo": "o/r"})
    _contract(monkeypatch, spec, {"feature": "app", "provenance": adopted})
    meta = {**adopted, "github_repo": "o/r"}
    (spec / "task_metadata.json").write_text(json.dumps(meta))
    manager = WorktreeManager(repo, base_branch=f"aifactory/{TASK}")
    assert manager.get_branch_name(TASK) == "factory/7"
    assert manager.get_branch_name(WORKER) == f"aifactory/{WORKER}"
    # The task's metadata no longer matches its contract: no worker either.
    (spec / "task_metadata.json").write_text(json.dumps({**meta, "pr_number": 8}))
    with pytest.raises(WorktreeError, match="Unverified"):
        manager.get_branch_name(WORKER)


def test_requeue_leaves_other_steps_and_a_bad_plan_alone(tmp_path: Path) -> None:
    assert requeue_unfinished_subtasks(tmp_path) == []
    plan = tmp_path / "implementation_plan.json"
    plan.write_text("{not json")
    assert requeue_unfinished_subtasks(tmp_path) == []
    states = ["completed", "failed", "pending", "in_progress"]
    steps = [{"id": s, "status": s} for s in states]
    plan.write_text(json.dumps({"phases": [{"subtasks": steps}]}))
    assert requeue_unfinished_subtasks(tmp_path) == ["in_progress"]
    assert list(_statuses(tmp_path).values()) == [*states[:3], "pending"]
