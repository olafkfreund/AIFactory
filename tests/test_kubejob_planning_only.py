"""A planning-only build Job is not a completed build (#2408). No cluster."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "apps" / "web-server"))
sys.path.insert(0, str(Path(__file__).parent.parent / "apps" / "backend"))

from core import workspace_fetch
from server.routes import task_service
from server.services import task_control
from server.services.agent_service import AgentService
from server.services.build_backend import (
    BuildBackendUnavailableError,
    KubeJobBuildBackend,
)
from server.websockets import events

from tests.test_agent_service_kubejob_backend import (
    PHASED,
    SPEC,
    TASK,
    USAGE,
    _kj,
    _rtc,
    _statuses,
)


async def _start(
    k: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, *, planning: bool
) -> AsyncMock:
    """Start a Job through the real launch point; return the status broadcast."""
    monkeypatch.setattr(k.svc, "_kubejob_backend_enabled", lambda: True)
    monkeypatch.setattr(k.svc, "_dispatch_build_job", AsyncMock())
    monkeypatch.setattr(
        "server.services.agent_kubejob.backend_config_error", lambda _s: None
    )
    k.svc._store_enabled = True
    emit = AsyncMock()
    monkeypatch.setattr(events, "emit_task_status", emit)
    await k.svc._start_build_unit(
        task_id=TASK,
        project_path=k.spec_dir.parents[2],
        spec_id=SPEC,
        stop_after_planning=planning,
    )
    return emit


@pytest.mark.parametrize("packed", [True, False])
async def test_a_planning_job_is_not_completed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, packed: bool
) -> None:
    k = _kj(tmp_path, monkeypatch, plan=PHASED, usage=packed)
    if not packed:  # co-mount: the Job wrote the usage file in place
        (k.spec_dir / "token_usage.json").write_text(json.dumps(USAGE))
    emit = await _start(k, monkeypatch, planning=True)
    memory = Mock(return_value=True)
    monkeypatch.setattr(workspace_fetch, "maybe_fetch_memory", memory)
    task_control.write_control(k.spec_dir, status="in_progress")
    rtc = _rtc(monkeypatch)

    # The portal was down when the Job ended: only the disk and the row are left.
    await KubeJobBuildBackend(k.store, on_done=k.svc._on_kubejob_build_done)._done(TASK)

    assert rtc.await_count == 0
    assert not (k.spec_dir / ".terminal_completion_emitted").exists()
    assert task_control.read_control(k.spec_dir)["status"] == "backlog"
    emit.assert_awaited_once_with(TASK, "backlog")
    assert _statuses(k) == ["backlog"]  # the usage, and nothing terminal
    assert k.drained == [1]
    logs = json.loads((k.spec_dir / "task_logs.json").read_text())
    assert logs["phases"]["planning"]["status"] == "completed"
    memory.assert_called_once_with(k.spec_dir, SPEC)


async def test_a_new_start_does_not_change_how_the_ended_job_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``done`` row admits a new start while the old Job is still being ended."""
    k = _kj(tmp_path, monkeypatch, plan=PHASED)
    await _start(k, monkeypatch, planning=True)
    rtc = _rtc(monkeypatch)

    async def new_full_start(_job_id: str) -> None:
        task_control.record_planning_only(k.spec_dir, False)

    monkeypatch.setattr(
        "server.services.agent_kubejob._kubejob_review_reason", new_full_start
    )
    await k.svc._on_kubejob_build_done(TASK)
    assert rtc.await_count == 0


async def test_a_build_after_the_planning_run_completes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    k = _kj(tmp_path, monkeypatch, plan=PHASED)
    await _start(k, monkeypatch, planning=True)
    await _start(k, monkeypatch, planning=False)
    rtc = _rtc(monkeypatch)
    await k.svc._on_kubejob_build_done(TASK)
    assert rtc.await_count >= 1  # the done path, then the status record


@pytest.mark.parametrize(
    ("planning", "lifecycle", "shown"),
    [
        (True, "done", "backlog"),
        (False, "done", "human_review"),
        (True, "failed", "human_review"),
    ],
)
async def test_the_done_row_does_not_show_a_planning_run_as_completed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    planning: bool,
    lifecycle: str,
    shown: str,
) -> None:
    k = _kj(tmp_path, monkeypatch)
    await _start(k, monkeypatch, planning=planning)
    monkeypatch.setattr(task_service, "resolve_project_path", lambda _p: tmp_path)
    monkeypatch.setattr("server.services.job_state_store.store_enabled", lambda: True)
    monkeypatch.setattr(
        "server.services.agent_service.get_agent_service", lambda: k.svc
    )

    async def state(_job_id: str) -> dict[str, str]:
        return {"lifecycle_state": lifecycle}

    k.store.get_state = state
    task = SimpleNamespace(
        id=TASK, project_id="p", spec_id=SPEC, status="backlog", review_reason=None
    )
    await task_service.overlay_durable_status([task])
    assert task.status == shown


def _restarted(k: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> AgentService:
    """A new portal: nothing in memory, only the disk and the job-state row."""
    svc = AgentService.__new__(AgentService)
    svc.settings = k.svc.settings
    svc._kubejob_log_streamers = {}
    svc._active_kubejob_task_ids = set()
    svc.running_tasks = {}
    svc._store_enabled = True
    for name in (
        "_store",
        "_build_backend",
        "_drain_queue",
        "_release_task_credential",
        "_safe_emit_task_status",
    ):
        monkeypatch.setattr(svc, name, getattr(k.svc, name))
    monkeypatch.setattr(svc, "_update_plan_status", AsyncMock())
    return svc


def _finished_store(k: SimpleNamespace, *, running: bool = False) -> None:
    """Make the fake row read ``done``; ``running`` adds a newer admitted run."""

    async def state(_job_id: str) -> dict[str, str]:
        return {"lifecycle_state": "done"}

    async def running_ids() -> list[str]:
        return [TASK] if running else []

    async def queued_ids() -> list[str]:
        return []

    k.store.get_state = state
    k.store.get_running_job_ids = running_ids
    k.store.get_queued_job_ids = queued_ids


@pytest.mark.parametrize("written", ["in_progress", "planning", "completed", "done"])
@pytest.mark.parametrize("queued", [False, True])
async def test_the_job_plan_does_not_set_the_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, queued: bool, written: str
) -> None:
    remote = {**PHASED, "status": written, "phase": "planning"}
    k = _kj(tmp_path, monkeypatch, remote_plan=remote)
    if queued:  # parked at the concurrency cap, then drained
        task_control.write_control(k.spec_dir, status="queued")
    emit = await _start(k, monkeypatch, planning=True)
    before = task_control.read_control(k.spec_dir)
    assert before.get("status") == ("queued" if queued else None)
    _finished_store(k)
    rtc = _rtc(monkeypatch)
    svc = _restarted(k, monkeypatch)

    await KubeJobBuildBackend(k.store, on_done=svc._on_kubejob_build_done)._done(TASK)

    assert rtc.await_count == 0
    emit.assert_awaited_once_with(TASK, "backlog")
    # The Job's plan did arrive, and still says what the agent wrote.
    plan = json.loads((k.spec_dir / "implementation_plan.json").read_text())
    assert plan["status"] == written

    monkeypatch.setattr(task_service, "resolve_project_path", lambda _p: tmp_path)
    monkeypatch.setattr("server.services.job_state_store.store_enabled", lambda: True)
    monkeypatch.setattr("server.services.agent_service.get_agent_service", lambda: svc)
    monkeypatch.setattr(
        "server.project_registry.load_projects",
        lambda: {"p": {"path": str(tmp_path)}},
    )
    task = task_service.spec_to_task("p", k.spec_dir)
    await task_service.overlay_durable_status([task])
    assert task.status == "backlog"
    assert await svc.reap_abandoned_tasks(deadline_seconds=-1) == []


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        ("human_review", None),
        ("done", None),
        ("in_progress", "needs_input"),
        (None, "needs_input"),
    ],
)
async def test_a_task_that_moved_on_is_not_parked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str | None,
    reason: str | None,
) -> None:
    # No status in the local plan, so ``status=None`` really is none.
    k = _kj(tmp_path, monkeypatch, plan={"phases": PHASED["phases"]})
    emit = await _start(k, monkeypatch, planning=True)
    task_control.write_control(k.spec_dir, status=status, review_reason=reason)

    await k.svc._on_kubejob_build_done(TASK)

    control = task_control.read_control(k.spec_dir)
    assert (control.get("status"), control.get("reviewReason")) == (status, reason)
    emit.assert_not_awaited()


async def test_a_full_build_writes_no_planning_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    k = _kj(tmp_path, monkeypatch, plan=PHASED)
    await _start(k, monkeypatch, planning=False)
    assert not task_control.control_file_path(k.spec_dir).exists()


async def test_a_newer_run_is_not_parked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    k = _kj(tmp_path, monkeypatch, plan=PHASED)
    emit = await _start(k, monkeypatch, planning=True)
    task_control.write_control(k.spec_dir, status="queued")
    _finished_store(k, running=True)
    phase = Mock()
    monkeypatch.setattr(
        "server.services.agent_kubejob.TaskLogWriter.set_phase_status", phase
    )

    await k.svc._on_kubejob_build_done(TASK)

    assert task_control.read_control(k.spec_dir)["status"] == "queued"
    emit.assert_not_awaited()
    phase.assert_not_called()


async def test_a_status_taken_over_from_an_old_plan_is_parked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    k = _kj(tmp_path, monkeypatch, plan=PHASED)
    emit = await _start(k, monkeypatch, planning=True)
    task_control.write_control(k.spec_dir, status="planning")

    await k.svc._on_kubejob_build_done(TASK)

    assert task_control.read_control(k.spec_dir)["status"] == "backlog"
    emit.assert_awaited_once_with(TASK, "backlog")


@pytest.mark.parametrize("broken", ["phase status", "memory fetch", "parking"])
async def test_one_failed_step_does_not_stop_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    k = _kj(tmp_path, monkeypatch, plan=PHASED)
    emit = await _start(k, monkeypatch, planning=True)
    memory = Mock(return_value=True)
    phase = Mock()
    monkeypatch.setattr(workspace_fetch, "maybe_fetch_memory", memory)
    monkeypatch.setattr(
        "server.services.agent_kubejob.TaskLogWriter.set_phase_status", phase
    )
    if broken == "parking":
        emit.side_effect = OSError("no")
    else:
        {"phase status": phase, "memory fetch": memory}[broken].side_effect = OSError()

    await k.svc._on_kubejob_build_done(TASK)

    assert task_control.read_control(k.spec_dir)["status"] == "backlog"
    emit.assert_awaited_once_with(TASK, "backlog")
    phase.assert_called_once()
    memory.assert_called_once()
    assert k.drained == [1]


@pytest.mark.parametrize("planning", [True, False])
async def test_an_in_pod_start_writes_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, planning: bool
) -> None:
    k = _kj(tmp_path, monkeypatch, plan=PHASED)
    await _start(k, monkeypatch, planning=not planning)
    monkeypatch.setattr(k.svc, "_kubejob_backend_enabled", lambda: False)
    monkeypatch.setattr(k.svc, "_spawn_task_execution", AsyncMock())
    k.svc._store_enabled = False

    await k.svc._start_build_unit(
        task_id=TASK,
        project_path=k.spec_dir.parents[2],
        spec_id=SPEC,
        stop_after_planning=planning,
    )

    control = task_control.read_control(k.spec_dir)
    assert bool(control.get("planningOnly")) is planning


async def test_a_refused_in_pod_start_leaves_the_record_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    k = _kj(tmp_path, monkeypatch, plan=PHASED)
    await _start(k, monkeypatch, planning=True)
    monkeypatch.setattr(k.svc, "_kubejob_backend_enabled", lambda: False)
    monkeypatch.setattr(
        "server.services.agent_kubejob.inpod_agent_refusal", lambda: "not here"
    )

    with pytest.raises(BuildBackendUnavailableError):
        await k.svc._start_build_unit(
            task_id=TASK, project_path=k.spec_dir.parents[2], spec_id=SPEC
        )

    assert task_control.read_control(k.spec_dir)["planningOnly"] is True
