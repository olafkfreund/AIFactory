"""A queued build that starts, or fails to start, says so on its card (#2476)."""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import threading
from collections import deque
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from server.database.models import Base
from server.routes import execution, task_service
from server.services import (
    agent_queue,
    agent_service,
    delegation_runner,
    job_state_store,
    task_control,
)
from server.services.agent_service import AgentService, QueuedTask
from server.services.job_state_store import JobStateStore, SpawnArgs
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

TASK = "p1:001-x"
pytestmark = pytest.mark.asyncio


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    seen: list[tuple[Any, ...]] = []

    async def emit(*args: Any) -> None:
        seen.append(args)

    monkeypatch.setattr(agent_queue, "emit_task_status", emit)
    return seen


def _spec(tmp_path: Path) -> Path:
    spec_dir = tmp_path / ".aifactory" / "specs" / "001-x"
    spec_dir.mkdir(parents=True)
    task_control.write_control(spec_dir, status="queued")
    return spec_dir


class _Store:
    def __init__(self, row: str = "queued", promoted: list[Any] | None = None) -> None:
        self.row = row
        self.promoted = promoted or []
        self.terminal: list[str] = []

    async def drain(self, _cap: int) -> list[Any]:
        return self.promoted

    async def get_state(self, _task_id: str) -> dict[str, str]:
        return {"lifecycle_state": self.row}

    async def mark_terminal(self, _task_id: str, state: str, error: str) -> None:
        assert error
        self.terminal.append(state)


def _service(error: Exception | None = None, store: _Store | None = None) -> Any:
    service = AgentService.__new__(AgentService)
    service.running_tasks = {}
    service._task_queue = deque()
    service._fixers = set()
    service._store_enabled = store is not None
    service._store = lambda: store
    service._concurrency_cap = lambda: 1

    async def start(*, task_id: str, **_kw: Any) -> None:
        if error:
            raise error
        service.running_tasks[task_id] = object()

    service._start_build_unit = start
    service._admission_lock = asyncio.Lock()
    return service


def _queue(service: Any, tmp_path: Path, planning: bool = False) -> Any:
    """Park one build and return the service, memory or durable."""
    kwargs: dict[str, Any] = {
        "spec_id": "001-x",
        "auto_continue": True,
        "base_branch": None,
        "mode": None,
        "force": False,
        "user_id": None,
        "stop_after_planning": planning,
        "parallel": False,
        "workers": None,
    }
    if service._store_enabled:
        args = SimpleNamespace(project_path=str(tmp_path), **kwargs)
        service._store().promoted = [(TASK, args)]
    else:
        service._task_queue.append(
            QueuedTask(task_id=TASK, project_path=tmp_path, **kwargs)
        )
    return service


@pytest.mark.parametrize("durable", [False, True])
async def test_start_is_stored(
    tmp_path: Path, events: list[Any], durable: bool
) -> None:
    spec_dir = _spec(tmp_path)
    service = _queue(_service(store=_Store() if durable else None), tmp_path)
    await service._drain_queue()
    assert task_control.read_control(spec_dir)["status"] == "in_progress"
    assert events == [(TASK, "in_progress")]


@pytest.mark.parametrize("durable", [False, True])
async def test_failed_start_shows_on_the_card(
    tmp_path: Path, events: list[Any], durable: bool
) -> None:
    spec_dir = _spec(tmp_path)
    store = _Store() if durable else None
    service = _queue(_service(RuntimeError("boom"), store), tmp_path)
    await service._drain_queue()
    control = task_control.read_control(spec_dir)
    assert (control["status"], control["reviewReason"]) == ("human_review", "errors")
    assert "boom" not in control["reviewDetail"]
    assert events == [(TASK, "human_review", "errors")]
    if store:
        assert store.terminal == ["failed"]


async def test_failed_planner_goes_to_backlog(
    tmp_path: Path, events: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    told = []

    async def nothing(_task_id: str, **kw: object) -> None:
        told.append(kw.get("failed"))

    monkeypatch.setattr(delegation_runner, "continue_delegation", nothing)
    spec_dir = _spec(tmp_path)
    service = _service(RuntimeError("boom"), _Store())
    await _queue(service, tmp_path, planning=True)._drain_queue()
    assert task_control.read_control(spec_dir)["status"] == "backlog"
    assert events == [(TASK, "backlog")]
    assert told == ["the planner could not be started"]


async def test_failure_keeps_a_status_the_start_already_set(
    tmp_path: Path, events: list[Any]
) -> None:
    spec_dir = _spec(tmp_path)
    service = _queue(_service(RuntimeError("refused")), tmp_path)
    task_control.write_control(spec_dir, status="backlog")  # as #2474 does
    await service._drain_queue()
    assert task_control.read_control(spec_dir)["status"] == "backlog"
    assert events == []


async def _park(service: Any, tmp_path: Path) -> None:
    """Start at the cap, so the build is parked."""
    service.running_tasks["p1:other"] = object()
    await service.start_task_execution(
        task_id=TASK, project_path=tmp_path, spec_id="001-x"
    )


def _admitting(store: Any) -> Any:
    service = _service(store=store)
    service._read_correlation_key = lambda *_a: None
    service._make_spawn_args = lambda **kw: SpawnArgs(
        project_path=str(kw["project_path"]), spec_id=kw["spec_id"]
    )
    return service


@pytest.mark.parametrize(
    ("error", "stored", "reason"),
    [
        (None, "in_progress", ()),
        (RuntimeError("boom"), "human_review", ("errors",)),
    ],
)
async def test_another_replica_drains_right_after_admission(
    tmp_path: Path, events: list[Any], error: Exception | None, stored: str, reason: Any
) -> None:
    spec_dir = _spec(tmp_path)
    task_control.write_control(spec_dir, status="in_progress")
    other = _queue(_service(error, _Store()), tmp_path)

    class Store(_Store):
        async def admit(self, *_a: Any, on_park: Any = None, **_kw: Any) -> str:
            if on_park:
                on_park()
            await other._drain_queue()  # the row is committed: B takes it
            return "queued"

    await _park(_admitting(Store()), tmp_path)
    assert task_control.read_control(spec_dir)["status"] == stored
    assert events[-1] == (TASK, stored, *reason)


@pytest_asyncio.fixture
async def real_store(tmp_path: Path) -> AsyncIterator[JobStateStore]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'jobs.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield JobStateStore(async_sessionmaker(engine, expire_on_commit=False))
    await engine.dispose()


async def test_queued_is_stored_before_a_drain_can_see_the_row(
    tmp_path: Path,
    events: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    real_store: JobStateStore,
) -> None:
    spec_dir = _spec(tmp_path)
    task_control.write_control(spec_dir, status="in_progress")
    await real_store.admit("p1:other", SpawnArgs(str(tmp_path), "other"), 1)
    seen: list[int] = []
    write = agent_service._store_queued

    def spy(*args: Any) -> None:
        assert threading.current_thread() is not threading.main_thread()
        # A second connection, as another replica has.
        with contextlib.closing(sqlite3.connect(tmp_path / "jobs.db")) as db:
            query = "select count(*) from job_states where job_id = ?"
            seen.append(db.execute(query, (TASK,)).fetchone()[0])
        write(*args)

    monkeypatch.setattr(agent_service, "_store_queued", spy)
    await _park(_admitting(real_store), tmp_path)
    assert seen == [0]
    assert task_control.read_control(spec_dir)["status"] == "queued"
    assert events == [(TASK, "queued")]


@pytest.mark.usefixtures("events")
@pytest.mark.parametrize("error", [task_control.ControlUnreadableError, OSError])
async def test_a_card_that_cannot_be_written_admits_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    real_store: JobStateStore,
    error: type[Exception],
) -> None:
    await real_store.admit("p1:other", SpawnArgs(str(tmp_path), "other"), 1)

    def fail(*_a: Any, **_kw: Any) -> None:
        raise error("damaged")

    monkeypatch.setattr(task_control, "write_control", fail)
    with pytest.raises(error):
        await _park(_admitting(real_store), tmp_path)
    assert await real_store.get_state(TASK) is None


async def test_memory_queue_stores_queued_before_the_entry(
    tmp_path: Path, events: list[Any]
) -> None:
    spec_dir = _spec(tmp_path)
    task_control.write_control(spec_dir, status="in_progress")
    seen: list[str] = []

    class Queue(deque[Any]):
        def append(self, item: Any) -> None:
            seen.append(task_control.read_control(spec_dir)["status"])
            super().append(item)

    service = _service()
    service._task_queue = Queue()
    await _park(service, tmp_path)
    assert seen == ["queued"]
    assert events == [(TASK, "queued")]


@pytest.mark.usefixtures("events")
async def test_failure_replaces_an_in_progress_stored_during_the_spawn(
    tmp_path: Path,
) -> None:
    spec_dir = _spec(tmp_path)
    service = _queue(_service(store=_Store()), tmp_path)

    async def start(**_kw: Any) -> None:
        task_control.write_control(spec_dir, status="in_progress")  # second Start
        raise RuntimeError("boom")

    service._start_build_unit = start
    await service._drain_queue()
    assert task_control.read_control(spec_dir)["status"] == "human_review"


@pytest.mark.usefixtures("events")
@pytest.mark.parametrize("refused", [False, True])
async def test_reload_keeps_backlog(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    refused: bool,
) -> None:
    """A planner or a TFactory spec that failed to start stays in Backlog."""

    async def nothing(_task_id: str, **_kw: object) -> None:
        return None

    monkeypatch.setattr(delegation_runner, "continue_delegation", nothing)
    monkeypatch.setattr(agent_queue, "coder_allowed", lambda _d: not refused)
    _spec(tmp_path)
    store = _Store()
    service = _queue(
        _service(RuntimeError("boom"), store), tmp_path, planning=not refused
    )
    await service._drain_queue()

    async def get_state(_task_id: str) -> dict[str, str]:
        return {"lifecycle_state": store.terminal[-1]}

    monkeypatch.setattr(store, "get_state", get_state)
    monkeypatch.setattr(job_state_store, "store_enabled", lambda: True)
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: service)
    card = SimpleNamespace(id=TASK, status="backlog", review_reason=None)
    await task_service._overlay_lifecycle([card])
    assert (card.status, card.review_reason) == ("backlog", None)


@pytest.mark.usefixtures("events")
async def test_refused_tfactory_spec_goes_to_backlog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when something stored in_progress before the refusal."""
    monkeypatch.setattr(agent_queue, "coder_allowed", lambda _d: False)
    spec_dir = _spec(tmp_path)
    task_control.write_control(spec_dir, status="in_progress")
    service = _queue(_service(RuntimeError("refused")), tmp_path)
    await service._drain_queue()
    assert task_control.read_control(spec_dir)["status"] == "backlog"


@pytest.mark.parametrize("drained", [None, "in_progress", "human_review", "backlog"])
async def test_recover_does_not_say_queued_for_a_drained_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drained: str | None
) -> None:
    spec_dir = _spec(tmp_path)
    (spec_dir / "implementation_plan.json").write_text("{}")
    sent: list[tuple[str, ...]] = []
    reason = ("errors",) if drained == "human_review" else ()

    async def emit(_task_id: str, *status: str) -> None:
        sent.append(status)

    async def no(*_a: Any, **_kw: Any) -> bool:
        return False

    async def park(**_kw: Any) -> None:
        task_control.write_control(
            spec_dir,
            status=drained or "queued",
            review_reason=reason[0] if reason else None,
        )

    service = SimpleNamespace(
        is_queued_anywhere=no,
        is_running_anywhere=no,
        fixer_works=no,
        remove_queued=no,
        remove_finished_run=no,
        running_tasks={},
        between_runs=lambda _: False,
        start_task_execution=park,
    )
    projects = {"p1": {"path": str(tmp_path)}}
    monkeypatch.setattr(execution, "load_projects", lambda: projects)
    monkeypatch.setattr(execution, "get_agent_service", lambda: service)
    monkeypatch.setattr(execution, "emit_task_status", emit)
    monkeypatch.setattr(execution, "audit_task_action", no)
    data = await execution.recover_task(
        TASK, execution.RecoverTaskRequest(autoRestart=True), _access={}
    )
    # Backlog is what Recover itself wrote: a dispatched Job leaves it there.
    said = "queued" if drained in (None, "backlog") else drained
    assert data["data"]["newStatus"] == said
    assert data["data"]["reviewReason"] == (reason[0] if reason else None)
    assert sent == [(said, *reason)]


async def test_a_granted_slot_is_not_stored_as_queued(
    tmp_path: Path, real_store: JobStateStore
) -> None:
    marks: list[str] = []
    args = SpawnArgs(str(tmp_path), "001-x")
    outcome = await real_store.admit(TASK, args, 1, on_park=lambda: marks.append(TASK))
    assert (outcome, marks) == ("started", [])


async def test_a_task_that_runs_is_not_shown_as_failed(
    tmp_path: Path, events: list[Any]
) -> None:
    spec_dir = _spec(tmp_path)
    service = _queue(_service(), tmp_path)

    async def start(*, task_id: str, **_kw: Any) -> None:
        service.running_tasks[task_id] = object()
        raise RuntimeError("after the process was registered")

    service._start_build_unit = start
    await service._drain_queue()
    assert task_control.read_control(spec_dir)["status"] == "queued"
    assert events == []
