"""#2589: a ticked "delegate" box starts no local run when nothing can be handed over."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

_ROOT = Path(__file__).parent.parent
for _p in (_ROOT / "apps" / "web-server", _ROOT / "apps" / "backend", _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import test_auto_fix_round_limit as _rounds  # noqa: E402
import test_delegation_records_hand_over_2545 as _handover  # noqa: E402
from agents.questions import write_question  # noqa: E402
from server import project_registry  # noqa: E402
from server.routes import execution, from_issue, plan_approval, tasks  # noqa: E402
from server.routes.task_models import TaskUpdate  # noqa: E402
from server.services import (  # noqa: E402
    auto_fix_service,
    delegation_runner,
    question_answers,
    task_control,
)

# Shared fixtures; pytest finds them by these names.
factory, spec, _project = _handover.factory, _handover.spec, _handover._project
board = _rounds.board

TASK = _handover.TASK
ACCESS: dict[str, str] = {"role": "member"}
NO_ISSUE = "no issue is linked"
NO_AGENT = "has no coding agent"
HOW = "metadata.enableDelegation to false with PUT /api/tasks/{task_id}"


class _Ended:
    pid = 1
    returncode = 0
    stopped_by_user = False

    async def wait(self) -> int:
        return 0


def _tick(spec_dir: Path, **extra: Any) -> None:
    """The wizard's box, ticked, as it saves it: no issue."""
    meta = {"enableDelegation": True, **extra}
    (spec_dir / "task_metadata.json").write_text(json.dumps(meta))


def _files(spec_dir: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(spec_dir)): p.read_bytes()
        for p in spec_dir.rglob("*")
        if p.is_file() and p.suffix != ".lock"
    }


def _service(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, list[str]]:
    service, spawned = _handover._service(monkeypatch)
    monkeypatch.setattr(execution, "audit_task_action", AsyncMock(), raising=False)
    return service, spawned


async def _refused(call: Any, reason: str) -> None:
    with pytest.raises(HTTPException) as err:
        await call
    assert err.value.status_code == 409
    assert reason in err.value.detail
    assert HOW in err.value.detail


def _provider(provider: str) -> None:
    registry = project_registry.load_projects()
    registry["proj"]["settings"] = {"gitProvider": provider}


@pytest.mark.parametrize("planned", [True, False], ids=["planned", "new"])
@pytest.mark.parametrize(
    ("provider", "extra", "reason"),
    [
        ("github", {}, NO_ISSUE),
        ("azure_devops", {"githubIssueNumber": 7}, NO_AGENT),
    ],
    ids=["no-issue", "no-agent"],
)
async def test_start_refuses_before_any_write(  # noqa: PLR0913
    spec: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    extra: dict[str, Any],
    reason: str,
    planned: bool,
) -> None:
    _, spawned = _service(monkeypatch)
    _provider(provider)
    _tick(spec, **extra)
    if not planned:
        (spec / "implementation_plan.json").unlink()
        (spec / "requirements.json").write_text('{"task_description": "x"}')
    before = _files(spec)

    await _refused(_handover._start(), reason)

    assert spawned == []
    assert _files(spec) == before


async def test_approve_refuses_before_any_write(
    spec: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, spawned = _service(monkeypatch)
    registry = project_registry.load_projects()
    monkeypatch.setattr(plan_approval, "load_projects", lambda: registry)
    _tick(spec)
    (spec / "spec.md").write_text("# x\n")
    task_control.write_control(spec, status="human_review", review_reason="plan_review")
    before = _files(spec)

    await _refused(
        plan_approval.approve_plan(
            TASK, plan_approval.ApprovePlanRequest.model_validate({}), ACCESS
        ),
        NO_ISSUE,
    )

    assert spawned == []
    assert _files(spec) == before


async def test_recover_refuses_before_any_write(
    spec: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, spawned = _service(monkeypatch)
    _tick(spec)
    before = _files(spec)

    request = execution.RecoverTaskRequest.model_validate(
        {"autoRestart": True, "targetStatus": "backlog"}
    )
    await _refused(execution.recover_task(TASK, request, ACCESS), NO_ISSUE)

    assert spawned == []
    assert _files(spec) == before


async def test_unticked_by_put_starts_locally(
    spec: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, spawned = _service(monkeypatch)
    _tick(spec)
    update = TaskUpdate.model_validate({"metadata": {"enableDelegation": False}})
    await tasks.update_task(TASK, update, {})

    await _handover._start()

    assert spawned == [TASK]


async def test_declined_delegation_is_built_locally(
    spec: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, spawned = _service(monkeypatch)
    _tick(spec)
    item = {"issueNumber": 7, "specId": spec.name, "status": "declined"}
    monkeypatch.setattr(auto_fix_service, "get_queue", lambda _p: [item])

    await _handover._start()

    assert spawned == [TASK]


def _log(spec_dir: Path) -> str:
    """The log of a task that has ended: the board shows an open phase as running."""
    text = (spec_dir / "task_logs.json").read_text()
    phases = json.loads(text)["phases"].values()
    assert "active" not in [phase["status"] for phase in phases]
    return text


async def _spec_creation_ends(
    spec_dir: Path, monkeypatch: pytest.MonkeyPatch, cmd: list[str] | None
) -> AsyncMock:
    service, _ = _service(monkeypatch)
    _tick(spec_dir)
    (spec_dir / "spec.md").write_text("# x\n")
    task_control.write_control(spec_dir, status="in_progress")
    service._spec_dirs[TASK] = spec_dir
    build = AsyncMock()
    monkeypatch.setattr(service, "start_task_execution", build)
    monkeypatch.setattr(service, "_emit_progress", AsyncMock())

    await service._monitor_process(TASK, _Ended(), spec_dir.parents[2], None, cmd, None)
    return build


async def test_spec_creation_end_builds_nothing(
    spec: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    build = await _spec_creation_ends(spec, monkeypatch, None)

    build.assert_not_awaited()
    assert NO_ISSUE in _log(spec)
    assert task_control.read_control(spec)["status"] == "backlog"


async def test_chained_build_is_not_parked(
    spec: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ticked after a spec_runner that builds by itself: the build is done."""
    await _spec_creation_ends(spec, monkeypatch, ["spec_runner.py"])

    log = (spec / "task_logs.json").read_text()  # a real build has closed its phases
    assert "the task is built here, not delegated" in log
    assert NO_ISSUE not in log
    assert task_control.read_control(spec)["status"] != "backlog"


async def test_planning_job_end_parks_once(
    spec: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tick(spec)
    task_control.write_control(spec, status="in_progress")
    task_control.record_delegation(spec, 7)
    provider = MagicMock()
    monkeypatch.setattr(auto_fix_service, "_provider_for", lambda _p: provider)
    monkeypatch.setattr(delegation_runner, "_job_spec_dir", lambda _j: spec)

    for _again in range(2):
        await delegation_runner.continue_delegation(TASK)

    assert _log(spec).count(NO_ISSUE) == 1
    assert "did not finish" not in _log(spec)
    assert task_control.read_control(spec)["status"] == "backlog"
    assert provider.mock_calls == []


async def test_answer_resume_is_not_retried(
    spec: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, spawned = _service(monkeypatch)
    _tick(spec)
    task_control.write_control(spec, status="human_review", review_reason="needs_input")
    qid = write_question(
        spec, question="Which timezone?", run_id="a" * 32, asked_by_model="m"
    )["id"]
    who = question_answers.AnswerIdentity("alice", "portal", "session")
    question_answers.record_answer(spec, qid, {"answer": "UTC"}, who)
    start = AsyncMock(wraps=execution.start_task)
    monkeypatch.setattr(execution, "start_task", start)

    for _again in range(2):
        await question_answers.advance_delivery(spec, TASK, qid)

    start.assert_awaited_once()
    assert spawned == []
    assert _log(spec).count(NO_ISSUE) == 1
    assert question_answers.read_record(spec, qid)["delivery"] == "launched"
    assert task_control.read_control(spec)["status"] == "backlog"


def test_linked_and_unticked_are_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(auto_fix_service, "get_queue", lambda _p: [])
    project: dict[str, Any] = {"settings": {}}
    _tick(tmp_path, githubIssueNumber="7")
    assert delegation_runner.delegation_issue("proj", project, tmp_path) == 7
    (tmp_path / "task_metadata.json").write_text("{}")
    assert delegation_runner.delegation_issue("proj", project, tmp_path) is None


async def test_recover_without_restart_is_not_refused(
    spec: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, spawned = _service(monkeypatch)
    _tick(spec)

    request = execution.RecoverTaskRequest.model_validate(
        {"autoRestart": False, "targetStatus": "backlog"}
    )
    await execution.recover_task(TASK, request, ACCESS)

    assert spawned == []


async def test_spawn_refuses_and_releases_the_claim(
    spec: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The box is ticked between Start's check and the spawn."""
    service, _ = _service(monkeypatch)
    _tick(spec)
    held = MagicMock(release=AsyncMock(), followed=False)
    monkeypatch.setattr(service, "claim_fixer", AsyncMock(return_value=held))

    await _refused(
        service.start_spec_creation(TASK, spec.parents[2], "t", "d"), NO_ISSUE
    )

    held.release.assert_awaited_once()
    assert TASK not in service._spec_claims


async def test_auto_fix_refuses_a_ticked_spec_without_an_agent(
    board: tuple[Any, list[str], Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One refused issue: said on its queue item, no retry, the others start."""
    service, started, _ = board
    registry = project_registry.load_projects()
    registry["p1"]["settings"]["gitProvider"] = "azure_devops"
    write = service._write_spec_dir
    ticked: list[str] = []

    def write_ticked(*args: Any, **kwargs: Any) -> str:
        spec_id = str(write(*args, **kwargs))
        if args[1]["number"] == 1:
            _tick(tmp_path / ".aifactory" / "specs" / spec_id)
            ticked.append(spec_id)
        return spec_id

    monkeypatch.setattr(service, "_write_spec_dir", write_ticked)

    first = await service.check_new_and_start_all("p1")
    second = await service.check_new_and_start_all("p1")

    assert started == ["wi2", "wi3", "wi4", "wi5"]  # the ADO marker
    assert [e["issueNumber"] for e in first["errors"]] == [1]
    assert second["errors"] == []
    (item,) = [q for q in service.get_queue("p1") if q["issueNumber"] == 1]
    assert item["status"] == "failed"
    assert NO_AGENT in item["error"]
    assert HOW in item["error"]
    requirements = tmp_path / ".aifactory" / "specs" / ticked[0] / "requirements.json"
    assert not json.loads(requirements.read_text()).get("startFailed")


@pytest.mark.usefixtures("factory")
@pytest.mark.parametrize("card", [False, True], ids=["retried", "adopted-card"])
async def test_from_issue_refuses_a_ticked_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, card: bool
) -> None:
    monkeypatch.setattr(from_issue, "_resolve_project_path", lambda _pid: tmp_path)
    monkeypatch.setattr(from_issue, "_check_declared_repo", lambda _i, _p, r: r)
    monkeypatch.setattr(project_registry, "load_projects", dict)
    _, spawned = _handover._service(monkeypatch)
    spec_dir = tmp_path / ".aifactory" / "specs" / "001-lost-start"
    spec_dir.mkdir(parents=True)
    requirements: dict[str, Any] = {
        "source": "rfc0011-intake",
        "provenance": {"issue_number": 7},
    }
    if card:
        requirements = {
            "source": "github",
            "githubIssue": {"number": 7},
            "title": "Lost start",
            "description": "x",
        }
    (spec_dir / "requirements.json").write_text(json.dumps(requirements))
    _tick(spec_dir)
    request = from_issue.FromIssueRequest.model_validate(
        {
            "project_id": "proj",
            "payload": {"number": 7, "title": "Lost start", "labels": ["factory:low"]},
        }
    )

    for _delivery in range(2):  # a redelivery is refused too, never deduplicated
        await _refused(from_issue.create_from_issue(request), NO_ISSUE)

    assert spawned == []
