"""#2500: a task reset to Backlog stays there after the list is read again."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

_ROOT = Path(__file__).parent.parent
for _p in (_ROOT / "apps" / "web-server", _ROOT / "apps" / "backend", _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import test_status_edit_queued as _edit  # noqa: E402
import test_stop_queued_task as _stop  # noqa: E402
from server.services import job_state_store  # noqa: E402
from server.services.task_control import write_control  # noqa: E402

TASK, _service = _stop.TASK, _stop._service
_patch, _put, _recover = _edit._patch, _edit._put, _edit._recover
# Shared fixtures; pytest finds them by these names.
execution_registry = _edit.execution_registry
factory, spec = _stop.factory, _stop.spec


async def _finished_row(service, lifecycle: str) -> None:
    args = job_state_store.SpawnArgs(
        project_path="p", spec_id="002-queued", auto_continue=True, base_branch=None
    )
    await service._store().admit(TASK, args, 0)
    await service._store().mark_terminal(TASK, lifecycle)


async def _listed(spec) -> tuple[str, str | None]:
    """What a page refresh shows."""
    from server.routes.task_service import overlay_durable_status, spec_to_task

    task = spec_to_task("proj", spec)
    await overlay_durable_status([task])
    return task.status, task.review_reason


def _overlay_on(monkeypatch) -> None:
    monkeypatch.setattr(job_state_store, "store_enabled", lambda: True)


@pytest.mark.parametrize("lifecycle", ["failed", "done"])
@pytest.mark.parametrize("move", [_patch, _put, _recover])
async def test_reset_to_backlog_survives_a_refresh(
    monkeypatch, spec, factory, move, lifecycle
):
    service, _ = _service(monkeypatch, factory)
    _overlay_on(monkeypatch)
    await _finished_row(service, lifecycle)
    assert (await _listed(spec))[0] == "human_review"

    await move("backlog")

    assert await _listed(spec) == ("backlog", None)
    # The other replica shares the database, not the process.
    _service(monkeypatch, factory)
    assert await _listed(spec) == ("backlog", None)
    # The next Start gets a new row.
    await _finished_row(service, "done")
    assert (await service._store().get_state(TASK))["lifecycle_state"] == "done"


@pytest.mark.parametrize("target", ["planning", "cancelled"])
async def test_recover_to_a_status_shown_as_backlog_survives_a_refresh(
    monkeypatch, spec, factory, target
):
    service, _ = _service(monkeypatch, factory)
    _overlay_on(monkeypatch)
    await _finished_row(service, "failed")

    await _recover(target)

    assert await _listed(spec) == ("backlog", None)


async def test_a_failure_nobody_reset_still_shows_errors(monkeypatch, spec, factory):
    service, _ = _service(monkeypatch, factory)
    _overlay_on(monkeypatch)
    await _finished_row(service, "failed")

    assert await _listed(spec) == ("human_review", "errors")


async def test_reset_elsewhere_keeps_the_finished_row(monkeypatch, spec, factory):
    service, _ = _service(monkeypatch, factory)
    await _finished_row(service, "failed")

    await _recover("human_review")

    assert await service._store().get_state(TASK) is not None


@pytest.mark.parametrize("live", ["running", "queued"])
async def test_a_live_row_is_never_removed(monkeypatch, spec, factory, live):
    service, _ = _service(monkeypatch, factory)
    args = job_state_store.SpawnArgs(
        project_path="p", spec_id="002-queued", auto_continue=True, base_branch=None
    )
    if live == "queued":  # another build holds the only slot
        await service._store().admit("proj:001-busy", args, 1)
    await service._store().admit(TASK, args, 1)

    assert await service._store().remove_finished(TASK) is False
    assert (await service._store().get_state(TASK))["lifecycle_state"] == live


@pytest.mark.parametrize("move", [_patch, _put, _recover])
async def test_store_off_still_resets(monkeypatch, spec, move):
    _service(monkeypatch, None)

    await move("backlog")

    assert await _listed(spec) == ("backlog", None)


@pytest.mark.parametrize("move", [_patch, _put, _recover])
async def test_store_failure_changes_nothing(monkeypatch, spec, factory, move):
    service, _ = _service(monkeypatch, factory)

    async def boom(_job_id: str) -> bool:
        raise OSError("db down")

    monkeypatch.setattr(service._store(), "remove_finished", boom)
    with pytest.raises(HTTPException) as refused:
        await move("backlog")

    assert refused.value.status_code == 503
    assert (
        not (spec / "implementation_plan.json").exists()
        or "backlog" not in (spec / "implementation_plan.json").read_text()
    )


@pytest.mark.parametrize("move", [_patch, _put, _recover])
async def test_a_refused_move_keeps_the_finished_row(monkeypatch, spec, factory, move):
    service, _ = _service(monkeypatch, factory)
    await _finished_row(service, "failed")
    if move is _recover:  # a fixer holds the worktree
        monkeypatch.setattr(service, "fixer_works", AsyncMock(return_value=True))
    else:  # the task is paused on a question
        write_control(spec, status="human_review", review_reason="needs_input")

    with pytest.raises(HTTPException) as refused:
        await move("backlog")

    assert refused.value.status_code == 409
    assert await service._store().get_state(TASK) is not None


async def test_the_delete_takes_the_admission_lock(monkeypatch, spec, factory):
    """Without it a Start can read the row, lose it, and fail to update it."""
    service, _ = _service(monkeypatch, factory)
    locked: list[bool] = []

    async def lock(session) -> None:
        locked.append(session.in_transaction())

    monkeypatch.setattr(service._store(), "_maybe_advisory_lock", lock)

    await service._store().remove_finished(TASK)

    assert locked == [True]


@pytest.mark.parametrize(
    ("write", "arg"), [("mark_terminal", "done"), ("set_worker_ref", {})]
)
async def test_a_late_writer_locks_the_row(monkeypatch, spec, factory, write, arg):
    """A delete between its read and its update would fail with StaleDataError."""
    service, _ = _service(monkeypatch, factory)
    await _finished_row(service, "done")
    reads: list[object] = []
    get = AsyncSession.get

    async def spy(session, *args, **kwargs):
        reads.append(kwargs.get("with_for_update"))
        return await get(session, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "get", spy)

    await getattr(service._store(), write)(TASK, arg)

    assert reads == [True]
