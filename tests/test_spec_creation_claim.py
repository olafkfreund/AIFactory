"""#2495: a spec being written makes the task busy on every replica."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

_ROOT = Path(__file__).parent.parent
for _p in (_ROOT / "apps" / "web-server", _ROOT / "apps" / "backend", _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import test_queued_second_worker as _second  # noqa: E402
import test_stop_queued_task as _stop  # noqa: E402
from server.routes import execution, projects, worktree_merge  # noqa: E402
from server.routes.task_service import (  # noqa: E402
    hold_worktree,
    refuse_while_fixing,
)
from server.services import (  # noqa: E402
    agent_spec_creation,
    delegation_runner,
    process_monitor,
)

TASK, _Proc, _service = _second.TASK, _stop._Proc, _stop._service
# Shared fixtures; pytest finds them by these names.
issue_spec, factory, spec = _second.issue_spec, _stop.factory, _stop.spec


class _Spec(_Proc):
    """A spec process that runs until the test ends it."""

    stdout = stderr = None

    def __init__(self) -> None:
        self.done = asyncio.Event()

    def terminate(self) -> None:
        self.done.set()

    kill = terminate

    async def wait(self) -> int:
        await self.done.wait()
        return 0


def _fake_spawn(monkeypatch, service) -> list[_Spec]:
    """The real start path with a fake process and monitor: no agent starts."""
    procs: list[_Spec] = []

    async def exec_(*_args: object, **_kwargs: object) -> _Spec:
        procs.append(_Spec())
        return procs[-1]

    async def monitor(svc, task_id, proc, *_args: object) -> None:
        await proc.done.wait()
        if svc.running_tasks.get(task_id) is proc:
            del svc.running_tasks[task_id]

    monkeypatch.setattr(agent_spec_creation.asyncio, "create_subprocess_exec", exec_)
    monkeypatch.setattr(agent_spec_creation, "inpod_agent_refusal", lambda: None)
    monkeypatch.setattr(process_monitor, "monitor_process", monitor)
    monkeypatch.setattr(service, "_process_output", AsyncMock())
    # A stop ends the fake process, as a signal would.
    monkeypatch.setattr(
        service, "_signal_process_tree", lambda proc, *_a: proc.terminate()
    )
    store = agent_spec_creation.project_settings_store
    monkeypatch.setattr(store, "load_project_env", AsyncMock())
    monkeypatch.setattr(store, "mcp_spawn_env", AsyncMock(return_value={}))
    return procs


async def _write_spec(service, spec_dir: Path, **kwargs: object):
    return await service.start_spec_creation(
        TASK, spec_dir.parents[2], "t", "d", **kwargs
    )


async def _settle() -> None:
    for _ in range(50):
        await asyncio.sleep(0.01)


async def test_another_replica_is_refused_while_a_spec_is_written(
    monkeypatch, issue_spec, factory
):
    owner, _ = _service(monkeypatch, factory)
    other, spawned = _service(monkeypatch, factory)
    procs = _fake_spawn(monkeypatch, owner)
    await _write_spec(owner, issue_spec)

    assert await other.fixer_works(TASK)
    assert await other.claim_fixer(TASK) is None
    monkeypatch.setattr(other, "_process_output", AsyncMock())
    with pytest.raises(ValueError, match="busy"):
        await _write_spec(other, issue_spec)
    with pytest.raises(ValueError):
        await other.start_task_execution(
            task_id=TASK, project_path=issue_spec.parents[2], spec_id=issue_spec.name
        )
    with pytest.raises(HTTPException) as refused:
        async with hold_worktree(TASK, other):
            pass
    assert "spec is being written" in refused.value.detail
    for refusal in (
        refuse_while_fixing(TASK, other),
        worktree_merge.discard_worktree(TASK, _access={"role": "member"}),
    ):
        with pytest.raises(HTTPException) as refused:
            await refusal
        assert refused.value.status_code == 409
        assert "spec is being written" in refused.value.detail
    assert "spec being written" in await projects._busy(other, "proj", issue_spec.name)
    assert "spec is being written" in execution._correction_busy().detail
    assert len(procs) == 1
    assert spawned == []

    procs[0].done.set()
    await _settle()
    assert not await other.fixer_works(TASK)
    async with hold_worktree(TASK, other):
        pass


@pytest.mark.parametrize("durable", [False, True])
async def test_the_writing_replica_behaves_as_before(
    monkeypatch, issue_spec, factory, durable
):
    service, spawned = _service(monkeypatch, factory if durable else None)
    _fake_spawn(monkeypatch, service)
    async with hold_worktree(TASK, service) as claim:  # as Start hands it over
        await _write_spec(service, issue_spec, claim=claim)
    if durable:  # still held in the store after the route's block ended
        other, _ = _service(monkeypatch, factory)
        assert await other.fixer_works(TASK)
    assert not await service.fixer_works(TASK)  # not reported as a fixer here
    assert await service.claim_fixer(TASK) is None

    assert await service.stop_task(TASK)
    # A build right after the stop, before the exit monitor has run.
    await service.start_task_execution(
        task_id=TASK, project_path=issue_spec.parents[2], spec_id=issue_spec.name
    )
    assert spawned == [TASK]


async def test_a_retry_keeps_the_claim(monkeypatch, issue_spec, factory):
    owner, _ = _service(monkeypatch, factory)
    other, _ = _service(monkeypatch, factory)
    _fake_spawn(monkeypatch, owner)

    async def retried(svc, task_id, *_args: object) -> None:
        svc.running_tasks[task_id] = _Spec()

    monkeypatch.setattr(process_monitor, "monitor_process", retried)
    await _write_spec(owner, issue_spec)
    await _settle()
    assert await other.fixer_works(TASK)


async def test_a_failed_start_releases_the_claim(monkeypatch, issue_spec, factory):
    service, _ = _service(monkeypatch, factory)
    _fake_spawn(monkeypatch, service)

    async def refuse(*_args: object, **_kwargs: object) -> None:
        raise OSError("no spawn")

    monkeypatch.setattr(agent_spec_creation.asyncio, "create_subprocess_exec", refuse)
    with pytest.raises(OSError, match="no spawn"):
        await _write_spec(service, issue_spec)
    assert not await service.fixer_works(TASK)
    claim = await service.claim_fixer(TASK)
    assert claim is not None
    await claim.release()


async def test_a_task_being_spawned_reads_as_busy_on_the_writer(
    monkeypatch, issue_spec, factory
):
    """Before the process is in running_tasks the claim is all there is."""
    service, _ = _service(monkeypatch, factory)
    _fake_spawn(monkeypatch, service)
    spawning, go = asyncio.Event(), asyncio.Event()

    async def slow_env(*_args: object) -> dict:
        spawning.set()
        await go.wait()
        return {}

    store = agent_spec_creation.project_settings_store
    monkeypatch.setattr(store, "mcp_spawn_env", slow_env)
    start = asyncio.create_task(_write_spec(service, issue_spec))
    await spawning.wait()
    assert await service.fixer_works(TASK)
    go.set()
    await start
    assert not await service.fixer_works(TASK)


@pytest.mark.parametrize(
    ("pops", "raises"),
    [(True, True), (False, True), (True, False)],  # the last is #1771's handler
)
async def test_a_monitor_that_gives_up_releases_the_claim_at_process_end(
    monkeypatch, issue_spec, factory, pops, raises
):
    owner, _ = _service(monkeypatch, factory)
    other, _ = _service(monkeypatch, factory)
    procs = _fake_spawn(monkeypatch, owner)

    async def broken(svc, task_id, *_args: object) -> None:
        if pops:
            del svc.running_tasks[task_id]
        if raises:
            raise RuntimeError("monitor")

    monkeypatch.setattr(process_monitor, "monitor_process", broken)
    await _write_spec(owner, issue_spec)
    await _settle()
    assert await other.fixer_works(TASK)  # the process still runs
    procs[0].done.set()
    await _settle()
    assert not await other.fixer_works(TASK)


async def test_a_cancelled_monitor_leaves_the_claim_to_expire(
    monkeypatch, issue_spec, factory
):
    """A shutdown cancels the monitor; a spec Job may still be running."""
    real_monitor = process_monitor.monitor_process
    owner, _ = _service(monkeypatch, factory)
    other, _ = _service(monkeypatch, factory)
    _fake_spawn(monkeypatch, owner)
    monkeypatch.setattr(process_monitor, "monitor_process", real_monitor)

    await _write_spec(owner, issue_spec)
    await _settle()
    (monitor,) = [
        task
        for task in asyncio.all_tasks()
        if task.get_coro().__name__ == "_monitor_process"
    ]
    monitor.cancel()
    await _settle()
    assert monitor.done()
    assert await other.fixer_works(TASK)


async def test_an_old_monitor_does_not_release_a_new_starts_claim(
    monkeypatch, issue_spec, factory
):
    """Stop, start again: the first monitor ends while the second spawns."""
    owner, _ = _service(monkeypatch, factory)
    other, _ = _service(monkeypatch, factory)
    _fake_spawn(monkeypatch, owner)
    ended = asyncio.Event()

    async def late(*_args: object) -> None:
        await ended.wait()

    monkeypatch.setattr(process_monitor, "monitor_process", late)
    await _write_spec(owner, issue_spec)
    await _settle()
    assert await owner.stop_task(TASK)

    spawning, go = asyncio.Event(), asyncio.Event()

    async def slow_env(*_args: object) -> dict:
        spawning.set()
        await go.wait()
        return {}

    store = agent_spec_creation.project_settings_store
    monkeypatch.setattr(store, "mcp_spawn_env", slow_env)
    start = asyncio.create_task(_write_spec(owner, issue_spec))
    await spawning.wait()
    ended.set()  # the first monitor returns now
    await _settle()
    assert await other.fixer_works(TASK)
    go.set()
    await start


async def test_the_build_after_the_spec_is_not_refused(
    monkeypatch, issue_spec, factory
):
    """The real monitor, with the spec already on disk when the process ends."""
    real_monitor = process_monitor.monitor_process
    service, spawned = _service(monkeypatch, factory)
    procs = _fake_spawn(monkeypatch, service)
    monkeypatch.setattr(process_monitor, "monitor_process", real_monitor)
    monkeypatch.setattr(
        process_monitor, "resolve_created_spec_dir", lambda *_a: issue_spec
    )
    (issue_spec / "spec.md").write_text("# t")

    await _write_spec(service, issue_spec)
    procs[0].done.set()
    await _settle()
    assert spawned == [TASK]


async def test_the_delegation_after_the_spec_is_not_refused(
    monkeypatch, issue_spec, factory
):
    """The planner run of a delegated task starts from inside the monitor."""
    real_monitor = process_monitor.monitor_process
    service, spawned = _service(monkeypatch, factory)
    procs = _fake_spawn(monkeypatch, service)
    monkeypatch.setattr(process_monitor, "monitor_process", real_monitor)
    monkeypatch.setattr(
        process_monitor, "resolve_created_spec_dir", lambda *_a: issue_spec
    )
    monkeypatch.setattr(
        agent_spec_creation, "build_chain_args", lambda *_a: ["--no-build"]
    )
    monkeypatch.setattr(delegation_runner, "delegation_issue", lambda *_a: 7)

    async def delegate(**_kwargs: object) -> None:
        await service.start_task_execution(
            task_id=TASK,
            project_path=issue_spec.parents[2],
            spec_id=issue_spec.name,
            force=True,
            stop_after_planning=True,
        )

    monkeypatch.setattr(delegation_runner, "run_delegation", delegate)
    (issue_spec / "spec.md").write_text("# t")

    await _write_spec(service, issue_spec)
    procs[0].done.set()
    await _settle()
    assert spawned == [TASK]


@pytest.mark.parametrize("step", ["load_project_env", "mcp_spawn_env"])
@pytest.mark.parametrize("error", [OSError, asyncio.CancelledError])
async def test_a_start_that_fails_before_the_process_releases_the_claim(
    monkeypatch, issue_spec, factory, step, error
):
    service, _ = _service(monkeypatch, factory)
    procs = _fake_spawn(monkeypatch, service)
    store = agent_spec_creation.project_settings_store
    monkeypatch.setattr(store, step, AsyncMock(side_effect=error))
    with pytest.raises(error):
        await _write_spec(service, issue_spec)
    assert procs == []
    claim = await service.claim_fixer(TASK)
    assert claim is not None
    await claim.release()


@pytest.mark.parametrize("error", [OSError, asyncio.CancelledError])
async def test_a_start_that_fails_after_the_process_keeps_the_claim_until_it_ends(
    monkeypatch, issue_spec, factory, error
):
    owner, _ = _service(monkeypatch, factory)
    other, _ = _service(monkeypatch, factory)
    procs = _fake_spawn(monkeypatch, owner)
    monkeypatch.setattr(owner, "_emit_progress", AsyncMock(side_effect=error))
    with pytest.raises(error):
        async with hold_worktree(TASK, owner) as claim:  # as Start hands it over
            await _write_spec(owner, issue_spec, claim=claim)

    await _settle()
    assert await other.fixer_works(TASK)
    procs[0].done.set()
    await _settle()
    assert not await other.fixer_works(TASK)


async def test_a_stale_spec_restart_is_not_refused(monkeypatch, issue_spec, factory):
    service, _ = _service(monkeypatch, factory)
    procs = _fake_spawn(monkeypatch, service)
    await _write_spec(service, issue_spec)

    await service.stop_stale_spec_creation(TASK)
    async with hold_worktree(TASK, service) as claim:
        await _write_spec(service, issue_spec, claim=claim)
    assert len(procs) == 2
    procs[1].done.set()
    await _settle()


async def test_the_start_route_hands_its_claim_over(monkeypatch, issue_spec, factory):
    owner, _ = _service(monkeypatch, factory)
    other, _ = _service(monkeypatch, factory)
    procs = _fake_spawn(monkeypatch, owner)
    monkeypatch.setattr(execution, "get_agent_service", lambda: owner)
    (issue_spec / "requirements.json").write_text('{"title": "t"}')

    answer = await execution.start_task(
        TASK, execution.StartTaskRequest(), Mock(), _access={"role": "member"}
    )

    assert answer["success"]
    assert len(procs) == 1
    assert await other.fixer_works(TASK)
    assert await other.claim_fixer(TASK) is None
    procs[0].done.set()
    await _settle()


async def test_recover_releases_the_claim(monkeypatch, issue_spec, factory):
    owner, _ = _service(monkeypatch, factory)
    other, _ = _service(monkeypatch, factory)
    _fake_spawn(monkeypatch, owner)

    async def never_ends(*_args: object) -> None:
        await asyncio.Event().wait()

    # So only Recover itself can release.
    monkeypatch.setattr(process_monitor, "monitor_process", never_ends)
    monkeypatch.setattr(execution, "get_agent_service", lambda: owner)
    await _write_spec(owner, issue_spec)
    assert await other.fixer_works(TASK)

    await execution.recover_task(
        TASK, execution.RecoverTaskRequest(force=True), _access={"role": "member"}
    )

    assert not await other.fixer_works(TASK)
