"""An unanswered question goes on with the coder's own suggestion (#2631)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from agents.questions import (
    ASKED_AT_FORMAT,
    create_question,
    update_question,
    write_question,
)
from fastapi import HTTPException
from pfactory.tfactory_client import _answered_questions
from server.routes import execution, questions
from server.routes.task_service import sync_worktree_to_main_spec
from server.services import (
    inbox_service,
    question_answers,
    question_checker,
    task_control,
)
from server.services.agent_worktree_sync import WorktreeSyncMixin

NOW = datetime(2026, 12, 31, tzinfo=UTC)
TASK_ID = "p:001-task"
RUN = "a" * 32
PERSON = question_answers.AnswerIdentity("person", "portal", "session")


@pytest.fixture
def spec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / ".aifactory" / "specs" / "001-task"
    path.mkdir(parents=True)
    (path / ".question_attempt").write_text(RUN)
    (path / "implementation_plan.json").write_text("{}")
    task_control.write_control(path, status="human_review", review_reason="needs_input")
    monkeypatch.setattr(
        question_checker, "load_projects", lambda: {"p": {"path": str(tmp_path)}}
    )
    return path


@pytest.fixture
def start(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    spy = AsyncMock(return_value={"success": True, "message": "Task execution started"})
    monkeypatch.setattr(question_answers, "_start", spy)
    return spy


def _ask(spec: Path, *, status: str = "open", **fields: Any) -> str:
    values: dict[str, Any] = {"choices": ["Fix it", "Skip"], "default": "Fix it"}
    values.update({"run_id": RUN, **fields})
    record = write_question(spec, question="Fix it?", asked_by_model="test", **values)
    asked = (NOW - timedelta(hours=1)).strftime(ASKED_AT_FORMAT)
    qid = str(record["id"])
    update_question(
        spec,
        qid,
        expected_status="open",
        changes={"asked_at": asked, "status": status},
    )
    return qid


async def _tick(times: int = 1) -> None:
    checker = question_checker.QuestionChecker()
    for _ in range(times):
        await checker.tick(now=NOW)


@pytest.mark.parametrize("status", ["open", "expired"])
async def test_the_build_goes_on_with_the_suggestion(
    spec: Path, start: AsyncMock, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    notice = Mock()
    monkeypatch.setattr(question_checker, "_notify_expired", notice)
    qid = _ask(spec, status=status)
    await _tick(2)

    record = question_answers.read_record(spec, qid)
    assert (record["answer"], record["status"]) == ("Fix it", "answered")
    assert (record["answered_by"], record["channel"]) == ("timeout", "timeout")
    assert record["delivery"] == "launched"
    start.assert_awaited_once()
    notice.assert_not_called()
    text = inbox_service.list_messages(spec)[0]["text"]
    assert "Nobody answered in time" in text and "Fix it" in text
    assert "reviewReason" not in task_control.read_control(spec)


@pytest.mark.parametrize(
    "fields",
    [
        {"needs_approval": True},
        {"default": None},
        {"default": " "},
        {"default": "Something else"},
        {"run_id": "b" * 32},
    ],
    ids=["permission", "none", "blank", "not a choice", "an earlier run"],
)
async def test_these_questions_wait_for_a_person(
    spec: Path, start: AsyncMock, fields: dict[str, Any]
) -> None:
    qid = _ask(spec, **fields)
    await _tick(2)
    record = question_answers.read_record(spec, qid)
    assert record["status"] == "expired" and "answer" not in record
    start.assert_not_awaited()


async def test_a_permission_question_holds_the_answered_one(
    spec: Path, start: AsyncMock
) -> None:
    _ask(spec)
    _ask(spec, needs_approval=True)
    await _tick(2)
    start.assert_not_awaited()


def _archive(spec: Path) -> None:
    (spec / "implementation_plan.json").write_text('{"archivedAt": "2026-12-30"}')


def _move(spec: Path) -> None:
    task_control.write_control(spec, status="done", clear_review_reason=True)


def _status_only(spec: Path) -> None:
    task_control.write_control(spec, status="done")


def _hold(spec: Path) -> None:
    (spec / "spec.md").write_text("spec")
    (spec / "injection_scan.json").write_text(
        json.dumps({"verdict": "flagged", "mode": "on"})
    )


def _stop(spec: Path) -> None:
    assert question_answers.stop_waiting(spec)


ENDED = pytest.mark.parametrize("end", [_archive, _move, _status_only, _hold, _stop])


@ENDED
async def test_an_ended_task_gets_no_answer(
    spec: Path, start: AsyncMock, end: Any
) -> None:
    qid = _ask(spec)
    end(spec)
    await _tick(2)
    assert question_answers.read_record(spec, qid)["status"] == "expired"
    start.assert_not_awaited()


@ENDED
async def test_a_task_ended_after_the_answer_does_not_start(
    spec: Path, start: AsyncMock, end: Any
) -> None:
    qid = _ask(spec)
    await _tick()
    assert question_answers.read_record(spec, qid)["status"] == "answered"
    end(spec)
    await _tick(2)
    start.assert_not_awaited()


async def test_a_persons_answer_starts_as_before(spec: Path, start: AsyncMock) -> None:
    qid = _ask(spec)
    question_answers.record_answer(spec, qid, {"answer": "Skip"}, PERSON)
    await _tick()
    assert question_answers.read_record(spec, qid)["answer"] == "Skip"
    start.assert_awaited_once()


async def test_stop_ends_the_wait_and_only_a_wait(
    spec: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    idle = SimpleNamespace(
        is_queued_anywhere=AsyncMock(return_value=False),
        is_running_anywhere=AsyncMock(return_value=False),
    )
    monkeypatch.setattr(execution, "get_agent_service", lambda: idle)
    monkeypatch.setattr(
        questions, "_resolve_task", lambda _id: ("p", {}, spec.parents[2], spec)
    )
    monkeypatch.setattr(execution, "emit_task_status", AsyncMock())
    monkeypatch.setattr(execution, "audit_task_action", AsyncMock())
    _ask(spec)
    assert (await execution.stop_task(TASK_ID, {}))["success"] is True
    control = task_control.read_control(spec)
    assert control["status"] == "backlog" and "reviewReason" not in control
    with pytest.raises(HTTPException) as refused:
        await execution.stop_task(TASK_ID, {})
    assert refused.value.status_code == 404


def test_stop_leaves_an_answer_that_restarts_the_task(spec: Path) -> None:
    qid = _ask(spec, status="answered")
    update_question(
        spec,
        qid,
        expected_status="answered",
        changes={
            "delivery": "inboxed",
            "_launch_claimed_at": 1.0,
        },
    )
    assert question_answers.stop_waiting(spec) is False
    assert task_control.read_control(spec)["reviewReason"] == "needs_input"


def test_stop_leaves_a_permission_question_answerable(spec: Path) -> None:
    _ask(spec, needs_approval=True)
    assert question_answers.stop_waiting(spec) is False
    assert task_control.read_control(spec)["reviewReason"] == "needs_input"


def test_stop_leaves_a_finished_task_finished(spec: Path) -> None:
    _ask(spec)
    _status_only(spec)
    assert question_answers.stop_waiting(spec) is False
    assert task_control.read_control(spec)["status"] == "done"


async def test_stop_does_not_follow_a_link_to_another_project(
    spec: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "other"
    link = other / ".aifactory" / "specs" / "001-task"
    link.parent.mkdir(parents=True)
    link.symlink_to(spec, target_is_directory=True)
    monkeypatch.setattr(questions, "_resolve_task", lambda _id: ("p", {}, other, link))
    idle = SimpleNamespace(
        is_queued_anywhere=AsyncMock(return_value=False),
        is_running_anywhere=AsyncMock(return_value=False),
    )
    monkeypatch.setattr(execution, "get_agent_service", lambda: idle)
    _ask(spec)
    with pytest.raises(HTTPException):
        await execution.stop_task(TASK_ID, {})
    assert task_control.read_control(spec)["reviewReason"] == "needs_input"


async def test_a_later_run_does_not_get_an_old_suggestion(
    spec: Path, start: AsyncMock
) -> None:
    old = _ask(spec)
    await _tick()
    _stop(spec)
    later = "b" * 32
    (spec / ".question_attempt").write_text(later)
    task_control.write_control(spec, status="human_review", review_reason="needs_input")
    new = _ask(spec, run_id=later)
    question_answers.record_answer(spec, new, {"answer": "Skip"}, PERSON)
    await _tick(2)
    texts = [message["text"] for message in inbox_service.list_messages(spec)]
    assert len(texts) == 1 and f"Question {new}" in texts[0]
    assert question_answers.read_record(spec, old)["delivery"] == "launched"
    start.assert_awaited_once()


async def test_tfactory_is_told_who_answered(spec: Path) -> None:
    by_person = _ask(spec)
    _ask(spec)
    question_answers.record_answer(spec, by_person, {"answer": "Skip"}, PERSON)
    task_control.write_control(spec, status="human_review", review_reason="needs_input")
    for record in list(question_answers.list_records(spec)):
        question_answers.expire_open(spec, record["id"], NOW)
    text = _answered_questions(spec)
    assert "\nA: Skip" in text
    assert "\nA (nobody answered in time, the coder's own suggestion): Fix it" in text


async def test_a_worktree_sync_never_puts_an_open_record_over_an_answer(
    spec: Path,
) -> None:
    """The next run reads answers from these records (#2624)."""
    qid = _ask(spec)
    source = spec / "questions" / f"{qid}.json"
    stale = json.loads(source.read_text())
    worktree = spec.parents[1] / "worktrees/tasks/001-task/.aifactory/specs/001-task"
    (worktree / "questions").mkdir(parents=True)
    (worktree / "questions" / f"{qid}.json").write_text(source.read_text())
    (worktree / "implementation_plan.json").write_text(
        '{"phases": [{"subtasks": [{"id": "1", "status": "completed"}]}]}'
    )
    question_answers.record_answer(spec, qid, {"answer": "Skip"}, PERSON)
    answered = source.read_bytes()
    project = spec.parents[2]

    await WorktreeSyncMixin()._sync_worktree_files(project, "001-task")
    sync_worktree_to_main_spec(project, "001-task")
    # The packed Job sends its open records back through this one function.
    assert create_question(spec, stale) is False

    assert source.read_bytes() == answered
