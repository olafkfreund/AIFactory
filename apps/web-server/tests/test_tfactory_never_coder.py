"""The AIFactory coder never starts on a spec that belongs to TFactory (#2474)."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from server.routes import execution, plan_approval
from server.services import auto_fix_service, task_control
from server.services.agent_service import AgentService
from server.services.agent_task_models import QueuedTask
from server.services.job_state_store import SpawnArgs


@pytest.fixture
def spec_dir(tmp_path: Path) -> Path:
    spec = tmp_path / ".aifactory" / "specs" / "001-x"
    spec.mkdir(parents=True)
    (spec / "implementation_plan.json").write_text(
        json.dumps({"phases": [{"subtasks": [{"id": "1", "status": "pending"}]}]})
    )
    return spec


def _label(spec_dir: Path, label: str) -> None:
    (spec_dir / "requirements.json").write_text(
        json.dumps({"githubIssue": {"labels": [label]}})
    )


def _service() -> tuple[AgentService, AsyncMock]:
    service = AgentService()
    service.settings.MAX_CONCURRENT_TASKS = 5
    service._store_enabled = False  # never a real queue store
    spawn = AsyncMock(return_value=SimpleNamespace(pid=1))
    service._spawn_task_execution = spawn  # type: ignore[method-assign]
    return service, spawn


def _coder(service: AgentService, spec_dir: Path) -> Any:
    return asyncio.run(
        service.start_task_execution(
            task_id="p:001-x",
            project_path=spec_dir.parents[2],
            spec_id=spec_dir.name,
        )
    )


@pytest.mark.parametrize("label", ["handoff:tfactory", "type:testing"])
def test_coder_refused(spec_dir: Path, label: str) -> None:
    _label(spec_dir, label)
    service, spawn = _service()

    with pytest.raises(HTTPException) as refused:
        _coder(service, spec_dir)

    assert refused.value.status_code == 409
    assert "TFactory" in refused.value.detail
    spawn.assert_not_awaited()
    assert not service._task_queue


def test_unreadable_labels_refuse(spec_dir: Path) -> None:
    (spec_dir / "requirements.json").write_text("{")
    service, spawn = _service()

    with pytest.raises(HTTPException) as refused:
        _coder(service, spec_dir)

    assert refused.value.status_code == 409
    spawn.assert_not_awaited()


@pytest.mark.parametrize("label", [None, "handoff:aifactory"])
def test_coder_specs_still_start(spec_dir: Path, label: str | None) -> None:
    if label:
        _label(spec_dir, label)
    service, spawn = _service()

    _coder(service, spec_dir)

    spawn.assert_awaited_once()


def test_issue_labels_do_not_override_the_github_labels(spec_dir: Path) -> None:
    (spec_dir / "requirements.json").write_text(
        json.dumps(
            {
                "githubIssue": {"labels": ["handoff:aifactory"]},
                "issue": {"labels": ["handoff:tfactory"]},
            }
        )
    )
    service, spawn = _service()

    _coder(service, spec_dir)

    spawn.assert_awaited_once()


def test_recover_does_not_restart_the_coder(spec_dir: Path) -> None:
    _label(spec_dir, "handoff:tfactory")
    service, spawn = _service()
    projects = {"p": {"path": str(spec_dir.parents[2])}}
    with (
        patch.object(execution, "load_projects", return_value=projects),
        patch.object(execution, "get_agent_service", return_value=service),
        patch.object(service, "is_queued_anywhere", AsyncMock(return_value=False)),
        patch.object(service, "is_running_anywhere", AsyncMock(return_value=False)),
        patch.object(execution, "emit_task_status", AsyncMock()),
        patch.object(execution, "audit_task_action", AsyncMock()),
    ):
        data = asyncio.run(
            execution.recover_task(
                "p:001-x",
                execution.RecoverTaskRequest(autoRestart=True),
                _access={},
            )
        )["data"]

    spawn.assert_not_awaited()
    assert data["autoRestarted"] is False
    assert "belongs to TFactory" in data["autoRestartError"]


def test_refused_auto_fix_leaves_no_queue_item() -> None:
    items: list[dict[str, Any]] = []
    item = {"issueNumber": 7, "repo": "o/r", "status": "building"}
    with (
        patch.object(auto_fix_service, "get_queue", lambda _p: list(items)),
        patch.object(
            auto_fix_service, "_upsert_queue_item", lambda _p, i: items.append(i)
        ),
        patch.object(
            auto_fix_service,
            "_set_queue",
            lambda _p, q: items.__setitem__(slice(None), q),
        ),
    ):
        from server.services.tfactory_route import SpecRoutingError

        with pytest.raises(SpecRoutingError):
            with auto_fix_service._queued("p", item):
                raise SpecRoutingError("refused")

    assert items == []


def test_durable_admission_refused_before_the_store(spec_dir: Path) -> None:
    _label(spec_dir, "handoff:tfactory")
    service, spawn = _service()
    service._store_enabled = True
    store = MagicMock()
    with (
        patch.object(service, "_store", return_value=store),
        pytest.raises(HTTPException) as refused,
    ):
        _coder(service, spec_dir)

    assert refused.value.status_code == 409
    assert not store.method_calls
    spawn.assert_not_awaited()


def _args(spec_dir: Path) -> dict[str, Any]:
    return {"project_path": spec_dir.parents[2], "spec_id": spec_dir.name}


@pytest.mark.parametrize("durable", [False, True])
@pytest.mark.parametrize("label", ["handoff:tfactory", None])
def test_queue_drain(spec_dir: Path, durable: bool, label: str | None) -> None:
    """Queued before the deploy, or relabelled while queued."""
    if label:
        _label(spec_dir, label)
    task_control.write_control(spec_dir, status="queued")
    service, spawn = _service()
    emit = AsyncMock()
    service._safe_emit_task_status = emit  # type: ignore[method-assign]
    queued = QueuedTask(
        task_id="p:001-x",
        auto_continue=True,
        base_branch=None,
        mode="full",
        force=False,
        user_id="",
        stop_after_planning=False,
        parallel=None,
        workers=None,
        **_args(spec_dir),
    )
    store = MagicMock()
    store.drain = AsyncMock(
        return_value=[
            (
                "p:001-x",
                SpawnArgs(
                    project_path=str(queued.project_path), spec_id=queued.spec_id
                ),
            )
        ]
    )
    store.mark_terminal = AsyncMock()
    store.mark_running = AsyncMock()
    service._store_enabled = durable
    if not durable:
        service._task_queue.append(queued)

    with (
        patch.object(service, "_store", return_value=store),
        patch("server.services.delegation_runner.continue_delegation", AsyncMock()),
        # The real check reads the database when the store is on.
        patch("server.services.agent_kubejob.backend_config_error", lambda _s: None),
        patch.object(service, "_kubejob_backend_enabled", return_value=False),
        patch("server.services.agent_kubejob.inpod_agent_refusal", lambda: None),
    ):
        asyncio.run(service._drain_queue())

    status = task_control.read_control(spec_dir).get("status")
    if label:
        spawn.assert_not_awaited()
        assert status == "backlog"
        emit.assert_awaited_once_with("p:001-x", "backlog")
        assert store.mark_terminal.await_count == int(durable)
    else:
        spawn.assert_awaited_once()


def test_refused_approval_resume_says_why(spec_dir: Path) -> None:
    _label(spec_dir, "handoff:tfactory")
    task_control.write_control(
        spec_dir, status="human_review", review_reason="plan_review"
    )
    service, spawn = _service()
    projects = {"p": {"path": str(spec_dir.parents[2])}}
    with (
        patch.object(plan_approval, "load_projects", return_value=projects),
        patch("server.services.agent_service.get_agent_service", lambda: service),
        patch.object(service, "is_queued_anywhere", AsyncMock(return_value=False)),
        patch.object(service, "is_running_anywhere", AsyncMock(return_value=False)),
        patch.object(plan_approval, "audit_task_action", AsyncMock()),
        patch("server.websockets.events.emit_task_status", AsyncMock()),
    ):
        data = asyncio.run(
            plan_approval.approve_plan(
                "p:001-x", plan_approval.ApprovePlanRequest(), _access={}
            )
        )

    spawn.assert_not_awaited()
    assert data["autoRestarted"] is False
    assert "belongs to TFactory" in data["message"]


@pytest.mark.parametrize("label", ["handoff:tfactory", "type:testing"])
def test_auto_fix_import_of_a_tfactory_issue_never_starts_the_coder(
    tmp_path: Path, label: str
) -> None:
    issue = SimpleNamespace(
        number=7, title="t", body="b", state="open", labels=[label], url=""
    )
    provider = SimpleNamespace(fetch_issue=AsyncMock(return_value=issue))
    projects = {"p": {"path": str(tmp_path)}}
    service, spawn = _service()
    items: list[dict[str, Any]] = []
    with (
        patch("server.project_registry.load_projects", return_value=projects),
        patch.object(auto_fix_service, "_provider_for", return_value=provider),
        patch.object(auto_fix_service, "get_config", return_value=None),
        patch.object(auto_fix_service, "get_queue", lambda _p: list(items)),
        patch.object(
            auto_fix_service, "_upsert_queue_item", lambda _p, i: items.append(i)
        ),
        patch.object(
            auto_fix_service,
            "_set_queue",
            lambda _p, q: items.__setitem__(slice(None), q),
        ),
        patch("server.services.agent_service.get_agent_service", lambda: service),
        patch("server.websockets.events.broadcast_event", AsyncMock()),
        pytest.raises(HTTPException) as refused,
    ):
        asyncio.run(auto_fix_service.start_auto_fix("p", 7))

    assert refused.value.status_code == 409
    spawn.assert_not_awaited()
    assert items == []


@pytest.mark.parametrize("creation", [False, True])  # it passes no spec id
@pytest.mark.parametrize("retry", ["fallback_model", "profile"])
def test_a_relabelled_spec_is_not_retried(
    spec_dir: Path, retry: str, creation: bool
) -> None:
    _label(spec_dir, "handoff:tfactory")
    service, _ = _service()
    args: list[Any] = ["p:001-x", spec_dir.parents[2], spec_dir.name, ["run.py"], {}]
    if creation:
        args[2] = None
    if retry == "profile":
        args += ["failed", "rate limit"]
    exec_ = AsyncMock()
    with (
        patch("asyncio.create_subprocess_exec", exec_),
        patch.object(
            service, "_resolve_claude_token", return_value=("t", "other", "o")
        ),
        patch("server.websockets.events.broadcast_event", AsyncMock()),
    ):
        proc = asyncio.run(getattr(service, f"_retry_task_with_{retry}")(*args))

    assert proc is None
    exec_.assert_not_awaited()


class _Exited:
    pid: int | None = None

    async def wait(self, **_kw: Any) -> int:
        return 0


def test_refused_auto_start_is_not_recorded_completed(spec_dir: Path) -> None:
    _label(spec_dir, "handoff:tfactory")
    service, spawn = _service()
    with (
        patch.object(service, "_emit_progress", AsyncMock()),
        patch.object(service, "_safe_emit_task_status", AsyncMock()),
        patch("server.websockets.events.emit_task_status", AsyncMock()),
    ):
        asyncio.run(
            service._monitor_process(
                "p:001-x", _Exited(), spec_dir.parents[2], None, None, None
            )
        )

    spawn.assert_not_awaited()
    assert task_control.read_control(spec_dir).get("status") == "backlog"
