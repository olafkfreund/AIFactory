"""A Stop ends one run, also between two of its processes (#2523).

Fake short processes only; only the moment at which Stop arrives is arranged.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "web-server"))

from server.rmux import integration  # type: ignore[import-not-found]
from server.routes import execution  # type: ignore[import-not-found]
from server.services import (  # type: ignore[import-not-found]
    agent_emit,
    delegation_runner,
    notification_service,
    project_settings_store,
    question_pause,
)
from server.services.agent_service import (  # type: ignore[import-not-found]
    AgentService,
)
from server.services.process_monitor import (  # type: ignore[import-not-found]
    _start_next,
)
from server.websockets import events  # type: ignore[import-not-found]

TASK = "p:001-x"
_EXEC = asyncio.create_subprocess_exec


def _service(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    service = AgentService()
    service._store_enabled = False
    for name in (
        "_update_plan_status",
        "_safe_emit_task_status",
        "_emit_progress",
        "_drain_queue",
        "_sync_worktree_files",
    ):
        monkeypatch.setattr(service, name, AsyncMock(return_value=None))
    # No database: the project has no saved settings.
    for name, value in (("load_project_env", None), ("mcp_spawn_env", {})):
        monkeypatch.setattr(project_settings_store, name, AsyncMock(return_value=value))
    spec_dir = tmp_path / ".aifactory" / "specs" / "001-x"
    spec_dir.mkdir(parents=True)
    service._spec_dirs[TASK] = spec_dir
    return service


def _fake_store(service: Any, monkeypatch: Any, **calls: Any) -> Any:
    """The durable path: the row is admitted, then stopped."""
    store = MagicMock()
    for name, value in (
        ("admit", "started"),
        ("mark_running", None),
        ("mark_terminal", None),
        ("claim_fixer", True),  # a spec creation takes the claim first (#2495)
        ("release_fixer", None),
        ("remove_queued", False),
        ("get_state", None),
    ):
        setattr(store, name, calls.get(name) or AsyncMock(return_value=value))
    service._store_enabled = True
    monkeypatch.setattr(service, "_store", lambda: store)
    return store


def _terminals() -> int:
    """Open master ends of pseudo-terminals in this process."""
    found = 0
    for fd in Path("/proc/self/fd").iterdir():
        with contextlib.suppress(OSError):
            found += str(fd.readlink()).endswith("ptmx")
    return found


async def _run(*cmd: str) -> asyncio.subprocess.Process:
    return await _EXEC(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )


async def test_a_stopped_runs_late_monitor_leaves_the_next_run_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(monkeypatch, tmp_path)
    gate = asyncio.Event()

    async def slow_sync(*_: Any) -> None:
        if not gate.is_set():  # only the first monitor to get here waits
            gate.set()
            await asyncio.sleep(1)

    monkeypatch.setattr(service, "_sync_worktree_files", slow_sync)
    old = await _run("sleep", "30")
    service.running_tasks[TASK] = old
    old_monitor = asyncio.create_task(
        service._monitor_process(TASK, old, tmp_path, "001-x")
    )
    await asyncio.sleep(0.05)
    assert await service.stop_task(TASK)
    await gate.wait()

    new = await _run("false")  # started again, and it fails at once
    service.running_tasks[TASK] = new
    await service._monitor_process(TASK, new, tmp_path, "001-x")
    await old_monitor

    assert TASK not in service.running_tasks  # not left "already running"


def _spec_created(service: Any, _tmp_path: Path, monkeypatch: Any) -> None:
    from server.services import process_monitor  # noqa: PLC0415

    monkeypatch.setattr(
        process_monitor, "resolve_created_spec_dir", lambda *_: service._spec_dirs[TASK]
    )
    (service._spec_dirs[TASK] / "spec.md").write_text("# x")


def _subtasks_left(service: Any, _tmp_path: Path, _monkeypatch: Any) -> None:
    plan = {"phases": [{"subtasks": [{"id": "1", "status": "pending"}]}]}
    (service._spec_dirs[TASK] / "implementation_plan.json").write_text(json.dumps(plan))


@pytest.mark.parametrize("durable", [False, True])
@pytest.mark.parametrize("moment", ["before_spawn", "during_spawn"])
@pytest.mark.parametrize("handoff", [_spec_created, _subtasks_left])
async def test_stop_between_two_processes_leaves_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    handoff: Any,
    moment: str,
    durable: bool,
) -> None:
    service = _service(monkeypatch, tmp_path)
    if durable:  # no admission lock orders Stop and start: slow the clean-up
        _fake_store(service, monkeypatch)

        async def slow(*_: Any) -> None:
            await asyncio.sleep(0.2)

        monkeypatch.setattr(service, "_emit_progress", slow)
    handoff(service, tmp_path, monkeypatch)
    monitor = service._monitor_process
    for name in ("_process_output", "_monitor_process"):  # of the next process
        monkeypatch.setattr(service, name, AsyncMock(return_value=None))
    started: list[asyncio.subprocess.Process] = []
    stops: list[bool] = []

    requests: list[asyncio.Task[None]] = []

    async def request() -> None:  # the Stop route
        running = await service.is_running_anywhere(TASK)
        stops.append(running and await service.stop_task(TASK))

    async def stop() -> None:  # it arrives while the start is under way
        requests.append(asyncio.create_task(request()))
        await asyncio.sleep(0.05)

    async def fake_exec(*_: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        if moment == "during_spawn":
            await stop()
        started.append(await _EXEC("sleep", "30", **kwargs))
        return started[-1]

    async def load_env(*_: Any) -> None:  # awaited before the process is made
        if moment == "before_spawn":
            await stop()

    monkeypatch.setattr(project_settings_store, "load_project_env", load_env)
    proc = await _run("true")
    service.running_tasks[TASK] = proc
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    try:
        spec_id = None if handoff is _spec_created else "001-x"  # as each monitor
        await monitor(TASK, proc, tmp_path, spec_id, ["x"], {"A": "1"})
        await asyncio.gather(*requests)

        assert stops == [True]
        assert len(started) == (1 if moment == "during_spawn" else 0)
        assert all(p.returncode is not None for p in started)
        assert TASK not in service.running_tasks
        assert not service.is_running(TASK)
        assert not service._handoffs
        assert service._update_plan_status.await_args.args[2] == "failed"
    finally:
        for left in started:
            if left.returncode is None:
                left.kill()
                await left.communicate()


async def _exited() -> asyncio.subprocess.Process:
    run = await _run("true")
    await run.communicate()
    return run


@pytest.mark.parametrize("backend", ["kubejob", "queued"])
async def test_stop_waits_for_a_start_without_a_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    """A Job being dispatched, or a build being queued, is ended too."""
    service = _service(monkeypatch, tmp_path)
    row: dict[str, Any] = {"lifecycle_state": "running", "worker_ref": {}}
    under_way, go = asyncio.Event(), asyncio.Event()
    queued: list[str] = []

    async def admit(*_: Any, **__: Any) -> str:
        if backend == "queued":
            under_way.set()
            await go.wait()
            queued.append(TASK)
            return "queued"
        return "started"

    async def dispatch(**_: Any) -> None:
        under_way.set()
        await go.wait()
        row["worker_ref"] = {"kind": "k8s-job"}  # the Job exists from here
        service._active_kubejob_task_ids.add(TASK)  # as the real dispatch does
        service._kubejob_dispatched_this_tick.add(TASK)

    async def remove_queued(_: str) -> bool:
        return bool(queued) and bool(queued.pop())

    async def get_state(_: str) -> dict[str, Any]:
        return dict(row)

    _fake_store(
        service,
        monkeypatch,
        admit=admit,
        remove_queued=remove_queued,
        get_state=get_state,
    )
    monkeypatch.setattr(service, "_kubejob_backend_enabled", lambda: True)
    monkeypatch.setattr(service, "_start_build_unit", dispatch)
    monkeypatch.setattr(service, "_mark_task_queued", AsyncMock())
    for name in ("_reap_kubejob_console", "_report_kubejob_usage"):
        monkeypatch.setattr(service, name, AsyncMock())
    delete_job = AsyncMock()
    monkeypatch.setattr(
        service, "_build_backend", lambda: MagicMock(delete_job=delete_job)
    )
    run = await _exited()
    service._handoffs[TASK] = run

    following = asyncio.create_task(
        _start_next(
            service,
            TASK,
            run,
            service.start_task_execution,
            task_id=TASK,
            project_path=tmp_path,
            spec_id="001-x",
        )
    )
    await under_way.wait()
    stop = asyncio.create_task(service.stop_task(TASK))
    await asyncio.sleep(0.05)
    assert not stop.done()  # waits for the start
    assert service.is_running(TASK)  # so the Start route refuses too
    again = asyncio.create_task(service.stop_task(TASK))  # pressed twice
    await asyncio.sleep(0.05)
    assert not again.done()
    with pytest.raises(ValueError, match="already running"):  # no new Start yet
        await service.start_task_execution(TASK, tmp_path, "001-x")
    with pytest.raises(ValueError, match="already running"):
        await service.start_spec_creation(TASK, tmp_path, "x", "x")
    go.set()

    assert await stop
    assert await again
    assert not await following
    assert not queued
    assert TASK not in service._starting  # no empty entry per task ever started
    assert delete_job.await_count == (1 if backend == "kubejob" else 0)
    assert not service.is_running(TASK)


async def test_nothing_starts_after_a_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(monkeypatch, tmp_path)
    dispatch = AsyncMock()
    monkeypatch.setattr(service, "_start_build_unit", dispatch)
    run = await _exited()
    run.stopped_by_user = True  # type: ignore[attr-defined]
    assert not await _start_next(service, TASK, run, dispatch)

    async def stopped_midway() -> None:  # as a delegation that then plans
        run.stopped_by_user = True  # type: ignore[attr-defined]
        await service.start_task_execution(TASK, tmp_path, "001-x")

    run.stopped_by_user = False  # type: ignore[attr-defined]
    assert not await _start_next(service, TASK, run, stopped_midway)
    dispatch.assert_not_awaited()


async def test_stop_during_a_delegation_assigns_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server.services import delegation_runner, task_control  # noqa: PLC0415

    service = _service(monkeypatch, tmp_path)
    spec_dir = service._spec_dirs[TASK]
    _subtasks_left(service, tmp_path, monkeypatch)
    emitted = AsyncMock()
    monkeypatch.setattr(events, "emit_task_status", emitted)
    monkeypatch.setattr(events, "broadcast_event", AsyncMock())
    monkeypatch.setattr(
        delegation_runner,
        "_existing_enrichment_comment",
        AsyncMock(return_value=None),
    )
    run = await _exited()
    service._handoffs[TASK] = run
    later: list[asyncio.subprocess.Process] = []

    async def add_comment(*_: Any) -> None:
        assert await service.stop_task(TASK)
        later.append(await _run("sleep", "30"))  # the user starts it again
        service.running_tasks[TASK] = later[0]
        task_control.write_control(spec_dir, status="in_progress")

    provider = MagicMock(add_comment=add_comment, assign_to_user=AsyncMock())
    try:
        assert not await _start_next(
            service,
            TASK,
            run,
            delegation_runner.run_delegation,
            project_id="p",
            project_path=spec_dir.parents[2],
            spec_id="001-x",
            issue_number=1,
            provider=provider,
            planned=True,
        )
        provider.assign_to_user.assert_not_awaited()
        assert "delegated" not in [c.args[1] for c in emitted.await_args_list]
        assert later[0].returncode is None  # the later run is left alone
        assert service.running_tasks[TASK] is later[0]
        # The old delegation's parking does not write over the later run.
        assert task_control.read_control(spec_dir)["status"] == "in_progress"
    finally:
        for left in later:
            left.kill()
            await left.communicate()


async def test_a_monitor_does_not_inherit_a_hand_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server.services import agent_service, process_monitor  # noqa: PLC0415

    service = _service(monkeypatch, tmp_path)
    seen: list[Any] = []

    async def monitor(*_: Any) -> None:  # where a later queue drain runs
        seen.append(agent_service.HANDOFF_RUN.get())

    monkeypatch.setattr(process_monitor, "monitor_process", monitor)
    token = agent_service.HANDOFF_RUN.set(MagicMock(stopped_by_user=True))
    try:
        await asyncio.create_task(service._monitor_process(TASK, await _exited()))
    finally:
        agent_service.HANDOFF_RUN.reset(token)
    assert seen == [None]


async def test_a_failed_spawn_keeps_no_terminal_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(monkeypatch, tmp_path)
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(side_effect=OSError("no"))
    )
    before = _terminals()
    for start in (
        service._spawn_task_execution(TASK, tmp_path, "001-x"),
        service.start_spec_creation(TASK, tmp_path, "t", "d"),
    ):
        with pytest.raises(OSError, match="no"):
            await start
    assert _terminals() == before


@pytest.mark.parametrize("start", ["build", "spec"])
async def test_a_first_start_keeps_no_terminal_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: str
) -> None:
    service = _service(monkeypatch, tmp_path)
    for name in ("_process_output", "_monitor_process"):
        monkeypatch.setattr(service, name, AsyncMock(return_value=None))
    procs: list[asyncio.subprocess.Process] = []

    async def fake_exec(*_: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        procs.append(await _EXEC("true", **kwargs))
        return procs[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    async def run_start() -> None:
        if start == "build":
            await service._spawn_task_execution(TASK, tmp_path, "001-x")
        else:
            await service.start_spec_creation(TASK, tmp_path, "t", "d")
        await procs[-1].communicate()
        await asyncio.sleep(0.05)  # the pipe transports close
        service.running_tasks.pop(TASK)
        await service.end_spec_claim(TASK)  # the faked monitor would release it

    before = _terminals()
    for _ in range(3):
        await run_start()
    assert _terminals() == before


async def test_only_the_hand_off_starts_during_a_hand_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(monkeypatch, tmp_path)
    service._handoffs[TASK] = await _exited()
    with pytest.raises(ValueError, match="already running"):
        await service.start_task_execution(TASK, tmp_path, "001-x")
    with pytest.raises(ValueError, match="already running"):
        await service.start_spec_creation(TASK, tmp_path, "x", "x")


async def test_forced_recover_during_a_hand_off_stops_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(monkeypatch, tmp_path)
    run = await _exited()
    service._handoffs[TASK] = run
    monkeypatch.setattr(
        execution, "load_projects", lambda: {"p": {"path": str(tmp_path)}}
    )
    monkeypatch.setattr(execution, "get_agent_service", lambda: service)

    await execution.recover_task(
        TASK,
        execution.RecoverTaskRequest(force=True, autoRestart=False),
        _access={"role": "member"},
    )

    assert run.stopped_by_user  # type: ignore[attr-defined]


async def test_a_stop_while_the_end_is_written_keeps_the_next_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(monkeypatch, tmp_path)
    writing, go = asyncio.Event(), asyncio.Event()

    async def update(*_: Any, **__: Any) -> bool:
        if not writing.is_set():  # only the old run's own write waits
            writing.set()
            await go.wait()
        return True

    monkeypatch.setattr(service, "_update_plan_status", update)
    reap = AsyncMock()
    monkeypatch.setattr(integration, "reap_if_enabled", reap)
    old = await _run("false")
    service.running_tasks[TASK] = old
    monitor = asyncio.create_task(
        service._monitor_process(TASK, old, tmp_path, "001-x")
    )
    await writing.wait()
    assert await service.stop_task(TASK)
    new = await _exited()
    service.running_tasks[TASK] = new  # started again
    service._task_user_ids[TASK] = "next"
    for mock in (service._emit_progress, reap):
        mock.reset_mock()
    go.set()
    await monitor

    assert service.running_tasks.get(TASK) is new
    assert service._task_user_ids[TASK] == "next"
    service._emit_progress.assert_not_awaited()
    reap.assert_not_awaited()


@pytest.mark.parametrize("command", ["false", "true"])
async def test_a_stop_while_the_end_is_announced_keeps_the_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    service = _service(monkeypatch, tmp_path)
    reap = AsyncMock()
    monkeypatch.setattr(integration, "reap_if_enabled", reap)
    notify = AsyncMock()
    monkeypatch.setattr(notification_service.notification_service, "notify", notify)
    service._task_user_ids[TASK] = "u1"
    old = await _run(command)

    async def announce(*_: Any, **__: Any) -> None:
        # And started again: the session is the next run's.
        old.stopped_by_user = True  # type: ignore[attr-defined]

    monkeypatch.setattr(service, "_emit_progress", announce)
    service._update_plan_status.return_value = True
    service.running_tasks[TASK] = old
    await service._monitor_process(TASK, old, tmp_path, "001-x")

    reap.assert_not_awaited()
    notify.assert_not_awaited()  # no "failed" or "completed" for a stopped run


async def test_a_stop_between_two_events_drops_the_later_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(monkeypatch, tmp_path)
    for name in ("_emit_progress", "_safe_emit_task_status"):  # the real ones
        monkeypatch.setattr(service, name, getattr(AgentService, name).__get__(service))
    old = await _run("false")

    async def update(*_: Any) -> None:
        old.stopped_by_user = True  # type: ignore[attr-defined]

    status, callback = AsyncMock(), MagicMock()
    monkeypatch.setattr(agent_emit, "emit_task_update", update)
    monkeypatch.setattr(agent_emit, "emit_task_status", status)
    service._update_plan_status.return_value = True
    service._progress_callbacks[TASK] = [callback]
    service.running_tasks[TASK] = old
    # Its own task, as in production, so what the monitor marks stays its own.
    await asyncio.create_task(service._monitor_process(TASK, old, tmp_path, "001-x"))

    status.assert_not_awaited()
    callback.assert_not_called()
    await service._safe_emit_task_status(TASK, "human_review")  # others still do
    status.assert_awaited_once()


async def test_no_task_update_from_a_stopped_runs_monitor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(monkeypatch, tmp_path)
    update = AsyncMock()
    monkeypatch.setattr(agent_emit, "emit_task_update", update)

    async def write(*_: Any, **__: Any) -> bool:
        old.stopped_by_user = True  # type: ignore[attr-defined]
        await service._safe_emit_task_update(TASK, {"phase": "failed"})
        return True

    monkeypatch.setattr(service, "_update_plan_status", write)
    old = await _run("false")
    service.running_tasks[TASK] = old
    await service._monitor_process(TASK, old, tmp_path, "001-x")

    update.assert_not_awaited()


async def test_a_failed_continuation_keeps_the_next_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(monkeypatch, tmp_path)
    _subtasks_left(service, tmp_path, monkeypatch)
    new = await _exited()

    async def update(*_: Any, **__: Any) -> bool:
        service.running_tasks[TASK] = new  # Start pressed: nothing was running
        return True

    monkeypatch.setattr(service, "_update_plan_status", update)
    monkeypatch.setattr(
        service, "start_task_execution", AsyncMock(side_effect=OSError("no"))
    )
    old = await _run("true")
    service.running_tasks[TASK] = old
    await service._monitor_process(TASK, old, tmp_path, "001-x", ["x"], {"A": "1"})

    assert service.running_tasks.get(TASK) is new


async def test_a_stopped_planner_leaves_the_next_runs_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(monkeypatch, tmp_path)
    discard = MagicMock()
    monkeypatch.setattr(delegation_runner, "discard_failed_plan", discard)
    old, new = await _exited(), await _exited()

    async def sync(*_: Any) -> None:
        old.stopped_by_user = True  # type: ignore[attr-defined]
        service.running_tasks[TASK] = new

    monkeypatch.setattr(service, "_sync_worktree_files", sync)
    service.running_tasks[TASK] = old
    cmd = ["x", "--stop-after-planning"]
    await service._monitor_process(TASK, old, tmp_path, "001-x", cmd)

    discard.assert_not_called()


async def test_a_stop_while_the_claim_ends_writes_no_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(monkeypatch, tmp_path)
    _spec_created(service, tmp_path, monkeypatch)
    old = await _run("true")

    async def end_claim(_: str) -> None:
        old.stopped_by_user = True  # type: ignore[attr-defined]

    monkeypatch.setattr(service, "end_spec_claim", end_claim)
    service.running_tasks[TASK] = old
    before = sorted(service._spec_dirs[TASK].iterdir())
    await service._monitor_process(TASK, old, tmp_path, None, ["x"], {"A": "1"})

    assert sorted(service._spec_dirs[TASK].iterdir()) == before


async def test_a_stop_while_a_question_is_announced_opens_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(monkeypatch, tmp_path)
    old = await _run("true")

    async def announce(*_: Any) -> None:
        old.stopped_by_user = True  # type: ignore[attr-defined]

    opened = MagicMock()
    monkeypatch.setattr(service, "_safe_emit_task_status", announce)
    for name, value in (("local_pause_claimed", True), ("confirm_local", {})):
        monkeypatch.setattr(question_pause, name, MagicMock(return_value=value))
    monkeypatch.setattr(question_pause, "on_question_open", opened)
    service.running_tasks[TASK] = old
    await service._monitor_process(TASK, old, tmp_path, "001-x")

    opened.assert_not_called()


async def test_a_stop_at_the_review_checkpoint_marks_no_phase(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(monkeypatch, tmp_path)
    monkeypatch.setattr(service.settings, "AGENT_MONITOR_SYNC_INTERVAL", 0.01)
    (service._spec_dirs[TASK] / "plan_review.html").write_text("x")
    old = await _run("sleep", "30")

    async def update(*_: Any, **__: Any) -> bool:
        old.stopped_by_user = True  # type: ignore[attr-defined]
        old.kill()
        return True

    monkeypatch.setattr(service, "_update_plan_status", update)
    service.running_tasks[TASK] = old
    await service._monitor_process(TASK, old, tmp_path, None)

    service._emit_progress.assert_not_awaited()
    assert TASK not in service._task_current_phases
