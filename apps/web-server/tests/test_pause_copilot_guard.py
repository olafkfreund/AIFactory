"""#2394: a paused task is not handed to Copilot."""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from server.routes import execution, plan_approval
from server.services import (
    agent_service,
    auto_fix_service,
    copilot_dispatch_service,
    delegation_runner,
    question_pause,
    task_control,
)
from test_questions_api import app  # noqa: F401 - fixture
from test_unreadable_control import (
    SPEC,
    URL,
    _client,
    _delegated,
    _planner_writes,
    _quiet,
    _spec,
)

REAL_START = execution.start_task  # the app fixture replaces it
PAUSES = ["needs_input", "plan_review", "approval_rejected", "injection_scan"]


def _pause(spec_dir: Path, reason: str) -> None:
    task_control.write_control(spec_dir, status="human_review", review_reason=reason)


def _claim(spec_dir: Path) -> None:
    """What the agent leaves before the monitor has recorded the pause."""
    plan = {"status": "human_review", "reviewReason": "needs_input", "phases": []}
    (spec_dir / "implementation_plan.json").write_text(json.dumps(plan))


def _dispatch_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[TestClient, Mock, AsyncMock]:
    dispatch = Mock(return_value={"agent_handle": "c", "dispatched_at": "now"})
    emit = AsyncMock()
    monkeypatch.setattr(copilot_dispatch_service, "is_dispatch_enabled", lambda: True)
    monkeypatch.setattr(
        copilot_dispatch_service.CopilotDispatchService, "dispatch", dispatch
    )
    monkeypatch.setattr(execution, "_bound_github_repo", lambda _p: "o/r")
    monkeypatch.setattr(execution, "project_github_token", lambda _p: nullcontext())
    monkeypatch.setattr(execution, "emit_task_status", emit)
    monkeypatch.setattr(execution, "spawn", lambda coro: coro.close())
    return _client(tmp_path, monkeypatch, execution), dispatch, emit


def _post(client: TestClient) -> Any:
    return client.post(
        f"{URL}/dispatch-to-copilot", json={"repo_full_name": "o/r", "issue_number": 1}
    )


@pytest.mark.parametrize("reason", PAUSES)
def test_route_refuses_a_paused_task(tmp_path, monkeypatch, reason):
    spec_dir = _spec(tmp_path)
    _pause(spec_dir, reason)
    before = (spec_dir / "task_control.json").read_bytes()
    client, dispatch, emit = _dispatch_client(tmp_path, monkeypatch)

    response = _post(client)

    assert response.status_code == 409, response.text
    dispatch.assert_not_called()
    emit.assert_not_awaited()
    assert (spec_dir / "task_control.json").read_bytes() == before


def test_route_dispatches_an_unpaused_task(tmp_path, monkeypatch):
    _spec(tmp_path)
    client, dispatch, _emit = _dispatch_client(tmp_path, monkeypatch)

    assert _post(client).status_code == 200
    dispatch.assert_called_once()


async def _run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, planner: Callable[[], object]
) -> tuple[int, Mock, MagicMock]:
    """Run delegation with ``planner()`` as the planning run."""
    spawned = Mock()

    async def plan(**kw):
        spawned()
        _planner_writes(kw)
        planner()
        return MagicMock(wait=AsyncMock(return_value=0), returncode=0)

    service = MagicMock(
        start_task_execution=plan,
        is_queued_anywhere=AsyncMock(return_value=False),
        remove_queued=AsyncMock(return_value=False),
        running_tasks={},
    )
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: service)
    _quiet(monkeypatch)
    provider = MagicMock(
        add_comment=AsyncMock(),
        assign_to_user=AsyncMock(),
        fetch_comments=AsyncMock(return_value=[]),
    )
    status = 200
    try:
        await delegation_runner.run_delegation(
            project_id="p",
            project_path=tmp_path / "repo",
            spec_id=SPEC,
            issue_number=1,
            provider=provider,
        )
    except HTTPException as exc:
        status = exc.status_code
    return status, spawned, provider


@pytest.mark.parametrize("reason", PAUSES)
async def test_delegation_stops_when_the_planner_pauses(tmp_path, monkeypatch, reason):
    spec_dir = _delegated(tmp_path)

    status, _spawned, provider = await _run(
        tmp_path, monkeypatch, lambda: _pause(spec_dir, reason)
    )

    assert status == 409
    provider.add_comment.assert_not_awaited()
    provider.assign_to_user.assert_not_awaited()


async def test_delegation_stops_on_a_question_the_monitor_has_not_recorded(
    tmp_path, monkeypatch
):
    spec_dir = _delegated(tmp_path)
    monkeypatch.setattr(question_pause, "confirm_local", lambda _d: {"id": "q"})

    task_control.write_control(spec_dir, status="in_progress")

    status, _spawned, provider = await _run(
        tmp_path, monkeypatch, lambda: _claim(spec_dir)
    )

    assert status == 409
    provider.add_comment.assert_not_awaited()
    provider.assign_to_user.assert_not_awaited()


async def test_delegation_ignores_a_stale_claim(tmp_path, monkeypatch):
    spec_dir = _delegated(tmp_path)
    _claim(spec_dir)  # left over: no open question for this attempt
    # answered: the control state is cleared, the plan file is not
    task_control.write_control(spec_dir, status="in_progress", clear_review_reason=True)

    status, _spawned, provider = await _run(tmp_path, monkeypatch, lambda: None)

    assert status == 200
    provider.assign_to_user.assert_awaited_once()


async def test_delegation_stops_when_paused_during_the_comment(tmp_path, monkeypatch):
    spec_dir = _delegated(tmp_path)

    async def pause_while_posting(*_a, **_kw):
        _pause(spec_dir, "needs_input")

    monkeypatch.setattr(
        delegation_runner,
        "_existing_enrichment_comment",
        AsyncMock(return_value=None, side_effect=pause_while_posting),
    )

    status, _spawned, provider = await _run(tmp_path, monkeypatch, lambda: None)

    assert status == 409
    provider.assign_to_user.assert_not_awaited()


@pytest.mark.parametrize("reason", PAUSES)
async def test_delegation_does_not_plan_a_paused_task(tmp_path, monkeypatch, reason):
    _pause(_delegated(tmp_path), reason)

    status, spawned, provider = await _run(tmp_path, monkeypatch, lambda: None)

    assert status == 409
    spawned.assert_not_called()
    provider.assign_to_user.assert_not_awaited()


@pytest.mark.parametrize("has_plan", [True, False])
async def test_an_approved_task_is_delegated(tmp_path, monkeypatch, has_plan):
    """Approval must leave no plan_review behind, with or without a plan file."""
    spec_dir = _delegated(tmp_path)
    if not has_plan:
        (spec_dir / "implementation_plan.json").unlink()
    _pause(spec_dir, "plan_review")
    monkeypatch.setattr("server.websockets.events.emit_task_status", AsyncMock())
    monkeypatch.setattr(plan_approval, "audit_task_action", AsyncMock())
    client = _client(tmp_path, monkeypatch, plan_approval)
    approved = client.post(f"{URL}/approve-plan", json={"auto_restart": False})
    assert approved.status_code == 200, approved.text
    assert task_control.read_control(spec_dir).get("reviewReason") is None

    status, _spawned, provider = await _run(tmp_path, monkeypatch, lambda: None)

    assert status == 200
    provider.assign_to_user.assert_awaited_once()


async def test_auto_fix_records_no_admission_for_a_paused_spec(tmp_path, monkeypatch):
    spec_id = "001-gh1-x"  # the name Auto-Fix reuses for issue 1
    _pause(_delegated(tmp_path, spec_id), "needs_input")
    upsert = Mock()
    monkeypatch.setattr(auto_fix_service, "_upsert_queue_item", upsert)
    monkeypatch.setattr(auto_fix_service, "get_queue", lambda _p: [])
    monkeypatch.setattr(
        "server.project_registry.load_projects",
        lambda: {"p": {"path": str(tmp_path / "repo"), "settings": {}}},
    )

    # A regression must fail on the assertions below, not in a real agent start.
    svc = MagicMock(claim_fixer=AsyncMock(return_value=AsyncMock()))
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: svc)

    with pytest.raises(HTTPException) as caught:
        await auto_fix_service.start_auto_fix("p", 1)

    assert caught.value.status_code == 409
    upsert.assert_not_called()


@pytest.mark.parametrize("asks_again", [False, True])
def test_an_answer_resumes_a_delegated_task(app, tmp_path, monkeypatch, asks_again):  # noqa: F811
    meta = {"enableDelegation": True, "githubIssueNumber": 1}
    for name, data in (
        ("task_metadata.json", meta),
        ("requirements.json", {"metadata": meta}),
        ("implementation_plan.json", {"phases": []}),
    ):
        (app.spec / name).write_text(json.dumps(data))
    (app.spec / "spec.md").write_text("# x\n")

    second: list[str] = []
    runs: list[str] = []

    async def plan(**_kw):
        runs.append(f"{len(runs) + 1:032x}")
        (app.spec / ".question_attempt").write_text(runs[-1])  # stamped before spawn
        if asks_again and not second:
            second.append(app.ask())  # a planner that asks writes no plan
        else:
            task = {"id": "1.1", "status": "pending"}
            plan_json = json.dumps({"phases": [{"subtasks": [task]}]})
            (app.spec / "implementation_plan.json").write_text(plan_json)
        return MagicMock(wait=AsyncMock(return_value=0), returncode=0)

    service = MagicMock(
        is_running=lambda _t: False,
        _task_queue=[],
        _store_enabled=False,
        running_tasks={},
        is_running_anywhere=AsyncMock(return_value=False),
        fixer_works=AsyncMock(return_value=False),
        is_queued_anywhere=AsyncMock(return_value=False),
        stop_stale_spec_creation=AsyncMock(),
        start_task_execution=plan,
    )
    provider = MagicMock(
        add_comment=AsyncMock(),
        assign_to_user=AsyncMock(),
        fetch_comments=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: service)
    monkeypatch.setattr(execution, "get_agent_service", lambda: service)
    monkeypatch.setattr(
        execution,
        "load_projects",
        lambda: {"p": {"path": str(tmp_path), "settings": {}}},
    )
    _quiet(monkeypatch)
    monkeypatch.setattr(auto_fix_service, "_provider_for", lambda _p: provider)
    app.start.side_effect = REAL_START

    response = app.answer(app.ask(), {"answer": "UTC"})

    assert response.status_code == 200, response.text
    app.start.assert_awaited_once()
    reason = task_control.read_control(app.spec).get("reviewReason")
    if asks_again:
        provider.assign_to_user.assert_not_awaited()
        assert reason == "needs_input"
        # The first answer was used, so the second one can restart the task.
        assert app.answer(second[0], {"answer": "UTC"}).status_code == 200
        assert len(runs) == 2
    provider.assign_to_user.assert_awaited_once()
    assert task_control.read_control(app.spec).get("reviewReason") is None


def test_an_unreadable_question_keeps_the_pause(app):  # noqa: F811
    qid = app.ask()
    (app.spec / "questions" / f"{qid}.json").write_text("{")

    with pytest.raises(HTTPException) as caught:
        delegation_runner._require_not_paused(app.spec)

    assert caught.value.status_code == 409
