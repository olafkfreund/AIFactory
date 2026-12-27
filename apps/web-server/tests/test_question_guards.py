"""Question pauses protect the existing task mutation routes."""

import json
import subprocess
from collections.abc import AsyncIterator
from contextlib import nullcontext
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient, Response
from review.state import ReviewState
from server.routes import (
    execution,
    plan_approval,
    project_authz,
    projects,
    task_service,
    tasks,
)
from server.services import (
    agent_kubejob,
    agent_service,
    audit_service,
    copilot_dispatch_service,
    task_control,
)
from server.services.agent_task_models import QueuedTask
from server.services.build_backend import GatedTaskRefusedError
from server.services.job_state_store import SpawnArgs
from server.services.question_guards import APPROVAL_PENDING, approval_blocked

TASK = "project:042-export-csv"
URL = f"/api/tasks/{TASK}"
CONTRACT = Path(__file__).resolve().parents[3] / "tests/fixtures/questions_api.json"


@pytest.fixture
def spec_dir(tmp_path: Path) -> Path:
    spec = tmp_path / ".aifactory" / "specs" / TASK.split(":")[1]
    (spec / "questions").mkdir(parents=True)
    (spec / "spec.md").write_text("# Export CSV", encoding="utf-8")
    (spec / "implementation_plan.json").write_text(
        '{"status":"human_review","phases":[]}', encoding="utf-8"
    )
    return spec


@pytest.fixture
def build_start(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    start = AsyncMock(return_value=SimpleNamespace(pid=1))
    service = SimpleNamespace(
        is_queued_anywhere=AsyncMock(return_value=False),
        is_running_anywhere=AsyncMock(return_value=False),
        fixer_works=AsyncMock(return_value=False),
        claim_fixer=AsyncMock(
            return_value=MagicMock(followed=False, release=AsyncMock())
        ),
        start_task_execution=start,
    )
    monkeypatch.setattr(execution, "get_agent_service", lambda: service)
    monkeypatch.setattr(execution, "emit_task_status", AsyncMock())
    return start


@pytest.fixture
async def client(
    spec_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    registry = {"project": {"path": str(spec_dir.parents[2])}}
    for module in (execution, tasks, task_service, projects, plan_approval):
        monkeypatch.setattr(module, "load_projects", lambda: registry)
    monkeypatch.setattr(audit_service, "audit_task_action", AsyncMock())
    monkeypatch.setattr(execution, "audit_task_action", AsyncMock())
    monkeypatch.setattr(plan_approval, "audit_task_action", AsyncMock())
    monkeypatch.setattr("server.websockets.events.emit_task_status", AsyncMock())
    monkeypatch.setattr(execution, "correction_kubejob_enabled", lambda: False)
    monkeypatch.setattr(execution, "inpod_agent_refusal", lambda: None)
    monkeypatch.setattr(
        execution,
        "get_settings",
        lambda: SimpleNamespace(REQUIRE_CORRECTION_TRIAGE=False),
    )
    app = FastAPI()
    app.include_router(execution.router, prefix="/api/tasks")
    app.include_router(tasks.router, prefix="/api/tasks")
    app.include_router(projects.router, prefix="/api/projects")
    for route in app.routes:
        if isinstance(route, APIRoute):
            for dep in route.dependant.dependencies:
                if isinstance(dep.call, project_authz.ProjectAccessChecker):
                    app.dependency_overrides[dep.call] = lambda: {}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as test_client:
        yield test_client


def _question(
    spec_dir: Path, status: str, *, approval: bool = True, number: int = 1
) -> Path:
    qid = f"q-{number:012x}"
    path = spec_dir / "questions" / f"{qid}.json"
    path.write_text(
        json.dumps({"id": qid, "status": status, "needs_approval": approval}),
        encoding="utf-8",
    )
    return path


def _assert_approval_pending(response: Response) -> None:
    error = json.loads(CONTRACT.read_text(encoding="utf-8"))["errors"][
        "approval_pending"
    ]
    assert response.status_code == error["status"]
    assert response.json() == error["body"]


@pytest.mark.parametrize("route", ["start", "recover"])
@pytest.mark.parametrize("question_status", ["open", "expired", "rejected", "corrupt"])
async def test_build_routes_hold_pending_approval(
    client: AsyncClient, spec_dir: Path, route: str, question_status: str
) -> None:
    question = _question(spec_dir, question_status)
    if question_status == "corrupt":
        question.write_text("{", encoding="utf-8")
    before = {file: file.read_bytes() for file in spec_dir.rglob("*") if file.is_file()}

    _assert_approval_pending(await client.post(f"{URL}/{route}", json={}))

    assert {
        file: file.read_bytes() for file in spec_dir.rglob("*") if file.is_file()
    } == before


@pytest.mark.parametrize("auto_restart", [True, False])
@pytest.mark.parametrize("question_status", ["open", "expired", "rejected"])
async def test_approve_plan_holds_pending_approval(
    client: AsyncClient,
    spec_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    auto_restart: bool,
    question_status: str,
) -> None:
    _question(spec_dir, question_status)
    task_control.write_control(
        spec_dir, status="human_review", review_reason="plan_review"
    )
    stop = AsyncMock()
    start = AsyncMock()
    service = SimpleNamespace(
        is_queued_anywhere=AsyncMock(return_value=False),
        stop_stale_spec_creation=stop,
        is_running_anywhere=AsyncMock(return_value=False),
        fixer_works=AsyncMock(return_value=False),
        claim_fixer=AsyncMock(
            return_value=MagicMock(followed=False, release=AsyncMock())
        ),
        start_task_execution=start,
    )
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: service)
    before = {file: file.read_bytes() for file in spec_dir.rglob("*") if file.is_file()}
    body = {"auto_restart": auto_restart}

    _assert_approval_pending(await client.post(f"{URL}/approve-plan", json=body))
    # The stdio proxy also calls the handler directly.
    with pytest.raises(HTTPException) as refused:
        await plan_approval.approve_plan(
            TASK, plan_approval.ApprovePlanRequest(**body), {}
        )
    assert refused.value.status_code == 409
    assert refused.value.detail == APPROVAL_PENDING

    assert "planApproved" not in task_control.read_control(spec_dir)
    assert not ReviewState.load(spec_dir).approved
    stop.assert_not_awaited()
    start.assert_not_awaited()
    assert {
        file: file.read_bytes() for file in spec_dir.rglob("*") if file.is_file()
    } == before


@pytest.mark.parametrize("reason", ["needs_input", "injection_scan"])
async def test_approve_plan_refuses_other_review_reasons(
    client: AsyncClient, spec_dir: Path, reason: str
) -> None:
    task_control.write_control(spec_dir, status="human_review", review_reason=reason)
    response = await client.post(f"{URL}/approve-plan", json={"auto_restart": False})
    assert response.status_code == 409
    assert response.json() == {"detail": "task is not awaiting plan review"}
    assert "planApproved" not in task_control.read_control(spec_dir)
    assert not ReviewState.load(spec_dir).approved


async def test_approve_plan_rechecks_after_restart_preflight(
    client: AsyncClient, spec_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def publish_question(_task_id: str) -> bool:
        _question(spec_dir, "open")
        return False

    start = AsyncMock()
    service = SimpleNamespace(
        is_queued_anywhere=AsyncMock(return_value=False),
        stop_stale_spec_creation=AsyncMock(),
        is_running_anywhere=publish_question,
        fixer_works=AsyncMock(return_value=False),
        claim_fixer=AsyncMock(
            return_value=MagicMock(followed=False, release=AsyncMock())
        ),
        start_task_execution=start,
    )
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: service)

    _assert_approval_pending(await client.post(f"{URL}/approve-plan", json={}))
    assert "planApproved" not in task_control.read_control(spec_dir)
    assert not ReviewState.load(spec_dir).approved
    start.assert_not_awaited()


@pytest.mark.parametrize("durable", [False, True])
async def test_admission_refuses_pending_approval(
    spec_dir: Path, monkeypatch: pytest.MonkeyPatch, durable: bool
) -> None:
    _question(spec_dir, "open")
    service = agent_service.AgentService()
    spawn = AsyncMock()
    admit = AsyncMock()
    monkeypatch.setattr(service, "_store_enabled", durable)
    monkeypatch.setattr(service, "_start_build_unit", spawn)
    monkeypatch.setattr(service, "_start_task_execution_durable", admit)

    with pytest.raises(GatedTaskRefusedError, match=APPROVAL_PENDING):
        await service.start_task_execution(TASK, spec_dir.parents[2], spec_dir.name)

    spawn.assert_not_awaited()
    admit.assert_not_awaited()
    assert not service.is_queued(TASK)


@pytest.mark.parametrize("question_status", [None, "open", "expired", "rejected"])
async def test_copilot_dispatch_requires_approval_clear(
    client: AsyncClient,
    spec_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    question_status: str | None,
) -> None:
    dispatch = Mock(return_value={"agent_handle": "copilot", "dispatched_at": "now"})
    monkeypatch.setattr(copilot_dispatch_service, "is_dispatch_enabled", lambda: True)
    monkeypatch.setattr(
        copilot_dispatch_service.CopilotDispatchService, "dispatch", dispatch
    )
    monkeypatch.setattr(execution, "_bound_github_repo", lambda _project: "owner/repo")
    monkeypatch.setattr(execution, "project_github_token", lambda _path: nullcontext())
    monkeypatch.setattr(execution, "emit_task_status", AsyncMock())
    monkeypatch.setattr(execution, "spawn", lambda coro: coro.close())
    if question_status is not None:
        _question(spec_dir, question_status)

    response = await client.post(
        f"{URL}/dispatch-to-copilot",
        json={"repo_full_name": "owner/repo", "issue_number": 42},
    )

    if question_status is None:
        assert response.status_code == 200
        assert response.json()["dispatched"] is True
        dispatch.assert_called_once_with("owner/repo", 42)
    else:
        _assert_approval_pending(response)
        dispatch.assert_not_called()
        assert not (spec_dir / "task_metadata.json").exists()


@pytest.mark.parametrize("durable", [False, True])
async def test_drain_skips_pending_approval_and_promotes_next(
    spec_dir: Path, monkeypatch: pytest.MonkeyPatch, durable: bool
) -> None:
    project_path = spec_dir.parents[2]
    next_task = "project:043-next"
    _question(spec_dir, "open")
    task_control.write_control(
        spec_dir, status="human_review", review_reason="needs_input"
    )
    service = agent_service.AgentService()
    spawn = AsyncMock()
    dispatch = AsyncMock()
    monkeypatch.setattr(service, "_store_enabled", durable)
    monkeypatch.setattr(service, "_kubejob_backend_enabled", lambda: durable)
    monkeypatch.setattr(service, "_concurrency_cap", lambda: 1)
    monkeypatch.setattr(service, "_spawn_task_execution", spawn)
    monkeypatch.setattr(service, "_dispatch_build_job", dispatch)
    monkeypatch.setattr(agent_kubejob, "backend_config_error", lambda _enabled: None)
    monkeypatch.setattr(agent_kubejob, "inpod_agent_refusal", lambda: None)

    blocked = SpawnArgs(project_path=str(project_path), spec_id=spec_dir.name)
    ready = SpawnArgs(project_path=str(project_path), spec_id="043-next")
    store = SimpleNamespace(
        drain=AsyncMock(return_value=[(TASK, blocked), (next_task, ready)]),
        mark_terminal=AsyncMock(),
    )
    if durable:
        monkeypatch.setattr(service, "_store", lambda: store)
    else:
        for task_id, args in ((TASK, blocked), (next_task, ready)):
            service._task_queue.append(
                QueuedTask(
                    task_id=task_id, **{**asdict(args), "project_path": project_path}
                )
            )

    await service._drain_queue()

    if durable:
        store.mark_terminal.assert_awaited_once_with(
            TASK, "failed", error="spawn failed on dequeue"
        )
        dispatch.assert_awaited_once()
        assert dispatch.await_args_list[0].kwargs["task_id"] == next_task
        spawn.assert_not_awaited()
    else:
        assert service.get_queued_tasks() == []
        spawn.assert_awaited_once()
        assert spawn.await_args_list[0].kwargs["task_id"] == next_task
        dispatch.assert_not_awaited()
    assert not service.is_running(TASK)
    assert task_control.read_control(spec_dir)["status"] == "human_review"


async def test_start_still_launches_with_only_factual_questions(
    client: AsyncClient, spec_dir: Path, build_start: AsyncMock
) -> None:
    _question(spec_dir, "open", approval=False)
    task_control.write_control(
        spec_dir, status="human_review", review_reason="needs_input"
    )

    assert (await client.post(f"{URL}/start", json={})).status_code == 200
    build_start.assert_awaited_once()


async def test_start_ignores_migrated_rejection(
    client: AsyncClient, spec_dir: Path, build_start: AsyncMock
) -> None:
    (spec_dir / "implementation_plan.json").write_text(
        '{"status":"human_review","phases":[],"reviewReason":"approval_rejected"}',
        encoding="utf-8",
    )
    assert (await client.post(f"{URL}/start", json={})).status_code == 200
    build_start.assert_awaited_once()


async def test_start_holds_persisted_rejection_without_question(
    client: AsyncClient, spec_dir: Path
) -> None:
    task_control.write_control(
        spec_dir, status="human_review", review_reason="approval_rejected"
    )
    _assert_approval_pending(await client.post(f"{URL}/start", json={}))


async def test_retry_closes_rejections_before_fixer(
    client: AsyncClient,
    spec_dir: Path,
    build_start: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rejected = [_question(spec_dir, "rejected", number=number) for number in (1, 2)]
    task_control.write_control(
        spec_dir, status="human_review", review_reason="approval_rejected"
    )
    review = spec_dir / "review_state.json"
    review.write_text(
        '{"reason":"approval_rejected","qid":"q-000000000001","approved":false}',
        encoding="utf-8",
    )

    async def fix(directory: Path) -> dict[str, bool]:
        assert directory == spec_dir
        assert not approval_blocked(directory)
        for question in rejected:
            record = json.loads(question.read_text(encoding="utf-8"))
            assert record["status"] == "rejected"
            assert record["closed_at"].endswith("Z")
            assert datetime.fromisoformat(record["closed_at"]).tzinfo == UTC
        assert "reviewReason" not in task_control.read_control(spec_dir)
        assert json.loads(review.read_text(encoding="utf-8")) == {"approved": False}
        return {"scheduled": True}

    monkeypatch.setattr(execution, "_default_fixer", fix)
    _task_repo(spec_dir)  # #2535: the fixer needs the task's worktree
    body = {"fix_request_md": "Keep the legacy table and update the export."}
    preview = await client.post(
        f"{URL}/apply-correction", json={**body, "confirm": False}
    )
    assert preview.status_code == 200
    assert not preview.json()["started"]
    assert not (spec_dir / "QA_FIX_REQUEST.md").exists()
    assert all(
        "closed_at" not in question.read_text(encoding="utf-8") for question in rejected
    )
    _assert_approval_pending(await client.post(f"{URL}/start", json={}))

    retry = await client.post(f"{URL}/apply-correction", json={**body, "confirm": True})
    assert retry.status_code == 200
    assert retry.json()["scheduled"] is True
    assert (await client.post(f"{URL}/start", json={})).status_code == 200
    build_start.assert_awaited_once()


@pytest.mark.parametrize("status", ["open", "expired"])
async def test_retry_cannot_bypass_pending_approval(
    client: AsyncClient, spec_dir: Path, status: str
) -> None:
    rejected = _question(spec_dir, "rejected")
    _question(spec_dir, status, number=2)
    task_control.write_control(spec_dir, review_reason="approval_rejected")

    _assert_approval_pending(
        await client.post(
            f"{URL}/apply-correction",
            json={"fix_request_md": "Use an alternative", "confirm": True},
        )
    )
    assert "closed_at" not in rejected.read_text(encoding="utf-8")
    assert task_control.read_control(spec_dir)["reviewReason"] == "approval_rejected"


async def test_paused_task_can_be_archived(client: AsyncClient, spec_dir: Path) -> None:
    _question(spec_dir, "rejected")
    task_control.write_control(
        spec_dir, status="human_review", review_reason="approval_rejected"
    )
    response = await client.post(
        "/api/projects/project/tasks/archive", json={"taskIds": [TASK]}
    )
    assert response.status_code == 200
    assert response.json()["archivedCount"] == 1


@pytest.mark.parametrize("route", [("PATCH", "/status"), ("PATCH", ""), ("PUT", "")])
@pytest.mark.parametrize("reason", ["needs_input", "approval_rejected"])
@pytest.mark.parametrize("column", ["done", "backlog"])
async def test_paused_task_cannot_move_columns(
    client: AsyncClient,
    spec_dir: Path,
    route: tuple[str, str],
    reason: str,
    column: str,
) -> None:
    task_control.write_control(spec_dir, status="human_review", review_reason=reason)
    method, suffix = route
    response = await client.request(method, URL + suffix, json={"status": column})
    assert response.status_code == 409
    assert response.json() == {"detail": f"task is paused: {reason}"}


# #2503: the portal's Request Changes goes through apply-correction without triage.
NOTE = {"fix_request_md": "Rename the export button.", "confirm": True}


@pytest.fixture
def note_fixer(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    run = AsyncMock(return_value={"scheduled": True})
    monkeypatch.setattr("qa.correction._default_fixer", run)
    monkeypatch.setattr(execution, "record_handback_receipt", AsyncMock())
    monkeypatch.setattr(
        execution,
        "get_settings",
        lambda: SimpleNamespace(REQUIRE_CORRECTION_TRIAGE=True),
    )
    return run


def _task_repo(spec_dir: Path) -> None:
    tree = spec_dir.parents[2] / ".aifactory/worktrees/tasks" / spec_dir.name
    cmd = ["git", "init", "-q", "-b", "factory/t", str(tree)]
    subprocess.run(cmd, check=True)  # noqa: S603 - fixed argv on a tmp path


@pytest.mark.usefixtures("build_start")
async def test_human_review_note_needs_no_triage(
    client: AsyncClient,
    spec_dir: Path,
    note_fixer: AsyncMock,
) -> None:
    _task_repo(spec_dir)
    res = await client.post(
        f"{URL}/apply-correction", json={**NOTE, "source": "human_review"}
    )
    assert res.status_code == 200 and res.json()["started"]
    assert (spec_dir / "QA_FIX_REQUEST.md").read_text() == NOTE["fix_request_md"]
    note_fixer.assert_awaited_once()
    # #2503: the record is what lets the fix be committed and pushed.
    assert json.loads((spec_dir / "handback_received.json").read_text())["human_note"]


@pytest.mark.usefixtures("build_start")
@pytest.mark.parametrize("use_job", [False, True])
async def test_human_note_without_a_worktree_is_refused(
    client: AsyncClient,
    spec_dir: Path,
    note_fixer: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    use_job: bool,
) -> None:
    monkeypatch.setattr(execution, "correction_kubejob_enabled", lambda: use_job)
    # A leftover plain directory is not a worktree: git there means the main checkout.
    (spec_dir.parents[2] / ".aifactory/worktrees/tasks" / spec_dir.name).mkdir(
        parents=True
    )
    res = await client.post(
        f"{URL}/apply-correction", json={**NOTE, "source": "human_review"}
    )
    assert res.status_code == 409 and "no local worktree" in res.json()["detail"]
    assert not (spec_dir / "QA_FIX_REQUEST.md").exists()
    assert not (spec_dir / "handback_received.json").exists()
    note_fixer.assert_not_awaited()


@pytest.mark.usefixtures("build_start")
@pytest.mark.parametrize(
    ("extra", "use_job"),
    [
        ({}, False),
        ({"source": "triage"}, True),
        ({"source": "triage", "tfactory_task_id": "t1"}, False),
    ],
)
async def test_correction_without_a_worktree_is_refused(
    client: AsyncClient,
    spec_dir: Path,
    note_fixer: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    extra: dict[str, str],
    use_job: bool,
) -> None:
    """#2535: no source may run a fixer in the main checkout."""
    monkeypatch.setattr(execution, "correction_kubejob_enabled", lambda: use_job)
    monkeypatch.setattr(
        execution,
        "get_settings",
        lambda: SimpleNamespace(REQUIRE_CORRECTION_TRIAGE=False),
    )
    res = await client.post(f"{URL}/apply-correction", json={**NOTE, **extra})
    assert res.status_code == 409 and "no local worktree" in res.json()["detail"]
    assert not (spec_dir / "QA_FIX_REQUEST.md").exists()
    note_fixer.assert_not_awaited()


@pytest.mark.usefixtures("build_start")
async def test_job_handback_needs_no_worktree(
    client: AsyncClient,
    note_fixer: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2535: a hand-back run as a Job works in its own clone."""
    monkeypatch.setattr(execution, "correction_kubejob_enabled", lambda: True)
    job = AsyncMock(return_value={})
    monkeypatch.setattr(execution, "dispatch_correction_fixer", job)
    monkeypatch.setattr(
        execution,
        "get_settings",
        lambda: SimpleNamespace(REQUIRE_CORRECTION_TRIAGE=False),
    )
    handback = {"source": "triage", "tfactory_task_id": "t1"}
    res = await client.post(f"{URL}/apply-correction", json={**NOTE, **handback})
    assert res.status_code == 200, res.text
    job.assert_awaited_once()
    note_fixer.assert_not_awaited()


@pytest.mark.usefixtures("build_start")
async def test_other_source_correction_is_recorded_for_the_worktree(
    client: AsyncClient,
    spec_dir: Path,
    note_fixer: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2535: the record is what keeps the fixer and the commit in the worktree."""
    monkeypatch.setattr(
        execution,
        "get_settings",
        lambda: SimpleNamespace(REQUIRE_CORRECTION_TRIAGE=False),
    )
    _task_repo(spec_dir)
    res = await client.post(
        f"{URL}/apply-correction", json={**NOTE, "source": "triage"}
    )
    assert res.status_code == 200 and res.json()["started"]
    assert json.loads((spec_dir / "handback_received.json").read_text())["human_note"]


@pytest.mark.parametrize(
    "extra",
    [{}, {"source": "triage"}, {"source": "human_review", "tfactory_task_id": "t1"}],
)
@pytest.mark.usefixtures("build_start")
async def test_machine_handback_still_needs_triage(
    client: AsyncClient,
    note_fixer: AsyncMock,
    extra: dict[str, str],
) -> None:
    res = await client.post(f"{URL}/apply-correction", json={**NOTE, **extra})
    assert res.status_code == 422
    note_fixer.assert_not_awaited()


@pytest.mark.usefixtures("build_start")
@pytest.mark.parametrize("state", ["plan_review", "needs_input", "injection_scan"])
async def test_human_note_on_a_paused_task_is_refused(
    client: AsyncClient,
    spec_dir: Path,
    note_fixer: AsyncMock,
    state: str,
) -> None:
    """#2503: refused before anything is written, so the person keeps the text."""
    _task_repo(spec_dir)  # without it the missing worktree refuses anyway
    if state == "injection_scan":
        verdict = {"verdict": "flagged", "mode": "on"}
        (spec_dir / "injection_scan.json").write_text(json.dumps(verdict))
    else:
        task_control.write_control(spec_dir, review_reason=state)
    res = await client.post(
        f"{URL}/apply-correction", json={**NOTE, "source": "human_review"}
    )
    assert res.status_code == 409
    assert res.json()["detail"] == f"task is paused: {state}"
    assert not (spec_dir / "QA_FIX_REQUEST.md").exists()
    assert not (spec_dir / "handback_received.json").exists()
    note_fixer.assert_not_awaited()


@pytest.mark.usefixtures("build_start")
async def test_human_note_retries_a_rejected_approval(
    client: AsyncClient,
    spec_dir: Path,
    note_fixer: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2503: a rejected approval is not a pause that keeps the note out."""
    monkeypatch.setattr(execution, "_default_fixer", note_fixer)  # the retry path
    _task_repo(spec_dir)
    task_control.write_control(spec_dir, review_reason="approval_rejected")
    res = await client.post(
        f"{URL}/apply-correction", json={**NOTE, "source": "human_review"}
    )
    assert res.status_code == 200, res.text
    note_fixer.assert_awaited_once()
