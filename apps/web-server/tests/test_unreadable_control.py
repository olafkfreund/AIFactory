"""A pause that cannot be read still counts (#2376, #2378)."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import logging
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

_BACKEND = str(Path(__file__).resolve().parents[2] / "backend")
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from agents.questions import write_question  # noqa: E402
from server.routes import (  # noqa: E402
    auto_fix,
    execution,
    from_issue,
    github,
    plan_approval,
    pr,
    projects,
    stale,
    task_service,
    tasks,
)
from server.services import (  # noqa: E402
    agent_kubejob,
    agent_service,
    approval,
    auto_fix_service,
    completion_orchestration,
    delegation_runner,
    gh,
    merger,
    notification_service,
    question_guards,
    question_pause,
    task_control,
    worktree_cleanup,
)
from server.services.agent_service import AgentService  # noqa: E402
from server.services.process_monitor import monitor_process  # noqa: E402
from server.services.task_status import write_status  # noqa: E402

router = importlib.import_module("server.mcp_stdio.router")
# Imported by name: these modules lend this one their fixtures and helpers.
_from_plan = importlib.import_module("test_from_plan_route")
_merger = importlib.import_module("test_merger")
_questions = importlib.import_module("test_questions_api")
handoff_project = _from_plan.handoff_project
app = _questions.app

SPEC = "001-x"
TASK = f"p:{SPEC}"
URL = f"/api/tasks/{TASK}"
CONTROL_DETAIL = "the task control file cannot be read"
PLAN_DETAIL = "the task plan file cannot be read"

DAMAGE: dict[str, bytes | None] = {
    "bad_json": b"{nope",
    "bad_utf8": b"\xff\xfe{}",
    "array": b"[]",
    "null": b"null",
    "deep": b"[" * 200_000,
    "dangling": None,
}
PLAN_DAMAGE = [k for k in DAMAGE if k != "dangling"]


def _spec(tmp_path: Path) -> Path:
    spec_dir = tmp_path / "repo" / ".aifactory" / "specs" / SPEC
    spec_dir.mkdir(parents=True)
    (spec_dir / "spec.md").write_text("# x\n")
    return spec_dir


def _damage(spec_dir: Path, name: str, kind: str) -> Path:
    path = spec_dir / name
    data = DAMAGE[kind]
    if data is None:
        path.symlink_to(spec_dir / "nowhere")
    else:
        path.write_bytes(data)
    return path


def _control(spec_dir: Path, kind: str) -> Path:
    return _damage(spec_dir, "task_control.json", kind)


def _plan(spec_dir: Path, kind: str) -> Path:
    return _damage(spec_dir, "implementation_plan.json", kind)


def _bytes(path: Path) -> bytes | str:
    return str(path.readlink()) if path.is_symlink() else path.read_bytes()


def _client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *modules: Any
) -> TestClient:
    projects = {"p": {"path": str(tmp_path / "repo")}}
    app = FastAPI()
    for module in (*modules, task_service):
        monkeypatch.setattr(module, "load_projects", lambda: projects, raising=False)
    for module in modules:
        name = module.__name__.rsplit(".", 1)[-1]
        prefix = "/api/projects" if name in ("projects", "auto_fix") else "/api/tasks"
        app.include_router(module.router, prefix=prefix)
    for route in app.routes:
        if isinstance(route, APIRoute):
            for dep in route.dependant.dependencies[:1]:
                assert dep.call is not None
                app.dependency_overrides[dep.call] = lambda: {}
    return TestClient(app, raise_server_exceptions=False)


def _refused(call: Callable[[], Any], detail: str) -> None:
    with pytest.raises(HTTPException) as caught:
        call()
    assert caught.value.status_code == 409
    assert caught.value.detail.startswith(detail)


GATES: list[Callable[[Path], Any]] = [
    task_control.read_control,
    question_guards.require_unpaused,
    lambda d: question_guards.guard_task_status(d, "done"),
    question_guards.require_approval_clear,
]
WRITERS: list[Callable[[Path], Any]] = [
    lambda d: task_control.write_control(d, status="queued"),
    lambda d: task_control.record_plan_approval(d, "u"),
    task_control.clear_plan_approval,
]


# -- step 1: the shared reader -------------------------------------------------
@pytest.mark.parametrize("kind", list(DAMAGE))
def test_damaged_control_file_refuses(tmp_path: Path, kind: str) -> None:
    spec_dir = _spec(tmp_path)
    path = _control(spec_dir, kind)
    before = _bytes(path)
    for call in [*GATES, *WRITERS]:
        _refused(partial(call, spec_dir), CONTROL_DETAIL)
    for status in ("done", "cancelled"):
        _refused(
            partial(task_control.write_control, spec_dir, status=status),
            CONTROL_DETAIL,
        )
    assert _bytes(path) == before


@pytest.mark.parametrize("kind", PLAN_DAMAGE)
def test_damaged_legacy_plan_refuses(tmp_path: Path, kind: str) -> None:
    spec_dir = _spec(tmp_path)
    path = _plan(spec_dir, kind)
    for call in [*GATES, *WRITERS]:
        _refused(partial(call, spec_dir), PLAN_DETAIL)
    assert path.read_bytes() == DAMAGE[kind]
    assert not task_control.control_file_path(spec_dir).exists()


@pytest.mark.parametrize("status", ["done", "cancelled"])
@pytest.mark.parametrize("kind", ["array", "deep"])
def test_terminal_status_is_saved_over_a_damaged_plan(
    tmp_path: Path, kind: str, status: str
) -> None:
    spec_dir = _spec(tmp_path)
    path = _plan(spec_dir, kind)
    error = write_status(spec_dir, status=status, reason="r", updated_by="t")
    assert error and "implementation_plan.json" in error
    assert task_control.read_control(spec_dir)["status"] == status
    assert path.read_bytes() == DAMAGE[kind]


@pytest.mark.parametrize("plan", [None, {"feature": "x"}, {"status": "done"}])
def test_absent_and_readable_plans_are_unchanged(
    tmp_path: Path, plan: dict[str, str] | None
) -> None:
    spec_dir = _spec(tmp_path)
    if plan is not None:
        (spec_dir / "implementation_plan.json").write_text(json.dumps(plan))
    expected = (
        {"status": "done", "_migratedFromPlan": True}
        if plan and "status" in plan
        else {}
    )
    assert task_control.read_control(spec_dir) == expected
    question_guards.require_unpaused(spec_dir)


def test_refusal_logs_the_path(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    spec_dir = _spec(tmp_path)
    path = _control(spec_dir, "bad_json")
    with caplog.at_level(logging.WARNING), pytest.raises(HTTPException):
        task_control.read_control(spec_dir)
    assert str(path) in caplog.text
    assert "JSONDecodeError" in caplog.text


@pytest.mark.parametrize("store", [_control, _plan])
@pytest.mark.parametrize("kind", PLAN_DAMAGE)
def test_create_pr_and_start_answer_409(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: Callable[[Path, str], Path],
    kind: str,
) -> None:
    store(_spec(tmp_path), kind)
    client = _client(tmp_path, monkeypatch, execution, pr)
    detail = CONTROL_DETAIL if store is _control else PLAN_DETAIL
    for action in ("create-pr", "start"):
        path = f"{URL}/worktree/create-pr" if action == "create-pr" else f"{URL}/start"
        response = client.post(path, json={})
        assert response.status_code == 409, action
        assert response.json()["detail"].startswith(detail), action


# -- step 2: routes that start or change a task --------------------------------
def _service(cap: int = 4) -> AgentService:
    service = AgentService()
    # A copy: ``config.get_settings()`` is one object for the whole process.
    service.settings = service.settings.model_copy(update={"MAX_CONCURRENT_TASKS": cap})
    return service


def _quiet(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    emit = AsyncMock()
    monkeypatch.setattr("server.websockets.events.emit_task_status", emit)
    monkeypatch.setattr(execution, "emit_task_status", emit)
    monkeypatch.setattr(execution, "audit_task_action", AsyncMock(), raising=False)
    monkeypatch.setattr(plan_approval, "audit_task_action", AsyncMock())
    return emit


@pytest.mark.parametrize("kind", PLAN_DAMAGE)
def test_recover_rebuilds_a_damaged_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    spec_dir = _spec(tmp_path)
    plan = _plan(spec_dir, kind)
    worktree = tmp_path / "repo" / ".aifactory/worktrees/tasks" / SPEC
    worktree_spec = worktree / ".aifactory" / "specs" / SPEC
    worktree_spec.mkdir(parents=True)
    done = {"id": "1", "description": "d", "status": "completed"}
    (worktree_spec / "implementation_plan.json").write_text(
        json.dumps({"phases": [{"phase": 1, "subtasks": [done]}]})
    )
    service = _service()
    spawn = AsyncMock(return_value=object())
    monkeypatch.setattr(service, "_spawn_task_execution", spawn)
    monkeypatch.setattr(execution, "get_agent_service", lambda: service)
    _quiet(monkeypatch)
    client = _client(tmp_path, monkeypatch, execution)

    response = client.post(f"{URL}/recover", json={"autoRestart": True})

    assert response.status_code == 200, response.text
    assert response.json()["data"]["autoRestarted"] is True, response.text
    spawn.assert_awaited_once()
    assert task_control.control_file_path(spec_dir).exists()
    subtask = json.loads(plan.read_text())["phases"][0]["subtasks"][0]
    assert subtask["status"] == "completed"


def test_recover_refuses_a_damaged_control_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _control(_spec(tmp_path), "bad_json")
    _quiet(monkeypatch)
    client = _client(tmp_path, monkeypatch, execution)
    response = client.post(f"{URL}/recover", json={})
    assert (response.status_code, response.json()["detail"]) == (409, CONTROL_DETAIL)
    assert path.read_bytes() == DAMAGE["bad_json"]


def test_recover_still_honors_open_approval_questions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _spec(tmp_path)
    _plan(spec_dir, "bad_json")
    write_question(
        spec_dir,
        question="ok?",
        run_id="a" * 32,
        asked_by_model="m",
        needs_approval=True,
    )
    _quiet(monkeypatch)
    client = _client(tmp_path, monkeypatch, execution)
    response = client.post(f"{URL}/recover", json={})
    assert response.status_code == 409, response.text
    assert not task_control.control_file_path(spec_dir).exists()


@pytest.mark.parametrize("decision", [None, "reject"])
def test_answer_post_leaves_the_question_and_inbox_alone(
    app: Any, decision: str | None
) -> None:
    fields: dict[str, Any] = {"needs_approval": True} if decision else {}
    qid = app.ask(**fields)
    task_control.control_file_path(app.spec).write_bytes(b"{nope")
    body: dict[str, Any] = {"answer": "UTC"}
    if decision:
        body = {"decision": decision, "note": "no", "confirm_token": app.token(qid)}
    before = {p: p.read_bytes() for p in app.spec.rglob("*") if p.is_file()}

    response = app.answer(qid, body, _questions.COOKIE if decision else None)

    assert response.status_code == 409, response.json()
    assert response.json()["detail"] == CONTROL_DETAIL
    after = {p: p.read_bytes() for p in app.spec.rglob("*") if p.is_file()}
    assert {p: d for p, d in after.items() if p.suffix != ".lock"} == {
        p: d for p, d in before.items() if p.suffix != ".lock"
    }


def test_reject_plan_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _spec(tmp_path)
    _control(spec_dir, "bad_json")
    _quiet(monkeypatch)
    client = _client(tmp_path, monkeypatch, plan_approval)
    before = sorted(spec_dir.iterdir())
    response = client.post(f"{URL}/reject-plan", json={"feedback": "x"})
    assert (response.status_code, response.json()["detail"]) == (409, CONTROL_DETAIL)
    assert sorted(spec_dir.iterdir()) == before


def test_status_patch_and_copilot_dispatch_answer_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _control(_spec(tmp_path), "bad_json")
    monkeypatch.setenv("AIFACTORY_COPILOT_DISPATCH_ENABLED", "true")
    client = _client(tmp_path, monkeypatch, tasks, execution)
    for response in (
        client.patch(f"{URL}/status", json={"status": "done"}),
        client.post(
            f"{URL}/dispatch-to-copilot",
            json={"repo_full_name": "o/r", "issue_number": 1},
        ),
    ):
        assert (response.status_code, response.json()["detail"]) == (
            409,
            CONTROL_DETAIL,
        ), response.text


def _late() -> AsyncMock:
    return AsyncMock(side_effect=task_control.ControlUnreadableError(CONTROL_DETAIL))


def _dispatch_service(start: AsyncMock) -> MagicMock:
    return MagicMock(
        start_task_execution=start,
        is_running_anywhere=AsyncMock(return_value=False),
        fixer_works=AsyncMock(return_value=False),
        is_queued_anywhere=AsyncMock(return_value=False),
        remove_queued=AsyncMock(return_value=False),
        remove_finished_run=AsyncMock(),
        stop_stale_spec_creation=AsyncMock(),
        claim_fixer=AsyncMock(return_value=AsyncMock()),
        prior_build=AsyncMock(return_value=None),
        running_tasks={},
        between_runs=lambda _: False,
    )


@pytest.mark.parametrize("route", ["start", "recover", "approve-plan"])
def test_late_damage_at_dispatch_answers_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    spec_dir = _spec(tmp_path)
    (spec_dir / "implementation_plan.json").write_text(json.dumps({"phases": []}))
    start = _late()
    service = _dispatch_service(start)
    monkeypatch.setattr(execution, "get_agent_service", lambda: service)
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: service)
    _quiet(monkeypatch)
    client = _client(tmp_path, monkeypatch, execution, plan_approval)
    body = {"autoRestart": True, "auto_restart": True}

    response = client.post(f"{URL}/{route}", json=body)

    assert response.status_code == 409, response.text
    start.assert_awaited_once()


def test_late_damage_from_trusted_plan_answers_409(
    handoff_project: tuple[str, Path, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project_id, project_path, base_sha, approved_sha = handoff_project
    monkeypatch.setattr(github, "_get_project_provider", lambda *_a, **_k: None)
    start = _late()
    response, _ = _from_plan._post_from_plan(
        project_id,
        project_path,
        {"plan": _from_plan._signed_plan(base_sha, approved_sha)},
        fake_service=MagicMock(start_task_execution=start),
    )
    assert response.status_code == 409, response.text
    start.assert_awaited_once()


def test_late_damage_from_issue_answers_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = _late()
    monkeypatch.setattr(
        agent_service, "get_agent_service", lambda: _dispatch_service(start)
    )
    _quiet(monkeypatch)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(
            from_issue._start_build(
                task_id=TASK,
                project_path=tmp_path,
                spec_id=SPEC,
                execution={},
                auto_continue=True,
                base_branch=None,
            )
        )
    assert caught.value.status_code == 409
    start.assert_awaited_once()


@pytest.mark.parametrize("durable", [False, True])
def test_late_damage_at_the_queued_write_unparks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, durable: bool
) -> None:
    _spec(tmp_path)
    service = _service(cap=1)
    service.running_tasks["p:other"] = cast(Any, object())

    async def admit(*_a: Any, on_park: Callable[[], None], **_kw: Any) -> str:
        on_park()  # raising here rolls the admission back
        return "queued"

    store = MagicMock(admit=admit)
    service._store_enabled = durable
    monkeypatch.setattr(service, "_store", lambda: store)
    emit = _quiet(monkeypatch)
    monkeypatch.setattr("server.services.agent_queue.emit_task_status", emit)

    def fail(*_a: Any, **_kw: Any) -> None:
        raise task_control.ControlUnreadableError(CONTROL_DETAIL)

    monkeypatch.setattr(task_control, "write_control", fail)
    with pytest.raises(task_control.ControlUnreadableError):
        asyncio.run(
            service.start_task_execution(
                task_id=TASK, project_path=tmp_path / "repo", spec_id=SPEC
            )
        )
    emit.assert_not_awaited()
    assert not service._task_queue


# -- step 3: callers that list, sweep or announce ------------------------------
def _good_and_damaged(
    tmp_path: Path, store: Callable[[Path, str], Path], kind: str
) -> tuple[Path, Path]:
    damaged = _spec(tmp_path)
    store(damaged, kind)
    good = damaged.parent / "002-y"
    good.mkdir()
    task_control.write_control(good, status="done")
    return damaged, good


@pytest.mark.parametrize(
    ("store", "kind", "detail"),
    [
        *[(_control, k, "control") for k in DAMAGE],
        *[(_plan, k, "plan") for k in PLAN_DAMAGE],
    ],
)
def test_damaged_task_stays_listed(
    tmp_path: Path, store: Callable[[Path, str], Path], kind: str, detail: str
) -> None:
    damaged, good = _good_and_damaged(tmp_path, store, kind)
    (damaged / "handback_refused.json").write_text(
        json.dumps({"at": "2026-01-01T00:00:00+00:00", "status": "x", "reason": "r"})
    )
    listed = task_service.load_spec_metadata(damaged)
    # A plan no one can parse is already listed as plan_unreadable (#1069).
    expected = (
        ("plan_unreadable", "plan_unreadable")
        if detail == "plan"
        else ("human_review", "errors")
    )
    assert (listed["status"], listed["reviewReason"]) == expected
    assert f"task {detail} file cannot be read" in listed["reviewDetail"].lower()
    assert "damaged-task-control.md" in listed["reviewDetail"]
    assert task_service.load_spec_metadata(good)["status"] == "done"


@pytest.mark.parametrize("kind", ["bad_json", "deep", "dangling"])
def test_pending_questions_skip_a_damaged_task(tmp_path: Path, kind: str) -> None:
    damaged = _spec(tmp_path)
    good = damaged.parent / "002-y"
    good.mkdir()
    task_control.write_control(good, status="human_review", review_reason="needs_input")
    write_question(good, question="q?", run_id="a" * 32, asked_by_model="m")
    _control(damaged, kind)
    projects = {"p": {"path": str(tmp_path / "repo"), "name": "p"}}
    pending = router._pending_for_project("p", projects, datetime.now(UTC))
    assert [p["task_id"] for p in pending] == ["p:002-y"]


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603
        ["git", "-C", str(cwd), *args],  # noqa: S607
        check=True,
        capture_output=True,
    )


@pytest.mark.parametrize("kind", ["deep", "dangling"])
def test_cleanup_skips_a_damaged_task(tmp_path: Path, kind: str) -> None:
    project = tmp_path / "repo"
    spec_dir = _spec(tmp_path)
    _git(project, "init", "-q", "-b", "main")
    _git(project, "config", "user.email", "t@t.t")
    _git(project, "config", "user.name", "t")
    _git(project, "commit", "--allow-empty", "-qm", "base")
    path = project / ".aifactory/worktrees/tasks" / SPEC
    _git(project, "worktree", "add", "-q", "--detach", str(path), "HEAD")
    shutil.rmtree(path)
    _control(spec_dir, kind)
    deferred = worktree_cleanup.cleanup_orphaned_worktrees(project, "p", set())
    assert deferred == [str(path)]


def test_reaper_continues_past_a_damaged_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    damaged, good = _good_and_damaged(tmp_path, _control, "bad_json")
    found = [{"id": f"p:{d.name}", "_spec_dir": str(d)} for d in (damaged, good)]
    items = [MagicMock(task_id=t["id"], reason=lambda: "gone") for t in found]
    monkeypatch.setattr(stale, "_all_tasks", lambda _ids: found)
    monkeypatch.setattr(stale, "find_stale", lambda *_a, **_kw: items)
    monkeypatch.setattr(stale, "summarise", lambda *_a, **_kw: {})
    report = asyncio.run(stale.sweep(hours=1, dry_run=False))
    assert report["reaped"] == ["p:002-y"]
    assert len(report["failed_to_reap"]) == 1


def test_merger_sweep_continues_past_a_damaged_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir, runner = _merger._sweep_env(tmp_path, monkeypatch, _merger._prs())
    path = _control(spec_dir, "bad_json")
    good = _merger._in_review(_merger._spec(tmp_path / "proj", "002-y"))
    report = merger.sweep(dry_run=True, runner=runner)
    results = {r["task"]: r for r in report["results"]}
    assert results[f"p1:{spec_dir.name}"]["action"] == "skipped"
    assert results[f"p1:{spec_dir.name}"]["reason"] == "paused:unreadable"
    assert results[f"p1:{good.name}"]["action"] == "would_open"
    assert path.read_bytes() == DAMAGE["bad_json"]


@pytest.mark.parametrize("kind", PLAN_DAMAGE)
def test_plan_status_update_announces_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    spec_dir = _spec(tmp_path)
    path = _plan(spec_dir, kind)
    service = _service()
    monkeypatch.setattr(service, "_safe_emit_task_status", AsyncMock())
    monkeypatch.setattr(service, "_safe_emit_task_update", AsyncMock())
    asyncio.run(
        service._update_plan_status(tmp_path / "repo", SPEC, "human_review", TASK)
    )
    cast(AsyncMock, service._safe_emit_task_status).assert_not_awaited()
    cast(AsyncMock, service._safe_emit_task_update).assert_not_awaited()
    assert path.read_bytes() == DAMAGE[kind]
    assert not task_control.control_file_path(spec_dir).exists()


class _Exit0:
    returncode = 0

    async def wait(self) -> int:
        return 0


def test_monitor_needs_input_announces_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _spec(tmp_path)
    _control(spec_dir, "bad_json")
    monkeypatch.setattr(question_pause, "local_pause_claimed", lambda _d: True)
    monkeypatch.setattr(question_pause, "confirm_local", lambda _d: "q")
    opened = MagicMock()
    monkeypatch.setattr(question_pause, "on_question_open", opened)
    service = _service()
    monkeypatch.setattr(service, "_emit_progress", AsyncMock())
    monkeypatch.setattr(service, "_safe_emit_task_status", AsyncMock())
    monkeypatch.setattr(service, "_update_plan_status", AsyncMock())
    proc = cast(Any, _Exit0())
    service.running_tasks[TASK] = proc  # the monitor gets the registered run
    asyncio.run(monitor_process(service, TASK, proc, tmp_path / "repo", SPEC))
    cast(AsyncMock, service._safe_emit_task_status).assert_not_awaited()
    cast(AsyncMock, service._update_plan_status).assert_not_awaited()
    opened.assert_not_called()
    assert TASK not in service.running_tasks


def test_kubejob_review_pause_announces_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _spec(tmp_path)
    _control(spec_dir, "bad_json")
    monkeypatch.setattr(
        agent_kubejob,
        "_kubejob_review_reason",
        AsyncMock(return_value=(spec_dir, "needs_input")),
    )
    opened = MagicMock()
    monkeypatch.setattr(question_pause, "on_question_open", opened)
    service = _service()
    monkeypatch.setattr(service, "_release_task_credential", MagicMock())
    monkeypatch.setattr(service, "_safe_emit_task_status", AsyncMock())
    monkeypatch.setattr(service, "_record_kubejob_terminal", AsyncMock())
    monkeypatch.setattr(service, "_report_kubejob_usage", AsyncMock())
    asyncio.run(service._on_kubejob_build_done(TASK))
    cast(AsyncMock, service._safe_emit_task_status).assert_not_awaited()
    opened.assert_not_called()


def test_push_failed_completion_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _spec(tmp_path)
    path = _control(spec_dir, "bad_json")
    (spec_dir / "build_push_failed.json").write_text('{"branch":"b","reason":"r"}')
    monkeypatch.setattr(
        "core.workspace_fetch.maybe_fetch_push_failure", lambda *_a: True
    )
    result = asyncio.run(
        completion_orchestration.run_terminal_completion(
            spec_dir=spec_dir,
            project_path=tmp_path / "repo",
            spec_id=SPEC,
            task_id=TASK,
            backend_path=None,
            is_terminal=False,
            is_completed=True,
            terminal_status="completed",
            logger=logging.getLogger(__name__),
        )
    )
    assert result == "human_review"
    assert path.read_bytes() == DAMAGE["bad_json"]


# -- step 4: a pause set while the merge command prepares ----------------------
def test_pause_set_during_credential_setup_stops_the_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _spec(tmp_path)
    task_control.write_control(spec_dir, status="human_review")
    ran: list[list[str]] = []
    entries: list[int] = []

    @contextlib.contextmanager
    def slow_env(_path: str, base: dict[str, str]) -> Iterator[dict[str, str]]:
        entries.append(1)
        if len(entries) == 2:  # the merge, after the PR lookup
            task_control.write_control(spec_dir, review_reason="needs_input")
        yield base

    def run(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        ran.append(argv)
        found = [{"number": 7, "state": "OPEN", "url": "u", "headRefOid": "a"}]
        out = json.dumps(found) if "list" in argv else ""
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(gh, "project_github_env", slow_env)
    monkeypatch.setattr(gh.subprocess, "run", run)
    monkeypatch.setattr(approval, "trailer_block", lambda _d: "")

    _refused(
        lambda: approval.merge_pull_request(tmp_path, "aifactory/001-x", spec_dir),
        "task is paused: needs_input",
    )
    assert [argv[1:3] for argv in ran if argv[0] != "git"] == [["pr", "list"]]


# -- step 5: the recovery guide ------------------------------------------------
def test_the_guides_default_record_keeps_the_task_paused(tmp_path: Path) -> None:
    guide = Path(__file__).parents[3] / "guides/operations/damaged-task-control.md"
    record = next(
        line.strip()
        for line in guide.read_text().splitlines()
        if line.strip().startswith('{"status"')
    )
    spec_dir = _spec(tmp_path)
    task_control.control_file_path(spec_dir).write_text(record)
    _refused(
        lambda: question_guards.require_unpaused(spec_dir),
        "task is paused: needs_input",
    )
    _refused(
        lambda: question_guards.guard_task_status(spec_dir, "done"),
        "task is paused: needs_input",
    )
    _refused(
        lambda: plan_approval._require_plan_review(spec_dir),
        "task is not awaiting plan review",
    )


# -- diff review round 1 -------------------------------------------------------
PAUSED = '{"status": "human_review", "reviewReason": "needs_input"}'


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
@pytest.mark.parametrize("name", ["task_control.json", "implementation_plan.json"])
def test_unsearchable_spec_dir_refuses(tmp_path: Path, name: str) -> None:
    spec_dir = _spec(tmp_path)
    (spec_dir / name).write_text(PAUSED)
    spec_dir.chmod(0o600)
    try:
        for call in (task_control.read_control, question_guards.require_recover_clear):
            _refused(partial(call, spec_dir), CONTROL_DETAIL)
        finish = partial(task_control.write_control, spec_dir, status="done")
        _refused(finish, CONTROL_DETAIL)
    finally:
        spec_dir.chmod(0o700)


def test_spec_path_that_is_a_file_refuses(tmp_path: Path) -> None:
    spec_dir = tmp_path / "not-a-dir"
    spec_dir.write_text("x")
    for call in (task_control.read_control, question_guards.require_recover_clear):
        _refused(partial(call, spec_dir), CONTROL_DETAIL)


@pytest.mark.parametrize(
    ("name", "kind"),
    [("task_control.json", k) for k in DAMAGE]
    + [("implementation_plan.json", k) for k in DAMAGE],
)
def test_damaged_task_does_not_break_list_or_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, kind: str
) -> None:
    _damage(_spec(tmp_path), name, kind)
    healthy = tmp_path / "repo" / ".aifactory" / "specs" / "002-y"
    healthy.mkdir()
    (healthy / "spec.md").write_text("# y\n")
    client = _client(tmp_path, monkeypatch, projects, tasks)

    listed = client.get("/api/projects/p/tasks")

    assert listed.status_code == 200, listed.text
    assert {t["specId"] for t in listed.json()} == {SPEC, "002-y"}
    for url in (URL, "/api/tasks/p:002-y"):
        response = client.get(url)
        assert response.status_code == 200, response.text


def test_board_move_does_not_repair_a_damaged_main_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _spec(tmp_path)
    path = _plan(spec_dir, "bad_json")
    task_control.control_file_path(spec_dir).write_text('{"status": "queued"}')
    worktree = (
        tmp_path / "repo/.aifactory/worktrees/tasks" / SPEC / ".aifactory/specs" / SPEC
    )
    worktree.mkdir(parents=True)
    done = {"phases": [{"subtasks": [{"status": "completed"}]}]}
    (worktree / "implementation_plan.json").write_text(json.dumps(done))
    _quiet(monkeypatch)
    client = _client(tmp_path, monkeypatch, tasks)

    response = client.patch(f"{URL}/status", json={"status": "done"})

    assert response.status_code == 409, response.text
    assert path.read_bytes() == DAMAGE["bad_json"]


def test_slot_release_never_records_success_when_control_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _spec(tmp_path)
    _control(spec_dir, "bad_json")
    service = _service()
    store = MagicMock(mark_terminal=AsyncMock(), get_state=AsyncMock(return_value=None))
    monkeypatch.setattr(service, "_store", lambda: store)
    monkeypatch.setattr(service, "_store_enabled", True)

    asyncio.run(service._free_durable_slot_on_exit(TASK, spec_dir))

    assert store.mark_terminal.await_args.args[1] == "failed"


class _Exit1(_Exit0):
    returncode = 1


@pytest.mark.parametrize("exit_type", [_Exit0, _Exit1])
@pytest.mark.parametrize("review", [False, True])
def test_monitor_does_not_announce_a_refused_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exit_type: type[_Exit0],
    review: bool,
) -> None:
    spec_dir = _spec(tmp_path)
    _control(spec_dir, "bad_json")
    done = {"phases": [{"subtasks": [{"status": "completed"}]}]}
    (spec_dir / "implementation_plan.json").write_text(json.dumps(done))
    if review:
        (spec_dir / "review_state.json").write_text('{"approved": false}')
    service = _service()
    emit, notify, release = AsyncMock(), AsyncMock(), MagicMock()
    monkeypatch.setattr(service, "_emit_progress", emit)
    monkeypatch.setattr(service, "_release_task_credential", release)
    monkeypatch.setattr(notification_service.notification_service, "notify", notify)
    service._task_user_ids[TASK] = "u"
    proc = cast(Any, exit_type())
    service.running_tasks[TASK] = proc  # the monitor gets the registered run

    asyncio.run(monitor_process(service, TASK, proc, tmp_path / "repo", SPEC))

    announced = {c.args[0].phase.value for c in emit.await_args_list}
    assert not announced & {"completed", "failed", "plan_review"}, announced
    assert TASK not in service.running_tasks
    release.assert_called_once_with(TASK)
    assert "task_complete" not in [c.kwargs["type"] for c in notify.await_args_list]


def _planner_writes(kw: dict[str, Any]) -> None:
    """What a planner run leaves: a plan with work in it (#2555)."""
    spec_dir = Path(kw["project_path"]) / ".aifactory" / "specs" / kw["spec_id"]
    plan = {"phases": [{"subtasks": [{"id": "1.1", "status": "pending"}]}]}
    (spec_dir / "implementation_plan.json").write_text(json.dumps(plan))


def _delegated(tmp_path: Path, spec_id: str = SPEC) -> Path:
    spec_dir = tmp_path / "repo" / ".aifactory" / "specs" / spec_id
    spec_dir.mkdir(parents=True)
    (spec_dir / "spec.md").write_text("# x\n")
    meta = {"enableDelegation": True, "githubIssueNumber": 1}
    for name, data in (
        ("task_metadata.json", meta),
        ("requirements.json", {"metadata": meta}),
    ):
        (spec_dir / name).write_text(json.dumps(data))
    (spec_dir / "implementation_plan.json").write_text('{"phases": []}')
    return spec_dir


def test_late_damage_at_delegated_start_answers_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _delegated(tmp_path)
    start = _late()
    service = _dispatch_service(start)
    monkeypatch.setattr(execution, "get_agent_service", lambda: service)
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: service)
    monkeypatch.setattr(auto_fix_service, "_provider_for", lambda _p: MagicMock())
    _quiet(monkeypatch)
    client = _client(tmp_path, monkeypatch, execution)

    response = client.post(f"{URL}/start", json={})

    assert response.status_code == 409, response.text
    start.assert_awaited_once()


def test_delegation_refuses_before_announcing_planning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _control(_delegated(tmp_path), "bad_json")
    emit = _quiet(monkeypatch)

    with pytest.raises(HTTPException) as caught:
        asyncio.run(
            delegation_runner.run_delegation(
                project_id="p",
                project_path=tmp_path / "repo",
                spec_id=SPEC,
                issue_number=1,
                provider=MagicMock(),
            )
        )

    assert caught.value.status_code == 409
    emit.assert_not_awaited()


@pytest.mark.parametrize("delegate", [False, True])
@pytest.mark.parametrize("queued_before", [False, True])
@pytest.mark.parametrize("damaged", [True, False])
def test_auto_fix_refusal_leaves_the_queue_as_it_was(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    damaged: bool,
    queued_before: bool,
    delegate: bool,
) -> None:
    prefix = auto_fix_service._issue_prefix_for("github")
    made = _delegated(tmp_path) if delegate else _spec(tmp_path)
    spec_dir = made.rename(made.parent / f"002-{prefix}1-x")
    if damaged:  # else the damage appears only at dispatch, after the pre-check
        _control(spec_dir, "bad_json")
    old = {"issueNumber": 1, "repo": "", "status": "failed", "specId": "old"}
    other = {"issueNumber": 2, "repo": "", "status": "building", "specId": "b"}
    before = [old, other] if queued_before else [other]
    queue = list(before)
    service = _dispatch_service(_late())
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: service)
    monkeypatch.setattr(auto_fix_service, "_provider_for", lambda _p: MagicMock())
    monkeypatch.setattr(auto_fix_service, "get_queue", lambda _p: list(queue))
    monkeypatch.setattr(
        auto_fix_service,
        "_set_queue",
        lambda _p, items: queue.__setitem__(slice(None), items),
    )
    monkeypatch.setattr(
        "server.project_registry.load_projects",
        lambda: {"p": {"path": str(tmp_path / "repo")}},
    )
    _quiet(monkeypatch)
    client = _client(tmp_path, monkeypatch, auto_fix)

    response = client.post("/api/projects/p/auto-fix/1/start")

    assert response.status_code == 409, response.text
    assert queue == before


# -- diff review round 2 -------------------------------------------------------
@pytest.mark.parametrize("status", ["human_review", "failed", "completed"])
@pytest.mark.parametrize(
    ("name", "kind"),
    [("task_control.json", "bad_json"), ("implementation_plan.json", "dangling")],
)
def test_missing_plan_with_unreadable_state_writes_nothing(
    tmp_path: Path, name: str, kind: str, status: str
) -> None:
    spec_dir = _spec(tmp_path)
    _damage(spec_dir, name, kind)
    before = sorted(spec_dir.iterdir())

    written = asyncio.run(
        _service()._update_plan_status(tmp_path / "repo", SPEC, status, TASK)
    )

    assert written is False
    assert sorted(spec_dir.iterdir()) == before


@pytest.mark.parametrize(
    ("main", "tree", "code"),
    [
        ("[]", '{"phases": []}', 409),
        ("null", '{"phases": []}', 409),
        ('{"phases": []}', "[]", 200),
        ('{"phases": []}', "null", 200),
    ],
)
def test_board_move_with_a_non_object_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, main: str, tree: str, code: int
) -> None:
    spec_dir = _spec(tmp_path)
    plan = spec_dir / "implementation_plan.json"
    plan.write_text(main)
    task_control.control_file_path(spec_dir).write_text('{"status": "queued"}')
    worktree = (
        tmp_path / "repo/.aifactory/worktrees/tasks" / SPEC / ".aifactory/specs" / SPEC
    )
    worktree.mkdir(parents=True)
    (worktree / "implementation_plan.json").write_text(tree)
    _quiet(monkeypatch)
    service = MagicMock(remove_queued=AsyncMock(return_value=False))
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: service)
    client = _client(tmp_path, monkeypatch, tasks)

    response = client.patch(f"{URL}/status", json={"status": "done"})

    assert response.status_code == code, response.text
    if code == 409:
        assert plan.read_text() == main


# -- diff review round 3 -------------------------------------------------------
@pytest.mark.parametrize("queued_before", [False, True])
def test_auto_fix_rollback_keeps_a_newer_queue_update(
    monkeypatch: pytest.MonkeyPatch, queued_before: bool
) -> None:
    old = {"issueNumber": 1, "repo": "", "status": "failed"}
    newer = {"issueNumber": 1, "repo": "", "status": "delegated"}
    queue = [old] if queued_before else []
    monkeypatch.setattr(auto_fix_service, "get_queue", lambda _p: list(queue))
    monkeypatch.setattr(
        auto_fix_service,
        "_set_queue",
        lambda _p, items: queue.__setitem__(slice(None), items),
    )
    ours = {"issueNumber": 1, "repo": "", "status": "building"}

    with (
        pytest.raises(task_control.ControlUnreadableError),
        auto_fix_service._queued("p", ours),
    ):
        queue[:] = [newer]  # another writer, while we await admission
        raise task_control.ControlUnreadableError(CONTROL_DETAIL)

    assert queue == [newer]


@pytest.mark.parametrize("seen", [1, 2, 3])
def test_plan_removed_midway_gets_no_terminal_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seen: int
) -> None:
    plan = _spec(tmp_path) / "implementation_plan.json"
    answers = [True] * seen  # there for the first ``seen`` looks, then gone
    real = Path.exists

    def exists(path: Path, **kwargs: Any) -> bool:
        if path == plan:
            return answers.pop() if answers else False
        return real(path, **kwargs)

    monkeypatch.setattr(Path, "exists", exists)

    asyncio.run(
        _service()._update_plan_status(tmp_path / "repo", SPEC, "human_review", TASK)
    )

    assert not plan.is_file()
