"""Stop ends within a known time, whatever a detached process does (#2494).

Real shell processes only: the trigger is a child that keeps the output pipe
open after the build's process group is killed.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "web-server"))

import server.services.agent_service as mod  # noqa: E402
from server import background  # noqa: E402
from server.database.models import Base  # noqa: E402
from server.routes import execution  # noqa: E402
from server.services import agent_credential  # noqa: E402
from server.services.job_state_store import JobStateStore  # noqa: E402
from server.websockets import events  # noqa: E402

TASK = "p:001-x"
CHILD_SECONDS = 8

# Each script prints the pid of the child that holds the pipe.
SCRIPTS = {
    # Orphaned, in its own session: cannot be found, only given up on.
    "orphan": f"(setsid sleep {CHILD_SECONDS} & echo $!); exec sleep 30",
    # Same group, ignores SIGTERM, leader dies first.
    "group": f'(trap "" TERM; exec sleep {CHILD_SECONDS}) & echo $!; wait',
    # Same group, ignores SIGTERM, holds no pipe: only the group SIGKILL ends it.
    "quiet": (
        f'(trap "" TERM; exec sleep {CHILD_SECONDS} >/dev/null 2>&1) & echo $!; wait'
    ),
    # Own session, parent alive and ignoring SIGTERM: found by parent id.
    "child": f'trap "" TERM; setsid sleep {CHILD_SECONDS} & echo $!; wait; sleep 30',
}


@pytest.fixture(params=["asyncio", "uvloop"])
def event_loop_policy(request):
    if request.param == "uvloop":  # what uvicorn[standard] runs in production
        return pytest.importorskip("uvloop").EventLoopPolicy()
    return asyncio.DefaultEventLoopPolicy()


def _alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


async def _gone(pid: int) -> bool:
    """A busy machine needs a moment to end a killed process; well below its own end."""
    for _ in range(40):
        if not _alive(pid):
            return True
        await asyncio.sleep(0.05)
    return False


async def _running_build(tmp_path, monkeypatch, script):
    monkeypatch.setattr(mod, "_STOP_GRACE_S", 0.3, raising=False)
    service = mod.AgentService()
    service._store_enabled = True
    store = MagicMock(mark_terminal=AsyncMock(), remove_finished=AsyncMock())
    service._job_store = store
    spies = {
        name: AsyncMock(return_value=None)
        for name in (
            "_update_plan_status",
            "_safe_emit_task_status",
            "_emit_progress",
            "_drain_queue",
            "_sync_worktree_files",
            "_retry_task_with_fallback_model",
            "start_task_execution",
        )
    }
    for name, spy in spies.items():
        monkeypatch.setattr(service, name, spy)
    spies["release"] = MagicMock()
    monkeypatch.setattr(service, "_release_task_credential", spies["release"])

    proc = await asyncio.create_subprocess_exec(
        "bash",
        "-c",
        script,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    child = int(await proc.stdout.readline())
    logs = (MagicMock(), MagicMock())
    service.running_tasks[TASK] = proc
    spec_dir = tmp_path / ".aifactory" / "specs" / "001-x"
    spec_dir.mkdir(parents=True)
    service._spec_dirs[TASK] = spec_dir
    service._task_log_writers[TASK] = logs
    # A non-Claude model is retried after a failed exit, unless it was stopped.
    service._task_profiles[TASK] = {"model": "gemini-x", "attempt": 1}
    tasks = [
        background.spawn(service._process_output(TASK, proc.stdout)),
        background.spawn(service._process_output(TASK, proc.stderr, is_stderr=True)),
        background.spawn(
            service._monitor_process(TASK, proc, tmp_path, "001-x", ["x"], {"A": "1"})
        ),
    ]
    await asyncio.sleep(0.2)  # the shell has set its trap
    return service, proc, child, logs, store, spies, tasks


@pytest.mark.parametrize("name", list(SCRIPTS))
async def test_stop_finishes_and_writes_the_state(tmp_path, monkeypatch, name):
    service, proc, child, logs, store, spies, tasks = await _running_build(
        tmp_path, monkeypatch, SCRIPTS[name]
    )
    try:
        began = time.monotonic()
        assert await asyncio.wait_for(service.stop_task(TASK), 7) is True
        assert time.monotonic() - began < 4

        logs[0].set_phase_status.assert_any_call("001-x", "planning", "failed")
        assert spies["_update_plan_status"].await_args.args[2] == "failed"
        assert TASK not in service.running_tasks
        spies["release"].assert_called_with(TASK)
        store.mark_terminal.assert_any_await(TASK, "failed", error="stopped by user")

        # Monitor and readers end now, not when the detached process does, so
        # none of them is left to act on a new Start of the same task.
        service.running_tasks[TASK] = MagicMock()
        _, pending = await asyncio.wait(tasks, timeout=2)
        assert not pending
        spies["_retry_task_with_fallback_model"].assert_not_awaited()
        spies["start_task_execution"].assert_not_awaited()
        assert TASK not in service._task_stopped
        if name != "orphan":
            assert await _gone(child)
    finally:
        if _alive(child):
            os.kill(child, signal.SIGKILL)
        for task in tasks:
            task.cancel()


async def test_stopped_build_is_not_retried_with_another_model(tmp_path, monkeypatch):
    service, _, child, _, _, spies, tasks = await _running_build(
        tmp_path, monkeypatch, "sleep 30 & echo $!; wait"
    )
    await service.stop_task(TASK)
    await asyncio.wait_for(asyncio.gather(*tasks), 5)
    spies["_retry_task_with_fallback_model"].assert_not_awaited()
    assert await _gone(child)


async def test_stop_starts_the_next_queued_build(tmp_path, monkeypatch):
    service, _, _, _, _, spies, tasks = await _running_build(
        tmp_path, monkeypatch, "sleep 30 & echo $!; wait"
    )
    tasks[-1].cancel()  # the monitor may drain while the slot is still taken
    await asyncio.wait([tasks[-1]])
    seen: list[bool] = []
    spies["_drain_queue"].side_effect = lambda: seen.append(
        TASK in service.running_tasks
    )
    await service.stop_task(TASK)
    assert seen == [False]


def _patch_recover(monkeypatch, service, tmp_path):
    monkeypatch.setattr(
        execution, "load_projects", lambda: {"p": {"path": str(tmp_path)}}
    )
    monkeypatch.setattr(execution, "get_agent_service", lambda: service)
    monkeypatch.setattr(execution, "keeps_queued_place", AsyncMock(return_value=False))
    monkeypatch.setattr(execution, "refuse_while_fixing", AsyncMock())
    monkeypatch.setattr(execution, "emit_task_status", AsyncMock())
    monkeypatch.setattr(execution, "audit_task_action", AsyncMock())


async def test_recover_does_not_restart_the_build_it_stopped(tmp_path, monkeypatch):
    service, _, child, _, _, spies, tasks = await _running_build(
        tmp_path, monkeypatch, "sleep 30 & echo $!; wait"
    )
    _patch_recover(monkeypatch, service, tmp_path)
    try:
        result = await execution.recover_task(
            TASK, execution.RecoverTaskRequest(force=True), _access={"role": "member"}
        )
        assert result["success"] is True
        _, pending = await asyncio.wait(tasks, timeout=2)
        assert not pending
        spies["_retry_task_with_fallback_model"].assert_not_awaited()
        spies["release"].assert_called_with(TASK)
        assert TASK not in service.running_tasks
        assert await _gone(child)
    finally:
        for task in tasks:
            task.cancel()


async def test_rate_limit_restart_is_not_held_by_a_detached_child(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(mod.get_settings(), "AGENT_MONITOR_SYNC_INTERVAL", 0.1)
    service, _, child, _, _, _, tasks = await _running_build(
        tmp_path, monkeypatch, SCRIPTS["orphan"]
    )
    retry = AsyncMock(return_value=None)
    monkeypatch.setattr(service, "_retry_task_with_profile", retry)
    monkeypatch.setattr(service, "_should_retry_with_failover", lambda: True)
    service._task_profiles[TASK] = {"model": "opus", "attempt": 1, "profileId": "a"}
    service._task_rate_limits[TASK] = True
    try:
        await asyncio.wait_for(tasks[-1], 4)  # the monitor
        retry.assert_awaited()
    finally:
        if _alive(child):
            os.kill(child, signal.SIGKILL)
        for task in tasks:
            task.cancel()


@pytest.mark.parametrize("restart", ["start", "recover"])
async def test_late_monitor_leaves_a_queued_restart_queued(
    tmp_path, monkeypatch, restart
):
    service, proc, _, _, _, spies, tasks = await _running_build(
        tmp_path, monkeypatch, "sleep 30 & echo $!; wait"
    )
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'jobs.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    store = JobStateStore(async_sessionmaker(engine, expire_on_commit=False))
    service._job_store = store
    monkeypatch.setattr(service.settings, "MAX_CONCURRENT_TASKS", 1)
    for name in ("_drain_queue", "start_task_execution"):  # the real ones
        real = getattr(mod.AgentService, name).__get__(service)
        monkeypatch.setattr(service, name, real)

    async def fake_spawn(*, task_id, **_kwargs):
        service.running_tasks[task_id] = fake = MagicMock()
        return fake

    monkeypatch.setattr(service, "_spawn_task_execution", fake_spawn)
    monkeypatch.setattr(service, "_mark_task_queued", AsyncMock())
    _patch_recover(monkeypatch, service, tmp_path)

    # The row is running and another task waits: the queue is full.
    del service.running_tasks[TASK]
    await service.start_task_execution(TASK, tmp_path, "001-x")
    service.running_tasks[TASK] = proc
    await service.start_task_execution("p:002-y", tmp_path, "002-y")

    # Hold the old monitor in its final sync until the new start is queued.
    gate = asyncio.Event()

    async def held_sync(*_):
        await gate.wait()

    spies["_sync_worktree_files"].side_effect = held_sync
    try:
        if restart == "start":
            assert await service.stop_task(TASK)
            await service.start_task_execution(TASK, tmp_path, "001-x")
        else:
            request = execution.RecoverTaskRequest(force=True, autoRestart=True)
            await execution.recover_task(TASK, request, _access={"role": "member"})
        assert await store.get_queued_job_ids() == [TASK]
        gate.set()
        await asyncio.wait_for(tasks[-1], 4)  # the old monitor
        assert await store.get_queued_job_ids() == [TASK]
    finally:
        gate.set()
        for task in tasks:
            task.cancel()
        await engine.dispose()


@pytest.mark.parametrize("retry", ["model", "profile"])
async def test_a_retried_build_leads_its_own_group(tmp_path, monkeypatch, retry):
    """Else Stop signals the web server's group."""
    service = mod.AgentService()
    args = ("p:001-x", tmp_path, "001-x", ["sleep", "5"], dict(os.environ))
    monkeypatch.setattr(agent_credential, "coder_allowed", lambda _: True)
    monkeypatch.setattr(events, "broadcast_event", AsyncMock())
    monkeypatch.setattr(service, "_emit_profile_switch", AsyncMock())
    monkeypatch.setattr(service, "_resolve_claude_token", lambda **_: ("t", "b", "B"))
    if retry == "model":
        proc = await service._retry_task_with_fallback_model(*args)
    else:
        proc = await service._retry_task_with_profile(*args, "a", "early_failure")
    try:
        assert os.getpgid(proc.pid) == proc.pid
    finally:
        proc.kill()
        await proc.wait()
