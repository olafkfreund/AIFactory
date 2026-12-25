"""#2434: Stop, delete and archive take a queued task out of the queue."""

from __future__ import annotations

import asyncio
import sys
import threading
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

_ROOT = Path(__file__).parent.parent
for _p in (_ROOT / "apps" / "web-server", _ROOT / "apps" / "backend"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from server.database.models import Base, JobState  # noqa: E402
from server.routes import execution, projects, tasks  # noqa: E402
from server.services import agent_service, job_state_store, task_control  # noqa: E402
from server.specpath import spec_dir_for  # noqa: E402

TASK = "proj:002-queued"
FIRST = "proj:001-first"
ACCESS = {"role": "member"}


class _Proc:
    pid = 0
    returncode = 0

    async def wait(self) -> int:
        return 0


@pytest.fixture
def spec(tmp_path, monkeypatch) -> Path:
    """A registered project whose second task has a spec dir."""
    registry = {"proj": {"path": str(tmp_path)}}
    for name in (
        "server.project_registry",
        "server.services.agent_queue",
        "server.routes.tasks",
        "server.routes.projects",
    ):
        monkeypatch.setattr(f"{name}.load_projects", lambda: registry, raising=False)
    spec_dir = spec_dir_for(tmp_path, "002-queued")
    spec_dir.mkdir(parents=True)
    return spec_dir


def _service(monkeypatch, factory: Any = None, gate: asyncio.Event | None = None):
    service = agent_service.AgentService()
    service.settings.MAX_CONCURRENT_TASKS = 1
    service._store_enabled = factory is not None
    if factory is not None:
        service._job_store = job_state_store.JobStateStore(factory)
    spawned: list[str] = []

    async def spawn(*, task_id: str, **_kw: Any) -> _Proc:
        if gate is not None and task_id == TASK:
            await gate.wait()
        service.running_tasks[task_id] = proc = _Proc()
        spawned.append(task_id)
        return proc

    monkeypatch.setattr(service, "_start_build_unit", spawn)
    monkeypatch.setattr(service, "_signal_process_tree", lambda *_a: None)
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: service)
    monkeypatch.setattr(execution, "get_agent_service", lambda: service)
    return service, spawned


async def _queue_second(service, spec_dir: Path) -> None:
    project = spec_dir.parent.parent.parent
    for task_id in (FIRST, TASK):
        await service.start_task_execution(
            task_id=task_id, project_path=project, spec_id=task_id.split(":")[1]
        )


@pytest.fixture
async def factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'jobs.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _finish_first(service) -> None:
    service.running_tasks.pop(FIRST, None)
    if service._store_enabled:
        await service._store().mark_terminal(FIRST, "done")
    await service._drain_queue()


@pytest.mark.parametrize("durable", [False, True])
async def test_stop_removes_a_queued_task(monkeypatch, spec, factory, durable):
    service, spawned = _service(monkeypatch, factory if durable else None)
    await _queue_second(service, spec)
    assert task_control.read_control(spec)["status"] == "queued"
    if durable:  # pressed on another replica, or after a restart
        service, spawned = _service(monkeypatch, factory)

    result = await execution.stop_task(TASK, _access=ACCESS)

    assert result["success"] is True
    assert task_control.read_control(spec)["status"] == "backlog"
    await _finish_first(service)
    assert TASK not in spawned


async def test_stop_while_the_drain_is_starting_it_stops_the_build(monkeypatch, spec):
    gate = asyncio.Event()
    service, spawned = _service(monkeypatch, gate=gate)
    await _queue_second(service, spec)
    drain = asyncio.create_task(_finish_first(service))
    await asyncio.sleep(0.05)  # popped from the queue, not yet in running_tasks

    stop = asyncio.create_task(execution.stop_task(TASK, _access=ACCESS))
    await asyncio.sleep(0.05)
    gate.set()
    await drain

    assert (await stop)["success"] is True
    assert TASK in spawned
    assert TASK not in service.running_tasks


async def test_row_promoted_after_the_check_is_not_reported_stopped(
    monkeypatch, spec, factory
):
    service, _ = _service(monkeypatch, factory)
    await _queue_second(service, spec)
    store = service._store()
    real_remove = store.remove_queued

    async def promoted_first(job_id: str) -> bool:
        await store.mark_terminal(FIRST, "done")
        await store.drain(1)  # another replica takes it
        return await real_remove(job_id)

    monkeypatch.setattr(store, "remove_queued", promoted_first)
    with pytest.raises(HTTPException) as caught:
        await execution.stop_task(TASK, _access=ACCESS)

    assert caught.value.status_code == 500
    assert (await store.get_state(TASK))["lifecycle_state"] == "running"


async def test_row_promoted_between_read_and_delete_is_kept(monkeypatch, spec, factory):
    service, _ = _service(monkeypatch, factory)
    await _queue_second(service, spec)
    real_get = AsyncSession.get

    async def get_then_promote(session, entity, ident, **kw):
        row = await real_get(session, entity, ident, **kw)
        async with factory() as other, other.begin():
            (await real_get(other, JobState, TASK)).lifecycle_state = "running"
        return row

    async def promote_then_execute(session, *a, **kw):
        async with factory() as other, other.begin():
            (await real_get(other, JobState, TASK)).lifecycle_state = "running"
        return await real_execute(session, *a, **kw)

    real_execute = AsyncSession.execute
    monkeypatch.setattr(AsyncSession, "get", get_then_promote)
    monkeypatch.setattr(AsyncSession, "execute", promote_then_execute)
    removed = await service._store().remove_queued(TASK)
    monkeypatch.undo()

    assert removed is False
    async with factory() as session:
        row = await session.get(JobState, TASK)
    assert row is not None and row.lifecycle_state == "running"


async def test_stop_with_an_unreadable_store_fails(monkeypatch, spec, factory):
    service, _ = _service(monkeypatch, factory)
    await _queue_second(service, spec)

    async def down(*_a: Any) -> Any:
        raise OSError("store down")

    monkeypatch.setattr(service._store(), "get_state", down)
    monkeypatch.setattr(service._store(), "remove_queued", down)
    assert await service.is_queued_anywhere("proj:009-unknown") is True
    with pytest.raises(HTTPException) as caught:
        await execution.stop_task(TASK, _access=ACCESS)

    assert caught.value.status_code == 500


async def test_a_failed_label_cleanup_still_reports_the_stop(monkeypatch, spec):
    service, _ = _service(monkeypatch)
    await _queue_second(service, spec)

    def down() -> Any:
        raise RuntimeError("registry down")

    monkeypatch.setattr("server.services.agent_queue.load_projects", down)

    assert await service.remove_queued(TASK) is True


@pytest.mark.parametrize("action", ["delete", "archive"])
async def test_delete_and_archive_take_it_out_of_the_queue(monkeypatch, spec, action):
    service, spawned = _service(monkeypatch)
    await _queue_second(service, spec)

    if action == "delete":
        await tasks.delete_task(TASK, _access=ACCESS)
    else:
        request = projects.ArchiveTasksRequest(taskIds=[TASK])
        await projects.archive_tasks("proj", request, _access=ACCESS)

    await _finish_first(service)
    assert TASK not in spawned


@pytest.mark.parametrize("action", ["delete", "archive"])
async def test_delete_and_archive_refuse_when_the_queue_is_unreadable(
    monkeypatch, spec, factory, action
):
    service, _ = _service(monkeypatch, factory)

    async def down(*_a: Any) -> bool:
        raise OSError("store down")

    monkeypatch.setattr(service._store(), "remove_queued", down)
    if action == "delete":
        with pytest.raises(HTTPException) as caught:
            await tasks.delete_task(TASK, _access=ACCESS)
        assert caught.value.status_code == 503
    else:
        request = projects.ArchiveTasksRequest(taskIds=[TASK])
        with pytest.raises(HTTPException) as caught:
            await projects.archive_tasks("proj", request, _access=ACCESS)
        assert caught.value.status_code == 503
        assert "build queue" in caught.value.detail
        assert not (spec / "implementation_plan.json").exists()
    assert spec.exists()


async def test_stop_that_waits_for_a_mid_spawn_drain_stops_the_build(monkeypatch, spec):
    """The service itself, for a drain that starts after the route has checked."""
    gate = asyncio.Event()
    service, spawned = _service(monkeypatch, gate=gate)
    await _queue_second(service, spec)
    drain = asyncio.create_task(_finish_first(service))
    await asyncio.sleep(0.05)  # popped from the queue, not yet in running_tasks

    stop = asyncio.create_task(service.stop_task(TASK))
    await asyncio.sleep(0.05)
    gate.set()
    await drain

    assert await stop is True
    assert TASK in spawned
    assert TASK not in service.running_tasks


@pytest.mark.parametrize("durable", [False, True])
async def test_remove_project_refuses_while_a_task_is_queued(
    monkeypatch, spec, factory, durable
):
    service, _ = _service(monkeypatch, factory if durable else None)
    await _queue_second(service, spec)
    service.running_tasks.clear()  # only the queued task is left
    archived: list[str] = []

    async def archive(project_id: str, **_kw: Any) -> None:
        archived.append(project_id)

    monkeypatch.setattr(projects, "aarchive_project", archive)
    monkeypatch.setattr(projects, "_project_scope", lambda _a: None)

    with pytest.raises(HTTPException) as caught:
        await projects.remove_project("proj", _access=ACCESS)

    assert caught.value.status_code == 409
    assert not archived


async def test_remove_project_refuses_a_task_another_replica_promoted(
    monkeypatch, spec, factory
):
    service, _ = _service(monkeypatch, factory)
    await _queue_second(service, spec)
    service.running_tasks.clear()
    await service._store().drain(5)  # running in the store, unknown to this server
    archive = AsyncMock()
    monkeypatch.setattr(projects, "aarchive_project", archive)
    monkeypatch.setattr(projects, "_project_scope", lambda _a: None)

    with pytest.raises(HTTPException) as caught:
        await projects.remove_project("proj", _access=ACCESS)

    assert caught.value.status_code == 409
    archive.assert_not_awaited()


async def test_remove_project_refuses_when_the_queue_is_unreadable(
    monkeypatch, spec, factory
):
    service, _ = _service(monkeypatch, factory)

    async def down() -> Any:
        raise OSError("store down")

    monkeypatch.setattr(service._store(), "get_queued_job_ids", down)
    with pytest.raises(HTTPException) as caught:
        await projects.remove_project("proj", _access=ACCESS)

    assert caught.value.status_code == 503


@pytest.mark.parametrize("action", ["delete", "archive"])
async def test_delete_and_archive_refuse_a_row_the_drain_just_promoted(
    monkeypatch, spec, factory, action
):
    service, _ = _service(monkeypatch, factory)
    await _queue_second(service, spec)
    store = service._store()
    real_remove = store.remove_queued

    async def promoted_first(job_id: str) -> bool:
        await store.mark_terminal(FIRST, "done")
        await store.drain(1)  # running, worker_ref still pending
        return await real_remove(job_id)

    monkeypatch.setattr(store, "remove_queued", promoted_first)
    with pytest.raises(HTTPException) as caught:
        if action == "delete":
            await tasks.delete_task(TASK, _access=ACCESS)
        else:
            request = projects.ArchiveTasksRequest(taskIds=[TASK])
            await projects.archive_tasks("proj", request, _access=ACCESS)

    assert caught.value.status_code == (409 if action == "delete" else 400)
    assert "running" in caught.value.detail
    assert spec.exists()
    assert not (spec / "implementation_plan.json").exists()


async def test_the_label_cleanup_runs_off_the_event_loop(monkeypatch, spec):
    service, _ = _service(monkeypatch)
    await _queue_second(service, spec)
    threads: list[int] = []

    def registry() -> dict[str, Any]:
        threads.append(threading.get_ident())
        return {"proj": {"path": str(spec.parent.parent.parent)}}

    monkeypatch.setattr("server.services.agent_queue.load_projects", registry)

    assert await service.remove_queued(TASK) is True
    assert threads and threading.get_ident() not in threads
    assert task_control.read_control(spec)["status"] == "backlog"


async def test_the_label_cleanup_leaves_another_status_alone(monkeypatch, spec):
    service, _ = _service(monkeypatch)
    await _queue_second(service, spec)
    task_control.write_control(spec, status="done")  # moved by a status edit

    assert await service.remove_queued(TASK) is True
    assert task_control.read_control(spec)["status"] == "done"
