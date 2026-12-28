"""#2491: merge, discard, delete, archive and hand-over ask for the fixer."""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

_ROOT = Path(__file__).parent.parent
for _p in (_ROOT / "apps" / "web-server", _ROOT / "apps" / "backend", _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from core import proc_tree  # noqa: E402
from providers.antigravity_agentic import AntigravityAgenticProvider  # noqa: E402
from providers.codex_agentic import CodexAgenticProvider  # noqa: E402
from qa import correction  # noqa: E402
from server.routes import execution, projects, tasks, worktree_merge  # noqa: E402
from server.services import (  # noqa: E402
    completion_orchestration,
    copilot_dispatch_service,
)
from test_running_task_correction import _endgame_hooks  # noqa: E402
from test_stop_queued_task import (  # noqa: E402,F401 - shared fixtures
    ACCESS,
    TASK,
    _queue_second,
    _service,
    factory,
    spec,
)
from tools.executor import ToolExecutor  # noqa: E402

BACKENDS = pytest.mark.parametrize("durable", [False, True])


async def _archive() -> None:
    await projects.archive_tasks(
        "proj", projects.ArchiveTasksRequest(taskIds=[TASK]), _access=ACCESS
    )


ACTIONS = {
    "delete": lambda: tasks.delete_task(TASK, _access=ACCESS),
    "discard": lambda: worktree_merge.discard_worktree(TASK, _access=ACCESS),
    "merge": lambda: worktree_merge.merge_worktree(TASK, _access=ACCESS),
    "abort-merge": lambda: worktree_merge.abort_worktree_merge(TASK, _access=ACCESS),
    "resolve-conflicts": lambda: worktree_merge.resolve_worktree_conflicts(
        TASK, _access=ACCESS
    ),
    "resolve-uncommitted": lambda: worktree_merge.resolve_uncommitted_conflicts(
        TASK, _access=ACCESS
    ),
    "resolve-git-merge": lambda: worktree_merge.resolve_git_merge_conflicts(
        TASK, _access=ACCESS
    ),
    "handoff-tfactory": lambda: execution.handoff_to_tfactory(TASK, _access=ACCESS),
    "archive": _archive,
}


@pytest.fixture
def registry(spec, monkeypatch) -> Path:
    """The spec fixture's project, also seen by the worktree and execution routes."""
    # Merge reaches its claim only once it has a branch and a PR to merge.
    monkeypatch.setattr(
        worktree_merge,
        "resolve_task_branch_fetching",
        lambda **_kw: ("aifactory/002-queued", None),
    )
    monkeypatch.setattr(
        worktree_merge, "merge_pull_request", lambda *_a, **_kw: (True, "merged")
    )
    project = spec.parent.parent.parent
    for module in (worktree_merge, execution):
        monkeypatch.setattr(
            module,
            "load_projects",
            lambda: {"proj": {"path": str(project)}},
            raising=False,
        )
    return project


@BACKENDS
@pytest.mark.parametrize("action", ACTIONS)
async def test_refused_while_a_fixer_works(
    monkeypatch, spec, registry, factory, durable, action
):
    service, _ = _service(monkeypatch, factory if durable else None)
    worktree = registry / ".aifactory" / "worktrees" / "tasks" / spec.name
    worktree.mkdir(parents=True)
    held = await service.claim_fixer(TASK)
    assert held is not None
    try:
        with pytest.raises(HTTPException) as refused:
            await ACTIONS[action]()
    finally:
        await held.release()
    assert refused.value.status_code == (400 if action == "archive" else 409)
    assert "fixer" in refused.value.detail
    assert spec.exists() and worktree.exists()
    assert not (spec / "implementation_plan.json").exists()


@BACKENDS
async def test_dispatch_to_copilot_is_refused_while_a_fixer_works(
    monkeypatch, spec, registry, factory, durable
):
    service, _ = _service(monkeypatch, factory if durable else None)
    dispatch = Mock()
    monkeypatch.setattr(copilot_dispatch_service, "is_dispatch_enabled", lambda: True)
    monkeypatch.setattr(
        copilot_dispatch_service.CopilotDispatchService, "dispatch", dispatch
    )
    monkeypatch.setattr(
        execution,
        "_resolve_task",
        lambda _t: ("proj", spec.name, registry, spec),
    )
    monkeypatch.setattr(execution, "_bound_github_repo", lambda _p: "o/r")
    held = await service.claim_fixer(TASK)
    try:
        with pytest.raises(HTTPException) as refused:
            await execution.dispatch_task_to_copilot(
                TASK,
                execution.CopilotDispatchRequest(repo_full_name="o/r", issue_number=1),
                _access=ACCESS,
            )
    finally:
        await held.release()
    assert refused.value.status_code == 409
    dispatch.assert_not_called()


@BACKENDS
async def test_merge_is_refused_while_a_build_runs(
    monkeypatch, spec, registry, factory, durable
):
    service, _ = _service(monkeypatch, factory if durable else None)
    await service.start_task_execution(
        task_id=TASK, project_path=registry, spec_id=spec.name
    )
    with pytest.raises(HTTPException) as refused:
        await worktree_merge.merge_worktree(TASK, _access=ACCESS)
    assert refused.value.status_code == 409


@BACKENDS
async def test_delete_of_a_queued_task_still_works_and_frees_the_claim(
    monkeypatch, spec, factory, durable
):
    service, _ = _service(monkeypatch, factory if durable else None)
    monkeypatch.setattr(tasks, "audit_task_action", AsyncMock())
    await _queue_second(service, spec)
    await tasks.delete_task(TASK, _access=ACCESS)
    assert not spec.exists()
    again = await service.claim_fixer(TASK)
    assert again is not None
    await again.release()


@pytest.mark.parametrize("hook", ["fix_fn", "conflict_fixer"])
async def test_a_hung_watcher_fixer_is_cancelled(tmp_path, monkeypatch, hook):
    cancelled: list[bool] = []

    async def hang(_spec: Path, **_kwargs: object) -> bool:
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
        return True

    monkeypatch.setattr(correction, "_run_fixer_bg", hang)
    monkeypatch.setattr(
        completion_orchestration, "MAX_FIXER_SECONDS", 0.05, raising=False
    )
    hooks = await _endgame_hooks(tmp_path)
    tree = tmp_path / "built/.aifactory/worktrees/tasks/017-endgame"
    args = ([],) if hook == "fix_fn" else (["a.py"], tree)
    assert await asyncio.to_thread(hooks[hook], *args) is False
    assert cancelled == [True]


async def test_a_cancelled_cli_session_kills_its_subprocess(tmp_path, monkeypatch):
    """The claim ends after the cancel, so the CLI and its children must be dead."""
    spawned: list[asyncio.subprocess.Process] = []
    real = asyncio.create_subprocess_exec

    async def shell(*_cmd, **kwargs):
        script = f"sleep 2; echo late > {tmp_path}/late.txt"
        spawned.append(await real("sh", "-c", script, **kwargs))
        return spawned[0]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", shell)
    provider = AntigravityAgenticProvider(antigravity_path="sh", working_dir=tmp_path)

    async def session() -> None:
        async with provider:
            await provider.query("x")
            async for _ in provider.receive_response():
                pass

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(session(), 0.5)
    # Not held up by a child that kept the pipes open, and nothing written later.
    # asyncio reports 255 when something else in the process reaped the child first.
    assert spawned and spawned[0].returncode in (-9, 255)
    await asyncio.sleep(2)
    assert not (tmp_path / "late.txt").exists()


@pytest.mark.parametrize("how", ["cancel", "timeout"])
async def test_a_stopped_bash_tool_writes_nothing_afterwards(tmp_path, how):
    tool = ToolExecutor(working_dir=tmp_path)
    call = {"command": "sleep 2; echo late > late.txt"}
    if how == "cancel":
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(tool._exec_bash(call), 0.5)
    else:
        result = await tool._exec_bash({**call, "timeout": 0.5})
        assert "timed out" in result.content
    await asyncio.sleep(2)
    assert not (tmp_path / "late.txt").exists()


async def test_a_detached_child_does_not_hang_a_command_timeout(tmp_path, monkeypatch):
    """It is not found by parent id and keeps the pipes open."""
    monkeypatch.setattr(proc_tree, "_REAP_SECONDS", 0.2)
    call = {"command": "(sleep 6 &); sleep 6", "timeout": 0.5}
    result = await asyncio.wait_for(
        ToolExecutor(working_dir=tmp_path)._exec_bash(call), 4
    )
    assert "timed out" in result.content


async def test_a_failed_codex_session_kills_its_server_and_children(tmp_path):
    script = "trap '' TERM; (sleep 2; echo late > late.txt) & wait"
    proc = await asyncio.create_subprocess_exec("sh", "-c", script, cwd=tmp_path)
    await asyncio.sleep(0.3)
    provider = CodexAgenticProvider(working_dir=tmp_path)
    provider._proc = proc
    await provider.__aexit__(asyncio.CancelledError, None, None)
    # 255: asyncio's answer when something else reaped the killed process first.
    assert proc.returncode in (-9, 255)
    await asyncio.sleep(2)
    assert not (tmp_path / "late.txt").exists()


@BACKENDS
@pytest.mark.parametrize("action", ["delete", "discard", "merge", "start-spec"])
async def test_the_claim_is_held_while_the_action_runs(
    monkeypatch, spec, registry, factory, durable, action
):
    service, _ = _service(monkeypatch, factory if durable else None)
    monkeypatch.setattr(tasks, "audit_task_action", AsyncMock())
    worktree = registry / ".aifactory" / "worktrees" / "tasks" / spec.name
    worktree.mkdir(parents=True)
    loop = asyncio.get_running_loop()
    seen: list[str] = []
    claim = service.claim_fixer

    async def recording_claim(task_id: str):
        held = await claim(task_id)
        if held is not None:
            release = held.release

            async def released() -> None:
                seen.append("released")
                await release()

            held.release = released
        return held

    monkeypatch.setattr(service, "claim_fixer", recording_claim)

    rmtree = shutil.rmtree

    def remove(path, *args, **kwargs):
        if Path(path) in (spec, worktree):
            seen.append("acted")
        rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", remove)

    def merge(*_args, **_kwargs):
        # Runs in a thread, so a second claimant can be asked mid-merge.
        other = asyncio.run_coroutine_threadsafe(claim(TASK), loop).result(10)
        seen.append("acted" if other is None else "second claim")
        return (True, "merged")

    monkeypatch.setattr(worktree_merge, "merge_pull_request", merge)

    async def create_spec(**_kwargs):
        assert await claim(TASK) is None
        seen.append("acted")

    monkeypatch.setattr(service, "start_spec_creation", create_spec)
    (spec / "requirements.json").write_text(
        json.dumps({"title": "T", "description": "D"})
    )

    if action == "start-spec":
        await execution.start_task(
            TASK, execution.StartTaskRequest(), Mock(), _access=ACCESS
        )
    else:
        await ACTIONS[action]()

    assert seen == ["acted", "released"]
    again = await claim(TASK)
    assert again is not None
    await again.release()
