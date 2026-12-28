"""#2545: a task handed to Copilot by delegation gets no local build beside it."""

from __future__ import annotations

import contextlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

_ROOT = Path(__file__).parent.parent
for _p in (_ROOT / "apps" / "web-server", _ROOT / "apps" / "backend", _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import test_status_edit_queued as _edit  # noqa: E402
import test_stop_queued_task as _stop  # noqa: E402
from server import project_registry  # noqa: E402
from server.routes import execution  # noqa: E402
from server.services import copilot_dispatch_service  # noqa: E402
from server.services.delegation_runner import run_delegation  # noqa: E402
from server.websockets import events  # noqa: E402

TASK, _service = _stop.TASK, _stop._service
# Shared fixtures; pytest finds them by these names.
factory, spec = _stop.factory, _stop.spec

FLAGS = {"enableDelegation": True, "githubIssueNumber": 7}


@pytest.fixture(autouse=True)
def _project(spec, monkeypatch) -> None:
    registry = project_registry.load_projects()
    monkeypatch.setattr(execution, "load_projects", lambda: registry)
    monkeypatch.setattr("server.routes.task_service.load_projects", lambda: registry)
    monkeypatch.setattr(project_registry, "save_projects", lambda _p: None)
    monkeypatch.setattr(events, "emit_task_status", AsyncMock())
    monkeypatch.setattr(events, "broadcast_event", AsyncMock())
    (spec / "task_metadata.json").write_text(json.dumps(FLAGS))
    plan = {"phases": [{"subtasks": [{"id": "1", "description": "do it"}]}]}
    (spec / "implementation_plan.json").write_text(json.dumps(plan))


async def _delegate(spec: Path, assign: AsyncMock) -> None:
    provider = SimpleNamespace(
        fetch_comments=AsyncMock(return_value=[]),
        add_comment=AsyncMock(return_value=1),
        assign_to_user=assign,
    )
    await run_delegation(
        project_id="proj",
        project_path=spec.parents[2],
        spec_id=spec.name,
        issue_number=7,
        provider=provider,
    )


async def _start() -> object:
    request = SimpleNamespace(state=SimpleNamespace())
    return await execution.start_task(TASK, execution.StartTaskRequest(), request, {})


@pytest.mark.parametrize("then", ["pr_opened", "delegation_turned_off"])
async def test_no_local_build_right_after_a_delegation(monkeypatch, spec, then) -> None:
    service, spawned = _service(monkeypatch)
    before = datetime.now(UTC)
    await _delegate(spec, AsyncMock())

    meta = json.loads((spec / "task_metadata.json").read_text())
    # Recorded as now, so the #2533 session limit ends the block.
    sent = datetime.fromisoformat(meta["copilot_dispatch"]["dispatched_at"])
    assert before <= sent <= datetime.now(UTC)
    if then == "pr_opened":  # the tracker moves it on; Copilot may still push
        settings = project_registry.load_projects()["proj"].setdefault("settings", {})
        settings["autoFix"] = {
            "queue": [{"issueNumber": 7, "specId": spec.name, "status": "in_review"}]
        }
    else:
        meta["enableDelegation"] = False
        (spec / "task_metadata.json").write_text(json.dumps(meta))

    with pytest.raises(HTTPException) as err:
        await _start()

    assert err.value.status_code == 409
    assert "GitLab Duo), which may still be working" in err.value.detail
    assert spawned == []
    assert meta["githubIssueNumber"] == 7  # the task's own settings are kept


async def test_flags_only_in_requirements_still_record(spec) -> None:
    (spec / "task_metadata.json").unlink()
    (spec / "requirements.json").write_text(json.dumps({"metadata": FLAGS}))
    await _delegate(spec, AsyncMock())

    assert copilot_dispatch_service.copilot_refusal(spec) is not None


async def _recover() -> object:
    request = execution.RecoverTaskRequest(autoRestart=True)
    return await execution.recover_task(TASK, request, {})


async def test_recover_on_an_open_delegation_resets_and_builds_nothing(
    monkeypatch, spec
) -> None:
    service, spawned = _service(monkeypatch)
    await _delegate(spec, AsyncMock())

    result = await _recover()

    assert result["data"]["autoRestarted"] is False
    assert spawned == []


async def test_recover_refuses_a_local_restart_after_a_delegation(
    monkeypatch, spec
) -> None:
    service, spawned = _service(monkeypatch)
    await _delegate(spec, AsyncMock())
    (spec / "task_metadata.json").write_text(
        json.dumps(
            json.loads((spec / "task_metadata.json").read_text())
            | {"enableDelegation": False}
        )
    )

    with pytest.raises(HTTPException) as err:
        await _recover()

    assert err.value.status_code == 409
    assert spawned == []


@pytest.mark.parametrize("error", [RuntimeError, NotImplementedError])
async def test_a_failed_assignment_blocks_nothing(spec, error) -> None:
    with contextlib.suppress(RuntimeError, HTTPException):
        await _delegate(spec, AsyncMock(side_effect=error("no")))

    assert copilot_dispatch_service.copilot_refusal(spec) is None


async def test_a_second_delegation_assigns_nobody_again(spec) -> None:
    """Plan approval and Auto-Fix delegate without going through Start."""
    assign = AsyncMock()
    await _delegate(spec, assign)
    first = (spec / "task_metadata.json").read_text()

    await _delegate(spec, assign)

    assert assign.await_count == 1
    assert (spec / "task_metadata.json").read_text() == first  # not extended


async def test_a_delegated_task_is_not_sent_to_copilot_by_hand(
    monkeypatch, spec
) -> None:
    _service(monkeypatch)
    handed = _edit._copilot(monkeypatch)
    monkeypatch.setattr(execution, "audit_task_action", AsyncMock())
    await _delegate(spec, AsyncMock())
    first = (spec / "task_metadata.json").read_text()

    with pytest.raises(HTTPException) as err:
        await _edit._dispatch()

    assert err.value.status_code == 409
    assert handed == []
    assert (spec / "task_metadata.json").read_text() == first  # not extended


async def test_an_empty_dispatch_block_still_records(spec) -> None:
    meta = {**FLAGS, "copilot_dispatch": None}
    (spec / "task_metadata.json").write_text(json.dumps(meta))

    await _delegate(spec, AsyncMock())

    assert copilot_dispatch_service.copilot_refusal(spec)


def test_a_record_that_cannot_be_written_stops_nothing(tmp_path: Path) -> None:
    copilot_dispatch_service.record_hand_over(
        tmp_path / "gone", "2026-12-27T00:00:00+00:00"
    )
