"""A signed task's parallel wave runs, and refused steps are not lost (#2622).

The other wave tests replace ``WorktreeManager``; these use real git, because
the refusal sat in it. Only the agent session is faked.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "backend"))

import agents.coder as coder  # noqa: E402
import agents.parallel_integration as wave  # noqa: E402
from agents.parallel_runner import PhaseRunResult  # noqa: E402
from agents.questions import start_question_run  # noqa: E402
from core.contract_trust import ENV, contract_digest  # noqa: E402
from core.progress import (  # noqa: E402
    get_next_subtask,
    requeue_unfinished_subtasks,
    unfinished_subtasks,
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


def _workers(repo: Path) -> WorktreeManager:
    return WorktreeManager(repo, base_branch=f"aifactory/{TASK}", worker_task=TASK)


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
    manager = _workers(repo)
    with pytest.raises(WorktreeError, match="Unverified"):
        manager.create_worktree(WORKER)


def test_a_new_worker_reports_no_changes(task: tuple[Path, Path]) -> None:
    repo, _ = task
    info = _workers(repo).create_worktree(WORKER)
    assert (info.commit_count, info.files_changed) == (0, 0)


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
    manager = _workers(repo)
    assert manager.get_branch_name(TASK) == "factory/7"
    assert manager.get_branch_name(WORKER) == f"aifactory/{WORKER}"
    # The task's metadata no longer matches its contract: no worker either.
    (spec / "task_metadata.json").write_text(json.dumps({**meta, "pr_number": 8}))
    with pytest.raises(WorktreeError, match="Unverified"):
        manager.get_branch_name(WORKER)

    # An approved branch with the worker's own name is not taken either.
    same = {**adopted, "source_branch": f"aifactory/{WORKER}"}
    _contract(monkeypatch, spec, {"feature": "app", "provenance": same})
    meta = {**same, "github_repo": "o/r"}
    (spec / "task_metadata.json").write_text(json.dumps(meta))
    with pytest.raises(WorktreeError, match="approved source branch"):
        manager.create_worktree(WORKER)


def test_a_task_named_like_a_worker_is_checked_itself(
    task: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, spec = task
    own = spec.parent / "002__w__x"
    shutil.copytree(spec, own)
    assert WorktreeManager(repo).get_branch_name(own.name) == f"aifactory/{own.name}"
    monkeypatch.setenv(ENV, "hold")
    with pytest.raises(WorktreeError, match="Unverified"):
        WorktreeManager(repo).get_branch_name(own.name)


def test_similar_step_ids_get_their_own_worktrees() -> None:
    ids = ["api/v1", "api-v1", "api v1"]
    ids.append(wave._child_spec_name("", "api/v1").removeprefix("__w__"))
    assert len({wave._child_spec_name(TASK, i) for i in ids}) == 4
    assert wave._child_spec_name(TASK, "A") == WORKER


@pytest.mark.parametrize("reported", [False, True])  # True: a failed `git add`
async def test_work_that_cannot_be_committed_is_kept_and_redone(
    task: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, reported: bool
) -> None:
    repo, spec = task
    # sys.modules: other test files re-import core.*, and the wave reads it there.
    monkeypatch.setattr(
        sys.modules["core.worktree"].WorktreeManager,
        "commit_in_worktree",
        lambda *_a, **_k: reported,
    )
    result, _ = await _run_wave(repo, spec, monkeypatch)
    assert result.completed_ids == []
    kept = repo / ".aifactory" / "worktrees" / "tasks" / WORKER / "a.py"
    assert kept.read_text() == "y = 2\n"
    assert requeue_unfinished_subtasks(spec) == ["A", "B"]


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


async def _run_loop(
    repo: Path,
    spec: Path,
    monkeypatch: pytest.MonkeyPatch,
    wave_run: Any,
    **kwargs: Any,
) -> tuple[Any, list[str], MagicMock]:
    """The real coder loop; each serial session completes the step it was given."""
    prompts: list[str] = []
    post = AsyncMock(return_value=True)

    async def session(_client: Any, prompt: str, *_a: Any, **_k: Any):
        prompts.append(prompt)
        plan = json.loads((spec / "implementation_plan.json").read_text())
        steps = plan["phases"][0]["subtasks"]
        step = next(s for s in steps if s["status"] != "completed")
        step["status"] = "completed"
        (spec / "implementation_plan.json").write_text(json.dumps(plan))
        return "continue", "", {}

    (spec / "spec.md").write_text("# App\n")
    recovery = MagicMock()
    recovery.return_value.get_attempt_count.return_value = 0
    recovery.return_value.get_stuck_subtasks.return_value = []
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    for name, repl in {
        "create_client": MagicMock(return_value=client),
        "run_session_guarded": session,
        "post_session_processing": post,
        "get_graphiti_context": AsyncMock(return_value=""),
        "RecoveryManager": recovery,
        "StatusManager": MagicMock(),
        "get_task_logger": MagicMock(return_value=None),
        "debug_memory_system_status": MagicMock(),
        "check_git_metadata": MagicMock(),
        "AUTO_CONTINUE_DELAY_SECONDS": 0,
        "_run_trailing_gates_if_build_complete": AsyncMock(),
    }.items():
        monkeypatch.setattr(coder, name, repl)
    monkeypatch.setattr(wave, "run_parallel_coding_phase", wave_run)
    outcome = await coder.run_autonomous_agent(
        project_dir=repo,
        spec_dir=spec,
        model="claude-sonnet-4-5",
        parallel=True,
        workers=2,
        **kwargs,
    )
    return outcome, prompts, post


def _refusing_wave(repo: Path, spec: Path) -> AsyncMock:
    async def run(**_k: Any) -> PhaseRunResult:
        plan = json.loads((spec / "implementation_plan.json").read_text())
        for step in plan["phases"][0]["subtasks"]:
            step["status"] = "in_progress"
        (spec / "implementation_plan.json").write_text(json.dumps(plan))
        _git(repo, "commit", "-q", "--allow-empty", "-m", "merged, then refused")
        return PhaseRunResult(failed_ids=["A", "B"], stalled=True)

    return AsyncMock(side_effect=run)


async def test_the_loop_builds_every_step_after_a_refused_wave(
    task: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, spec = task
    refused = _refusing_wave(repo, spec)
    outcome, prompts, post = await _run_loop(repo, spec, monkeypatch, refused)
    assert outcome is None
    assert refused.await_count == 1
    assert len(prompts) == 2
    assert unfinished_subtasks(spec) == []
    # The wave's own commits are not proof of work by the serial session.
    first = post.await_args_list[0].kwargs
    assert first["commit_before"] == _git(repo, "rev-parse", "HEAD")
    assert first["commit_count_before"] == int(
        _git(repo, "rev-list", "--count", "HEAD")
    )


async def test_an_unread_answer_reaches_a_session_before_a_wave(
    task: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, spec = task
    (spec / "inbox").mkdir()
    message = {"id": "1", "summary": "s", "text": "Use port 8080", "read": False}
    (spec / "inbox" / "agent.json").write_text(json.dumps([message]))
    refused = _refusing_wave(repo, spec)
    _, prompts, _ = await _run_loop(repo, spec, monkeypatch, refused)
    assert "Use port 8080" in prompts[0]
    refused.assert_not_awaited()  # one step was left: nothing to run in parallel


async def test_a_halted_run_is_not_a_capped_one(
    task: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, spec = task
    reasons = iter([None, "no progress"])
    monkeypatch.setattr(
        "agents.act_loop_hooks.read_halt_reason", lambda _d: next(reasons)
    )
    refused = _refusing_wave(repo, spec)
    outcome, _, _ = await _run_loop(repo, spec, monkeypatch, refused, max_iterations=1)
    assert outcome is None
    assert unfinished_subtasks(spec) == ["B"]


async def test_only_a_reached_cap_is_an_intended_stop(
    task: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, spec = task
    refused = _refusing_wave(repo, spec)
    outcome, _, _ = await _run_loop(repo, spec, monkeypatch, refused, max_iterations=1)
    assert outcome == "max_iterations"
    assert unfinished_subtasks(spec) == ["B"]
    outcome, _, _ = await _run_loop(repo, spec, monkeypatch, refused, max_iterations=9)
    assert outcome is None
