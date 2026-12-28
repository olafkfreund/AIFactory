"""A Stop while the monitor is starting a retry ends the run (#2514).

Real short processes; only the moment at which Stop arrives is arranged.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "web-server"))

from server.services import (  # type: ignore[import-not-found]  # noqa: E402
    agent_credential,
)
from server.services.agent_service import (  # type: ignore[import-not-found]  # noqa: E402
    AgentService,
)
from server.websockets import events  # type: ignore[import-not-found]  # noqa: E402

TASK = "p:001-x"
# A run with a child in its group. Not a shell: bash takes the pty as its
# terminal and would be hung up when the retry closes it.
PARENT = (
    "import subprocess; p = subprocess.Popen(['sleep', '30']); "
    "print('up', flush=True); p.wait()"
)


@pytest.fixture(params=["asyncio", "uvloop"])
def event_loop_policy(request: pytest.FixtureRequest) -> Any:
    if request.param == "uvloop":  # what uvicorn[standard] runs in production
        return pytest.importorskip("uvloop").EventLoopPolicy()
    return asyncio.DefaultEventLoopPolicy()


def _service(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, retry: str) -> Any:
    """A service whose run has just failed in a way that ``retry`` answers."""
    service = AgentService()
    service._store_enabled = False
    for name in (
        "_update_plan_status",
        "_safe_emit_task_status",
        "_emit_progress",
        "_drain_queue",
        "_sync_worktree_files",
        "_emit_profile_switch",
    ):
        monkeypatch.setattr(service, name, AsyncMock(return_value=None))
    monkeypatch.setattr(service, "_should_retry_with_failover", lambda: True)
    monkeypatch.setattr(service, "_resolve_claude_token", lambda **_: ("t", "b", "B"))
    monkeypatch.setattr(service, "_update_active_profile", MagicMock())
    monkeypatch.setattr(agent_credential, "coder_allowed", lambda _: True)
    monkeypatch.setattr(events, "broadcast_event", AsyncMock())
    spec_dir = tmp_path / ".aifactory" / "specs" / "001-x"
    spec_dir.mkdir(parents=True)
    service._spec_dirs[TASK] = spec_dir
    model = "gemini-x" if retry == "model" else "opus"
    service._task_profiles[TASK] = {"model": model, "attempt": 1, "profileId": "a"}
    return service


async def _failed_run(service: Any, tmp_path: Path) -> asyncio.subprocess.Process:
    proc = await asyncio.create_subprocess_exec(
        "false",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    await proc.communicate()
    service.running_tasks[TASK] = proc
    return proc


@pytest.mark.parametrize("moment", ["before_spawn", "during_spawn"])
@pytest.mark.parametrize("retry", ["model", "profile"])
async def test_stop_during_a_retry_leaves_no_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, retry: str, moment: str
) -> None:
    service = _service(monkeypatch, tmp_path, retry)
    proc = await _failed_run(service, tmp_path)
    real_exec = asyncio.create_subprocess_exec
    spawned: list[asyncio.subprocess.Process] = []

    async def stop(*_args: Any, **_kwargs: Any) -> None:
        assert await service.stop_task(TASK)

    newer = {"model": "opus", "attempt": 1, "profileId": "a"}

    async def stop_then_start(*_args: Any, **_kwargs: Any) -> None:
        await stop()
        service._task_profiles[TASK] = dict(newer)  # what a new Start records

    async def exec_(*cmd: str, **kwargs: Any) -> asyncio.subprocess.Process:
        spawned.append(await real_exec(*cmd, **kwargs))
        if moment == "during_spawn":
            assert (out := spawned[-1].stdout) is not None
            await out.readline()  # its child exists now
            await stop()
        return spawned[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", exec_)
    if moment == "before_spawn":
        # The last step each retry awaits before it starts the process.
        if retry == "model":
            monkeypatch.setattr(events, "broadcast_event", stop_then_start)
        else:
            monkeypatch.setattr(service, "_emit_profile_switch", stop_then_start)
    try:
        await asyncio.wait_for(
            service._monitor_process(
                TASK,
                proc,
                tmp_path,
                "001-x",
                [sys.executable, "-c", PARENT],
                dict(os.environ),
            ),
            20,
        )
        assert len(spawned) == (moment == "during_spawn")
        assert all(p.returncode is not None for p in spawned)
        for p in spawned:  # nor its child; a killed one may wait to be reaped
            for _ in range(100):
                try:
                    os.killpg(p.pid, 0)
                except ProcessLookupError:
                    break
                await asyncio.sleep(0.05)
            else:
                pytest.fail("the retry's process group is still there")
        assert TASK not in service.running_tasks
        assert TASK not in service._task_stopped
        if moment == "before_spawn":  # the stopped retry left it alone
            assert service._task_profiles[TASK] == newer
    finally:
        for p in spawned:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(p.pid, signal.SIGKILL)
            if p.returncode is None:
                await p.wait()


async def test_a_stopped_spec_creation_chains_into_no_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(monkeypatch, tmp_path, "model")
    proc = await _failed_run(service, tmp_path)
    start = AsyncMock()
    monkeypatch.setattr(service, "start_task_execution", start)

    async def stop(*_args: Any, **_kwargs: Any) -> None:
        assert await service.stop_task(TASK)

    monkeypatch.setattr(events, "broadcast_event", stop)
    spawn_ = AsyncMock(wraps=asyncio.create_subprocess_exec)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn_)
    # spec_id=None is how spec creation calls the monitor.
    await asyncio.wait_for(
        service._monitor_process(
            TASK, proc, tmp_path, None, ["true"], dict(os.environ)
        ),
        20,
    )
    start.assert_not_awaited()
    spawn_.assert_not_awaited()  # nor the retry itself


@pytest.mark.parametrize("retry", ["model", "profile"])
async def test_a_retry_keeps_no_terminal_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, retry: str
) -> None:
    service = _service(monkeypatch, tmp_path, retry)
    args = (TASK, tmp_path, "001-x", ["true"], dict(os.environ))

    async def run_retry() -> None:
        if retry == "model":
            proc = await service._retry_task_with_fallback_model(*args)
        else:
            service._task_profiles[TASK] = {"attempt": 1, "profileId": "a"}
            proc = await service._retry_task_with_profile(*args, "a", "early_failure")
        await proc.communicate()
        await asyncio.sleep(0.05)  # the pipe transports close

    await run_retry()  # the loop opens its own descriptors on the first spawn
    before = len(os.listdir("/proc/self/fd"))
    for _ in range(3):
        await run_retry()
    assert len(os.listdir("/proc/self/fd")) == before
