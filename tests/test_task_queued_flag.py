"""#2448: the task payload says whether the build waits in the build queue."""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

_ROOT = Path(__file__).parent.parent
for _p in (_ROOT / "apps" / "web-server", _ROOT / "apps" / "backend", _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from server.routes import execution, task_service  # noqa: E402
from server.services import agent_queue  # noqa: E402
from test_stop_queued_task import (  # noqa: E402,F401 - shared fixtures
    ACCESS,
    TASK,
    _finish_first,
    _queue_second,
    _service,
    factory,
    spec,
)


async def _payload(spec_dir: Path) -> dict:
    task = task_service.spec_to_task("proj", spec_dir)
    await task_service.overlay_durable_status([task])
    # GET /api/tasks sends the model itself; the other reads send the dict.
    assert task.model_dump()["queued"] == task_service.task_to_dict(task)["queued"]
    return task_service.task_to_dict(task)


@pytest.mark.parametrize("durable", [False, True])
async def test_queued_task_says_so_until_stopped(monkeypatch, spec, factory, durable):
    service, _ = _service(monkeypatch, factory if durable else None)
    monkeypatch.setattr(
        "server.services.job_state_store.store_enabled", lambda: durable
    )
    await _queue_second(service, spec)
    if durable:  # read on another replica, or after a restart
        service, _ = _service(monkeypatch, factory)

    payload = await _payload(spec)
    assert (payload["status"], payload["queued"]) == ("backlog", True)

    await execution.stop_task(TASK, _access=ACCESS)
    assert (await _payload(spec))["queued"] is False


async def test_unreadable_queue_does_not_fail_the_read(monkeypatch, spec):
    service, _ = _service(monkeypatch)

    async def boom() -> set[str]:
        raise OSError("store down")

    monkeypatch.setattr(service, "queued_task_ids", boom)
    monkeypatch.setattr("server.services.job_state_store.store_enabled", lambda: False)

    assert (await _payload(spec))["queued"] is False


async def test_queued_retry_carries_no_old_progress(monkeypatch, spec):
    service, _ = _service(monkeypatch)
    monkeypatch.setattr("server.services.job_state_store.store_enabled", lambda: False)
    registry = {"proj": {"path": str(spec.parents[2])}}
    monkeypatch.setattr(task_service, "load_projects", lambda: registry)
    log = {"phases": {"failed": {"status": "active"}}}
    (spec / "task_logs.json").write_text(json.dumps(log))
    assert (await _payload(spec))["executionProgress"]["phase"] == "failed"

    await _queue_second(service, spec)

    payload = await _payload(spec)
    assert payload["queued"] is True
    assert "executionProgress" not in payload


async def test_a_task_the_drain_started_is_not_queued(monkeypatch, spec, factory):
    # The queue still lists it; the durable row already says running.
    service, _ = _service(monkeypatch, factory)
    monkeypatch.setattr("server.services.job_state_store.store_enabled", lambda: True)
    await _queue_second(service, spec)
    assert [j for j, _ in await service._store().drain(2)] == [TASK]
    monkeypatch.setattr(service, "queued_task_ids", AsyncMock(return_value={TASK}))

    task = task_service.spec_to_task("proj", spec)
    other = task.model_copy(update={"id": "proj:003-other"})  # keeps the read on
    await task_service.overlay_durable_status([task, other])

    assert (task.status, task.queued) == ("in_progress", False)


async def test_one_queue_read_and_one_warning_for_a_list(monkeypatch, spec, caplog):
    service, _ = _service(monkeypatch)
    monkeypatch.setattr("server.services.job_state_store.store_enabled", lambda: False)
    read = AsyncMock(side_effect=OSError("store down"))
    monkeypatch.setattr(service, "queued_task_ids", read)
    two = [task_service.spec_to_task("proj", spec) for _ in range(2)]

    with caplog.at_level(logging.WARNING, logger=task_service.logger.name):
        await task_service.overlay_durable_status(two)

    assert read.await_count == 1
    assert caplog.text.count("could not read the build queue") == 1
    assert [t.queued for t in two] == [False, False]

    for task in two:
        task.status = "human_review"
    await task_service.overlay_durable_status(two)
    assert read.await_count == 1  # nothing in Backlog: no read


@pytest.mark.parametrize("durable", [False, True])
async def test_the_drain_announces_the_start(monkeypatch, spec, factory, durable):
    """The page ignores progress on a queued card, so it needs this event."""
    service, _ = _service(monkeypatch, factory if durable else None)
    sent: list[tuple[str, str]] = []

    async def _emit(task_id: str, status: str, *_a) -> None:
        sent.append((task_id, status))

    monkeypatch.setattr(agent_queue, "emit_task_status", _emit)
    await _queue_second(service, spec)
    assert (TASK, "queued") in sent
    assert (TASK, "in_progress") not in sent

    await _finish_first(service)

    assert sent[-1] == (TASK, "in_progress")
