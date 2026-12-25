"""One task must not be able to start twice (#2484)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from server.routes import execution
from server.services import (
    agent_queue,
    agent_service,
    project_settings_store,
    task_control,
    trusted_contract,
    trusted_contract_store,
)
from server.services.agent_service import AgentService
from server.services.job_state_store import SpawnArgs

TASK = "p1:001-x"
pytestmark = pytest.mark.asyncio


class _Store:
    """Durable store stand-in: one row, admitted or promoted at once."""

    def __init__(self, spawn_args: SpawnArgs) -> None:
        self.spawn_args = spawn_args
        self.terminal: list[str] = []

    async def admit(self, *_a: Any, **_kw: Any) -> str:
        return "started"

    async def drain(self, _cap: int) -> list[Any]:
        return [(TASK, self.spawn_args)]

    async def mark_running(self, _task_id: str) -> None:
        return None

    async def mark_terminal(self, _task_id: str, state: str, error: str) -> None:
        assert error
        self.terminal.append(state)


def _break_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd: str,
    error: type[BaseException] = OSError,
) -> tuple[AgentService, Path, list[Any]]:
    """A service that launches ``cmd`` and then fails to set the phase status."""
    spec_dir = tmp_path / ".aifactory" / "specs" / "001-x"
    spec_dir.mkdir(parents=True)
    task_control.write_control(spec_dir, status="queued")
    monkeypatch.setenv("AIFACTORY_TEST_AGENT_CMD", cmd)
    monkeypatch.delenv("AIFACTORY_AGENT_SANDBOX", raising=False)
    monkeypatch.delenv("AIFACTORY_BUILD_BACKEND", raising=False)

    service = AgentService()
    monkeypatch.setattr(service.settings, "BACKEND_PATH", tmp_path)
    monkeypatch.setattr(service, "_write_skill_context", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        service, "_resolve_claude_token_pooled", lambda *_a, **_kw: (None, None, None)
    )

    async def nothing(*_a: Any, **_kw: Any) -> dict[str, str]:
        return {}

    monkeypatch.setattr(trusted_contract_store, "stamp_spawn", nothing)
    monkeypatch.setattr(trusted_contract, "spawn_env", nothing)
    monkeypatch.setattr(project_settings_store, "mcp_spawn_env", nothing)
    monkeypatch.setattr(project_settings_store, "load_project_env", nothing)
    monkeypatch.setattr(agent_queue, "emit_task_status", nothing)

    def boom(*_a: Any, **_kw: Any) -> None:
        time.sleep(0.5)  # let a shell command set its trap and start its child
        raise error("disk full")

    monkeypatch.setattr(agent_service.TaskLogWriter, "set_phase_status", boom)

    procs: list[Any] = []
    real_exec = asyncio.create_subprocess_exec

    async def exec_spy(*args: Any, **kwargs: Any) -> Any:
        procs.append(await real_exec(*args, **kwargs))
        return procs[-1]

    monkeypatch.setattr(agent_service.asyncio, "create_subprocess_exec", exec_spy)

    store = _Store(
        SpawnArgs(
            project_path=str(tmp_path),
            spec_id="001-x",
            auto_continue=True,
            base_branch=None,
            mode=None,
            force=False,
            user_id="",
            stop_after_planning=False,
            parallel=False,
            workers=None,
        )
    )
    service._store = lambda: store
    service._concurrency_cap = lambda: 1
    monkeypatch.setattr(service, "_read_parallel_opts", lambda *_a: (False, None))
    return service, spec_dir, procs


@pytest.mark.parametrize("path", ["direct", "drain", "memory", "cancelled"])
async def test_failed_start_leaves_no_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """A step that fails after the process started stops it, then frees the slot."""
    error = asyncio.CancelledError if path == "cancelled" else OSError
    service, spec_dir, procs = _break_start(tmp_path, monkeypatch, "sleep 30", error)
    memory = path in ("memory", "cancelled")
    service._store_enabled = not memory
    store = service._store()
    released: list[str] = []
    monkeypatch.setattr(service, "_release_task_credential", released.append)
    try:
        if path == "drain":
            await service._drain_queue()
        else:
            with pytest.raises(error, match="disk full"):
                await service.start_task_execution(TASK, tmp_path, "001-x")

        assert len(procs) == 1
        assert procs[0].returncode is not None, "the build still runs, unwatched"
        assert TASK not in service.running_tasks
        assert TASK not in service._task_log_writers
        assert released == [TASK]
        assert store.terminal == ([] if memory else ["failed"])
        if path == "drain":
            assert task_control.read_control(spec_dir)["status"] != "queued"
    finally:
        for proc in procs:
            if proc.returncode is None:
                proc.kill()
                with contextlib.suppress(Exception):
                    await proc.communicate()


def _group_dies(pgid: int) -> bool:
    for _ in range(100):
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize(
    "script",
    [
        'trap "" TERM; exec sleep 20',  # the leader ignores SIGTERM
        '(trap "" TERM HUP; exec sleep 20) & wait',  # a child, holding pipes
        '(trap "" TERM HUP; exec sleep 20 >/dev/null 2>&1) & wait',  # or not
        "setsid sleep 6 & exec sleep 20",  # a child left the group with the pipes
    ],
    ids=["leader", "child", "quiet-child", "escaped"],
)
async def test_failed_start_cleanup_is_bounded_and_kills_the_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str
) -> None:
    service, _spec_dir, procs = _break_start(tmp_path, monkeypatch, f"sh -c '{script}'")
    service._store_enabled = False
    monkeypatch.setattr(agent_service, "_UNWATCHED_GRACE_S", 0.5, raising=False)

    began = time.monotonic()
    with pytest.raises(OSError, match="disk full"):
        await service.start_task_execution(TASK, tmp_path, "001-x")

    assert time.monotonic() - began < 4.5, "the cleanup waited for the child"
    assert _group_dies(procs[0].pid), "a process of the build still runs"
    assert TASK not in service.running_tasks
    await procs[0].communicate()  # let the escaped child end before the loop does


async def test_a_second_cancel_does_not_stop_the_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancel during the grace wait still kills the build and frees the slot."""
    service, _spec_dir, procs = _break_start(
        tmp_path, monkeypatch, "sh -c 'trap \"\" TERM; exec sleep 20'"
    )
    service._store_enabled = False
    released: list[str] = []
    monkeypatch.setattr(service, "_release_task_credential", released.append)
    waiting = asyncio.Event()
    signal_tree = service._signal_process_tree

    def signalled(*args: Any) -> None:
        signal_tree(*args)
        waiting.set()

    monkeypatch.setattr(service, "_signal_process_tree", signalled)

    start = asyncio.create_task(service.start_task_execution(TASK, tmp_path, "001-x"))
    await asyncio.wait_for(waiting.wait(), 10)
    await asyncio.sleep(0.1)  # the clean-up now waits for the process
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start

    assert TASK not in service.running_tasks
    assert released == [TASK]
    await asyncio.wait_for(procs[0].communicate(), 5)
    assert procs[0].returncode == -signal.SIGKILL


async def test_the_cleanup_never_signals_group_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Group 0 is the server's own process group."""
    killed: list[int] = []
    monkeypatch.setattr(
        agent_service.os, "killpg", lambda pgid, _s: killed.append(pgid)
    )
    service = AgentService()
    monkeypatch.setattr(service, "_signal_process_tree", lambda *_a: None)
    proc = MagicMock(pid=0, communicate=AsyncMock(return_value=(b"", b"")))

    await service._discard_unwatched_process(TASK, proc)

    assert killed == []


@pytest.mark.parametrize("cap, parked", [(1, 1), (2, 0)])
async def test_two_starts_at_once_take_one_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cap: int, parked: int
) -> None:
    """Both pass the first check while the lock is held; only one gets in."""
    (tmp_path / ".aifactory" / "specs" / "001-x").mkdir(parents=True)
    service = AgentService()
    service._store_enabled = False
    service._concurrency_cap = lambda: cap
    service.running_tasks = {"p1:other": object()}

    async def start(*, task_id: str, **_kw: Any) -> object:
        if task_id in service.running_tasks:
            raise ValueError(f"Task {task_id} is already running")
        service.running_tasks[task_id] = object()
        return service.running_tasks[task_id]

    monkeypatch.setattr(service, "_start_build_unit", start)
    monkeypatch.setattr(service, "_mark_task_queued", AsyncMock())

    async with service._admission_lock:  # a drain or another start is busy
        starts = [
            asyncio.create_task(service.start_task_execution(TASK, tmp_path, "001-x"))
            for _ in range(2)
        ]
        await asyncio.sleep(0)
    _first, second = await asyncio.gather(*starts, return_exceptions=True)

    assert isinstance(second, ValueError), second
    assert str(second) == f"Task {TASK} is already {'queued' if parked else 'running'}"
    assert len(service._task_queue) == parked


@pytest.mark.parametrize("winner", ["queued", "running"])
async def test_start_route_answers_the_second_start(
    tmp_path: Path, winner: str
) -> None:
    """The Start that lost the race gets the answer a later Start gets."""
    spec = tmp_path / ".aifactory" / "specs" / "001-x"
    spec.mkdir(parents=True)
    (spec / "implementation_plan.json").write_text(
        '{"phases": [{"subtasks": [{"id": "1", "status": "pending"}]}]}'
    )
    svc = MagicMock()
    svc.stop_stale_spec_creation = AsyncMock()
    queued = winner == "queued"
    svc.is_running_anywhere = AsyncMock(side_effect=[False, not queued])
    svc.fixer_works = AsyncMock(return_value=False)
    svc.is_queued_anywhere = AsyncMock(side_effect=[False, queued])
    svc.start_task_execution = AsyncMock(
        side_effect=ValueError(f"Task p:001-x is already {winner}")
    )
    with (
        patch.object(
            execution, "load_projects", return_value={"p": {"path": str(tmp_path)}}
        ),
        patch.object(execution, "get_agent_service", return_value=svc),
        patch.object(execution, "emit_task_status", new=AsyncMock()),
    ):
        start = execution.start_task(
            "p:001-x",
            execution.StartTaskRequest(),
            SimpleNamespace(state=SimpleNamespace()),
        )
        if queued:
            assert (await start)["status"] == "queued"
        else:
            with pytest.raises(HTTPException) as caught:
                await start
            assert caught.value.status_code == 409
