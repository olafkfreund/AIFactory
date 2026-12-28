"""#2557: a hand-over counts only when the provider's answer shows the assignment."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

_ROOT = Path(__file__).parent.parent
for _p in (_ROOT / "apps" / "web-server", _ROOT / "apps" / "backend", _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import test_delegation_records_hand_over_2545 as _handover  # noqa: E402
from server.routes import tasks  # noqa: E402
from server.routes.task_models import TaskUpdate  # noqa: E402
from server.services import (  # noqa: E402
    auto_fix_service,
    copilot_dispatch_service,
    delegation_runner,
    question_answers,
    task_control,
)
from server.services.delegation_runner import delegation_issue  # noqa: E402
from agents.questions import write_question  # noqa: E402

# Shared fixtures; pytest finds them by these names.
factory, spec, _project = _handover.factory, _handover.spec, _handover._project


@pytest.mark.parametrize(
    "assign",
    [AsyncMock(return_value=False), AsyncMock(side_effect=NotImplementedError)],
    ids=["ignored", "unsupported"],
)
async def test_an_ignored_assignment_is_no_hand_over(spec, assign) -> None:
    with pytest.raises(HTTPException) as err:
        await _handover._delegate(spec, assign)

    assert err.value.status_code == 409
    assert "did not accept the assignment" in err.value.detail
    meta = json.loads((spec / "task_metadata.json").read_text())
    assert "copilot_dispatch" not in meta  # no 59-minute block
    assert "did not accept the assignment" in (spec / "task_logs.json").read_text()

    again = AsyncMock(return_value=True)  # the cause is fixed: hand over again
    await _handover._delegate(spec, again)
    again.assert_awaited_once()


async def test_an_unknown_answer_still_counts(spec) -> None:
    await _handover._delegate(spec, AsyncMock(return_value=None))

    meta = json.loads((spec / "task_metadata.json").read_text())
    assert meta["copilot_dispatch"]["dispatched_at"]


async def test_delegation_can_be_turned_off(spec) -> None:
    update = TaskUpdate(metadata={"enableDelegation": False})
    await tasks.update_task(_handover.TASK, update, {})

    project = {"settings": {"gitProvider": "github"}}
    assert delegation_issue("proj", project, spec) is None


@pytest.mark.parametrize(
    ("answer", "counts"),
    [
        ("alice\n", False),
        ("", False),
        ("Copilot\n", True),
        ("alice\ncopilot-swe-agent[bot]\n", True),
    ],
)
def test_dispatch_needs_copilot_among_the_assignees(
    monkeypatch, answer, counts
) -> None:
    seen: list[str] = []

    def run(argv, **_k):
        seen.extend(argv)
        return SimpleNamespace(returncode=0, stdout=answer, stderr="")

    monkeypatch.setattr(copilot_dispatch_service.subprocess, "run", run)
    service = copilot_dispatch_service.CopilotDispatchService()

    if counts:
        assert service.dispatch("acme/widgets", 7)["dispatched_at"]
    else:
        with pytest.raises(copilot_dispatch_service.AssignmentIgnoredError):
            service.dispatch("acme/widgets", 7)
    # Without --jq, gh prints the whole issue and no line is a login.
    assert seen[seen.index("--jq") + 1] == ".assignees[].login"


@pytest.mark.parametrize("fallback", [True, False])
async def test_dispatch_route_says_why(spec, monkeypatch, fallback) -> None:
    service, _ = _handover._service(monkeypatch)
    execution = _handover.execution
    monkeypatch.setattr(execution, "get_agent_service", lambda: service)
    monkeypatch.setattr(
        execution,
        "_resolve_task",
        lambda _t: ("proj", spec.name, spec.parents[2], spec),
    )
    monkeypatch.setattr(execution, "_bound_github_repo", lambda _p: "o/r")
    monkeypatch.setattr(execution, "_github_repo_identity", lambda r: r)
    monkeypatch.setattr(copilot_dispatch_service, "is_dispatch_enabled", lambda: True)
    ignored = copilot_dispatch_service.AssignmentIgnoredError("did not assign Copilot")
    monkeypatch.setattr(
        copilot_dispatch_service.CopilotDispatchService,
        "dispatch",
        Mock(side_effect=ignored),
    )
    request = execution.CopilotDispatchRequest(
        repo_full_name="o/r", issue_number=7, fallback_to_local=fallback
    )

    try:
        answer = await execution.dispatch_task_to_copilot(_handover.TASK, request, {})
        reason = answer["reason"]
    except HTTPException as err:
        assert err.status_code == 502
        reason = err.detail

    assert reason == "did not assign Copilot"
    assert reason in (spec / "task_logs.json").read_text()


async def test_auto_fix_takes_its_queue_item_back(spec) -> None:
    item = {"issueNumber": 7, "specId": spec.name, "status": "planning"}

    with pytest.raises(HTTPException), auto_fix_service._queued("proj", item):
        await _handover._delegate(spec, AsyncMock(return_value=False))

    assert auto_fix_service.get_queue("proj") == []


async def test_a_refusal_after_the_planner_job_is_logged_once(
    spec, monkeypatch
) -> None:
    provider = SimpleNamespace(
        fetch_comments=AsyncMock(return_value=[]),
        add_comment=AsyncMock(return_value=1),
        assign_to_user=AsyncMock(return_value=False),
    )
    monkeypatch.setattr(auto_fix_service, "_provider_for", lambda _p: provider)
    monkeypatch.setattr(delegation_runner, "_job_spec_dir", lambda _j: spec)
    task_control.record_delegation(spec, 7)

    await delegation_runner.continue_delegation(f"proj:{spec.name}")

    log = (spec / "task_logs.json").read_text()
    assert "did not accept the assignment" in log
    assert "Resume it" not in log
    assert "did not finish" not in log


async def test_a_refused_resume_is_not_retried(spec, monkeypatch) -> None:
    service, _ = _handover._service(monkeypatch)
    monkeypatch.setattr(_handover.execution, "get_agent_service", lambda: service)
    assign = AsyncMock(return_value=False)
    provider = SimpleNamespace(
        fetch_comments=AsyncMock(return_value=[]),
        add_comment=AsyncMock(return_value=1),
        assign_to_user=assign,
    )
    monkeypatch.setattr(auto_fix_service, "_provider_for", lambda _p: provider)
    task_control.write_control(spec, status="human_review", review_reason="needs_input")
    qid = write_question(
        spec, question="Which timezone?", run_id="a" * 32, asked_by_model="m"
    )["id"]
    who = question_answers.AnswerIdentity("alice", "portal", "session")
    question_answers.record_answer(spec, qid, {"answer": "UTC"}, who)

    for _tick in range(2):
        await question_answers.advance_delivery(spec, _handover.TASK, qid)

    assign.assert_awaited_once()
    assert question_answers.read_record(spec, qid)["delivery"] == "launched"
    assert task_control.read_control(spec)["status"] == "backlog"
