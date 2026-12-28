"""#2399: approving a delegated task delegates it instead of building it here."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from server.routes import execution, plan_approval
from server.services import (
    agent_service,
    auto_fix_service,
    completion,
    delegation_runner,
    project_settings_store,
    task_control,
)
from server.services.agent_service import AgentService
from server.services.build_backend import BuildBackendUnavailableError
from server.services.notification_service import notification_service
from server.services.process_monitor import monitor_process
from test_unreadable_control import (
    SPEC,
    URL,
    _client,
    _delegated,
    _planner_writes,
    _quiet,
)

PLANNED = {"phases": [{"subtasks": [{"id": "1", "status": "pending"}]}]}


def _post(  # noqa: PLR0913
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    body: dict[str, Any],
    *,
    provider_error: Exception | None = None,
    start_error: Exception | None = None,
    events: list[str] | None = None,
    running: bool = False,
    **provider_kw,
):
    runs: list[dict[str, Any]] = []

    async def start(**kw):
        runs.append(kw)
        if start_error:
            raise start_error
        _planner_writes(kw)
        return MagicMock(wait=AsyncMock(return_value=0), returncode=0)

    service = MagicMock(
        start_task_execution=start,
        running_tasks={},
        between_runs=lambda _: False,
        stop_stale_spec_creation=AsyncMock(),
        remove_queued=AsyncMock(return_value=False),
        remove_finished_run=AsyncMock(),
        is_running_anywhere=AsyncMock(return_value=running),
        fixer_works=AsyncMock(return_value=False),
        is_queued_anywhere=AsyncMock(return_value=False),
        k8s_job_owns=AsyncMock(return_value=False),
    )
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: service)
    monkeypatch.setattr(execution, "get_agent_service", lambda: service)
    emit = _quiet(monkeypatch)
    if events is not None:
        emit.side_effect = lambda _task, status, *_a: events.append(status)
    provider = MagicMock(
        add_comment=AsyncMock(),
        assign_to_user=AsyncMock(**provider_kw),
        fetch_comments=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        auto_fix_service,
        "_provider_for",
        MagicMock(return_value=provider, side_effect=provider_error),
    )
    client = _client(tmp_path, monkeypatch, plan_approval, execution)
    monkeypatch.setattr(
        "server.project_registry.load_projects",
        lambda: {"p": {"path": str(tmp_path / "repo")}},
    )
    response = client.post(f"{URL}/{route}", json=body)
    return response, runs, provider


def _approve(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: dict[str, Any] | None = None,
    **kw,
):
    body = body or {"auto_restart": True}
    return _post(tmp_path, monkeypatch, "approve-plan", body, **kw)


def _status(spec_dir: Path) -> str | None:
    status: str | None = task_control.read_control(spec_dir).get("status")
    return status


def test_approve_delegates(tmp_path, monkeypatch):
    spec_dir = _delegated(tmp_path)

    response, runs, provider = _approve(tmp_path, monkeypatch)

    assert response.status_code == 200, response.text
    assert response.json()["delegated"] is True
    assert response.json()["autoRestarted"] is False
    assert response.json()["copilotAssigned"] is True
    assert _status(spec_dir) == "backlog"  # not an active status without a run
    provider.assign_to_user.assert_awaited_once_with(1, ["Copilot"])
    assert [run.get("stop_after_planning") for run in runs] == [True]


@pytest.mark.parametrize("answer", ["planning", "started"])
def test_approve_does_not_say_delegated_before_it_is(tmp_path, monkeypatch, answer):
    _delegated(tmp_path)
    outcome = {"status": answer, "copilotAssigned": False}
    monkeypatch.setattr(
        delegation_runner, "run_delegation", AsyncMock(return_value=outcome)
    )
    response, _, _ = _approve(tmp_path, monkeypatch)
    body = response.json()
    assert body["delegated"] is False
    assert body["autoRestarted"] is True  # the portal shows no "not started"
    said = "planning runs first" if answer == "planning" else "already running"
    assert said in body["message"]


def test_approve_of_a_written_plan_starts_no_process(tmp_path, monkeypatch):
    spec_dir = _delegated(tmp_path)
    (spec_dir / "implementation_plan.json").write_text(json.dumps(PLANNED))

    response, runs, provider = _approve(tmp_path, monkeypatch)

    assert response.json()["delegated"] is True, response.text
    assert runs == []
    provider.add_comment.assert_awaited_once()
    assert _status(spec_dir) == "backlog"


def test_approve_keeps_a_409_from_the_delegation(tmp_path, monkeypatch):
    _delegated(tmp_path)
    paused = HTTPException(409, "task is paused: needs_input")
    monkeypatch.setattr(
        delegation_runner, "run_delegation", AsyncMock(side_effect=paused)
    )

    response, _runs, _provider = _approve(tmp_path, monkeypatch)

    assert response.status_code == 409, response.text


def test_approve_leaves_a_missing_backend_to_the_app(tmp_path, monkeypatch):
    _delegated(tmp_path)
    down = BuildBackendUnavailableError("no backend")
    monkeypatch.setattr(
        delegation_runner, "run_delegation", AsyncMock(side_effect=down)
    )

    response, _runs, _provider = _approve(tmp_path, monkeypatch)

    # main.py maps it to 503; this bare app answers its own 500.
    assert response.status_code >= 500, response.text
    assert "delegation failed" not in response.text


def test_approve_does_not_hide_a_failed_delegation_check(tmp_path, monkeypatch):
    _delegated(tmp_path)
    boom = MagicMock(side_effect=RuntimeError("boom"))
    monkeypatch.setattr(delegation_runner, "delegation_issue", boom)

    response, runs, _provider = _approve(tmp_path, monkeypatch)

    assert response.status_code == 500, response.text  # not a 200 doing nothing
    assert runs == []


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ({"status": "in_progress"}, "backlog"),
        ({"status": "in_progress", "review_reason": "needs_input"}, "in_progress"),
        ({"status": "human_review"}, "human_review"),
    ],
)
def test_only_an_idle_in_progress_task_is_parked(tmp_path, before, after):
    spec_dir = _delegated(tmp_path)
    task_control.write_control(spec_dir, **before)

    delegation_runner._park(spec_dir)

    assert _status(spec_dir) == after


def test_recover_does_not_build_a_delegated_task(tmp_path, monkeypatch):
    spec_dir = _delegated(tmp_path)
    (spec_dir / "implementation_plan.json").write_text(json.dumps(PLANNED))

    response, runs, _provider = _post(
        tmp_path, monkeypatch, "recover", {"autoRestart": True}
    )

    assert response.status_code == 200, response.text
    assert runs == []
    assert _status(spec_dir) == "backlog"


REFUSED = "refused"  # ticked, but nothing can be handed over (#2589)


@pytest.mark.parametrize(
    ("provider", "meta", "expected"),
    [
        ("github", {"enableDelegation": True, "githubIssueNumber": "7"}, 7),
        ("gitlab", {"enableDelegation": True, "githubIssueNumber": 7}, 7),
        ("github", {"enableDelegation": True, "githubIssueNumber": "x"}, REFUSED),
        ("github", {"enableDelegation": True, "githubIssueNumber": "²"}, REFUSED),
        ("github", {"enableDelegation": True, "githubIssueNumber": True}, REFUSED),
        ("github", {"githubIssueNumber": 7}, None),
        ("azure_devops", {"enableDelegation": True, "githubIssueNumber": 7}, REFUSED),
    ],
)
def test_delegation_issue(tmp_path, monkeypatch, provider, meta, expected):
    monkeypatch.setattr(auto_fix_service, "get_queue", lambda _p: [])
    (tmp_path / "task_metadata.json").write_text(json.dumps(meta))
    project = {"settings": {"gitProvider": provider}}
    if expected is REFUSED:
        with pytest.raises(delegation_runner.DelegationImpossibleError):
            delegation_runner.delegation_issue("p", project, tmp_path)
        return
    assert delegation_runner.delegation_issue("p", project, tmp_path) == expected


def test_approve_delegates_flags_kept_only_in_requirements(tmp_path, monkeypatch):
    spec_dir = _delegated(tmp_path)  # Auto-Fix writes no task_metadata.json
    flags = {"enableDelegation": True, "githubIssueNumber": 1}
    (spec_dir / "requirements.json").write_text(json.dumps({"metadata": flags}))
    (spec_dir / "task_metadata.json").unlink()

    response, _runs, _provider = _approve(tmp_path, monkeypatch)

    assert response.json()["delegated"] is True, response.text


@pytest.mark.parametrize("state", ["declined", "in_review", "building"])
@pytest.mark.parametrize(
    ("route", "body"),
    [
        ("approve-plan", {"auto_restart": True}),
        ("recover", {"autoRestart": True}),
        ("start", {}),
    ],
)
def test_only_a_closed_delegation_is_built_locally(
    tmp_path, monkeypatch, route, body, state
):
    spec_dir = _delegated(tmp_path)
    (spec_dir / "implementation_plan.json").write_text(json.dumps(PLANNED))
    if route == "start":
        task_control.record_plan_approval(spec_dir, "web_user")
        task_control.write_control(spec_dir, status="backlog", clear_review_reason=True)
    monkeypatch.setattr(
        auto_fix_service,
        "get_queue",
        lambda _p: [{"issueNumber": 1, "specId": SPEC, "status": state}],
    )

    response, runs, provider = _post(tmp_path, monkeypatch, route, body)

    assert response.status_code == 200, response.text
    local = [run for run in runs if not run.get("stop_after_planning")]
    closed = state != "building"
    assert len(local) == (1 if closed else 0)
    if closed:
        provider.assign_to_user.assert_not_awaited()


def test_approve_reports_a_failed_delegation(tmp_path, monkeypatch):
    spec_dir = _delegated(tmp_path)
    events: list[str] = []

    response, runs, _provider = _approve(
        tmp_path, monkeypatch, events=events, side_effect=RuntimeError("boom")
    )
    assert events[-1] == "backlog"  # the live page is told

    assert response.status_code == 500, response.text
    assert "delegation failed" in response.text
    assert _status(spec_dir) == "backlog"  # Start retries it
    assert [run.get("stop_after_planning") for run in runs] == [True]


def test_approve_writes_nothing_when_delegation_cannot_work(tmp_path, monkeypatch):
    spec_dir = _delegated(tmp_path)
    before = task_control.read_control(spec_dir)
    events: list[str] = []

    response, runs, _provider = _approve(
        tmp_path, monkeypatch, events=events, provider_error=ValueError("no token")
    )

    assert response.status_code == 500, response.text
    assert "not approved" in response.text
    assert task_control.read_control(spec_dir) == before
    assert not (spec_dir / "review_state.json").exists()
    assert runs == [] and events == []


@pytest.mark.parametrize(
    ("body", "start_error"),
    [
        ({"auto_restart": True}, RuntimeError("no slot")),
        ({"auto_restart": False}, None),
    ],
)
def test_approve_without_a_run_leaves_no_active_status(
    tmp_path, monkeypatch, body, start_error
):
    spec_dir = _delegated(tmp_path)
    (spec_dir / "task_metadata.json").write_text('{"githubIssueNumber": 1}')
    (spec_dir / "requirements.json").unlink()
    events: list[str] = []

    response, _runs, _provider = _approve(
        tmp_path, monkeypatch, body, start_error=start_error, events=events
    )

    assert response.status_code == 200, response.text
    assert response.json()["autoRestarted"] is False
    assert _status(spec_dir) == "backlog"
    assert events[-1] == "backlog"


def test_approve_does_not_park_a_running_task(tmp_path, monkeypatch):
    spec_dir = _delegated(tmp_path)

    response, _runs, _provider = _approve(
        tmp_path, monkeypatch, {"auto_restart": False}, running=True
    )

    assert response.status_code == 200, response.text
    assert _status(spec_dir) == "in_progress"


def test_approve_still_builds_an_ordinary_task(tmp_path, monkeypatch):
    spec_dir = _delegated(tmp_path)
    (spec_dir / "task_metadata.json").write_text('{"githubIssueNumber": 1}')
    (spec_dir / "requirements.json").unlink()

    response, runs, provider = _approve(tmp_path, monkeypatch)

    assert response.json()["autoRestarted"] is True
    provider.assign_to_user.assert_not_awaited()
    assert [run.get("stop_after_planning") for run in runs] == [None]


class _Exited:
    pid: int | None = None

    stopped_by_user: bool = False
    returncode: int | None = None

    def __init__(self, code: int = 0) -> None:
        self.code = code

    async def wait(self, **_kw: Any) -> int:
        return self.code


@pytest.mark.asyncio
@pytest.mark.parametrize("planned_only", [True, False])
async def test_a_planner_only_run_is_not_continued_or_completed(
    tmp_path, monkeypatch, planned_only
):
    spec_dir = tmp_path / ".aifactory" / "specs" / SPEC
    spec_dir.mkdir(parents=True)
    subtask = {"id": "1", "status": "pending"}
    plan = {"phases": [{"subtasks": [subtask]}]}
    (spec_dir / "implementation_plan.json").write_text(json.dumps(plan))
    service = AgentService()
    restart, record = AsyncMock(), AsyncMock(return_value=True)
    monkeypatch.setattr(service, "start_task_execution", restart)
    monkeypatch.setattr(service, "_update_plan_status", record)
    monkeypatch.setattr(service, "_emit_progress", AsyncMock())
    usage = MagicMock()
    monkeypatch.setattr(completion, "emit_usage_snapshot", usage)
    cmd = ["python", "run.py"] + ["--stop-after-planning"] * planned_only

    await service._monitor_process(
        f"p:{SPEC}", _Exited(), tmp_path, SPEC, cmd, {"A": "1"}
    )

    assert restart.await_count == (0 if planned_only else 1)
    record.assert_not_awaited()  # a continued run records nothing either
    if planned_only:  # no terminal event, so the spend is reported here
        assert usage.call_args.kwargs["status"] == "backlog"


STOPPED = ["python", "spec_runner.py", "--no-build"]
CHAINED = ["python", "spec_runner.py"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("flag", "cmd", "code", "outcome", "note"),
    [
        (True, STOPPED, 0, "delegated", "Delegating issue #1"),
        (True, None, 0, "delegated", "Delegating issue #1"),  # a spec Job
        (True, CHAINED, 0, "built", "turned on after"),  # set while running
        (False, STOPPED, 0, "built", "Not delegated"),  # cleared while running
        (True, STOPPED, 1, "parked", "Spec creation failed"),
    ],
)
async def test_after_spec_creation_exactly_one_happens(  # noqa: PLR0913
    tmp_path, monkeypatch, flag, cmd, code, outcome, note
):
    spec_dir = _delegated(tmp_path)
    if not flag:
        (spec_dir / "task_metadata.json").write_text("{}")
        (spec_dir / "requirements.json").unlink()
    task_control.write_control(spec_dir, status="in_progress")
    service = AgentService()
    service._spec_dirs[f"p:{SPEC}"] = spec_dir
    build, delegate = AsyncMock(), AsyncMock()
    monkeypatch.setattr(service, "start_task_execution", build)
    monkeypatch.setattr(service, "_emit_progress", AsyncMock())
    monkeypatch.setattr(delegation_runner, "run_delegation", delegate)
    monkeypatch.setattr(auto_fix_service, "_provider_for", lambda _p: MagicMock())
    monkeypatch.setattr("server.websockets.events.emit_task_status", AsyncMock())
    monkeypatch.setattr(
        "server.project_registry.load_projects", lambda: {"p": {"path": "x"}}
    )

    proc = _Exited(code)
    proc.pid = 1  # a real process: the spec branch also sees its failure

    await service._monitor_process(
        f"p:{SPEC}", proc, tmp_path / "repo", None, cmd, None
    )

    assert delegate.await_count == (outcome == "delegated")
    assert build.await_count == (outcome == "built")
    if outcome == "parked":
        assert _status(spec_dir) == "backlog"
    assert note in (spec_dir / "task_logs.json").read_text()


@pytest.mark.asyncio
async def test_a_missing_provider_after_spec_creation_parks(tmp_path, monkeypatch):
    spec_dir = _delegated(tmp_path)
    task_control.write_control(spec_dir, status="in_progress")
    service = AgentService()
    build, emit = AsyncMock(), AsyncMock()
    monkeypatch.setattr(service, "start_task_execution", build)
    monkeypatch.setattr(service, "_emit_progress", AsyncMock())
    boom = MagicMock(side_effect=ValueError("no token"))
    monkeypatch.setattr(auto_fix_service, "_provider_for", boom)
    monkeypatch.setattr("server.websockets.events.emit_task_status", emit)

    await service._monitor_process(
        f"p:{SPEC}", _Exited(), tmp_path / "repo", None, STOPPED, None
    )

    build.assert_not_awaited()
    assert _status(spec_dir) == "backlog"
    emit.assert_awaited_with(f"p:{SPEC}", "backlog")


class _AbortedError(Exception):
    """Raised in place of the spawn, once the command is known."""


@pytest.mark.asyncio
async def test_a_task_with_no_status_is_still_announced_as_parked(
    tmp_path, monkeypatch
):
    """Spec creation may rewrite the plan without a status; the page still shows one."""
    spec_dir = _delegated(tmp_path)
    emit = AsyncMock()
    monkeypatch.setattr("server.websockets.events.emit_task_status", emit)

    await delegation_runner.park_and_announce(f"p:{SPEC}", spec_dir)

    emit.assert_awaited_once_with(f"p:{SPEC}", "backlog")


@pytest.mark.asyncio
@pytest.mark.parametrize("delegated", [True, False])
async def test_a_delegated_spec_run_is_told_to_stop(tmp_path, monkeypatch, delegated):
    spec_dir = _delegated(tmp_path)
    if not delegated:
        (spec_dir / "task_metadata.json").write_text("{}")
        (spec_dir / "requirements.json").unlink()
    service = AgentService()
    spawn_exec = AsyncMock(side_effect=_AbortedError)
    monkeypatch.setattr(
        project_settings_store, "get_settings", AsyncMock(return_value={})
    )
    monkeypatch.setattr("asyncio.create_subprocess_exec", spawn_exec)
    monkeypatch.setattr(service, "_kubejob_backend_enabled", lambda: False)
    monkeypatch.setattr(
        service, "_resolve_claude_token_pooled", lambda _t: (None, None, None)
    )
    monkeypatch.setattr(
        "server.project_registry.load_projects", lambda: {"p": {"path": "x"}}
    )

    with pytest.raises(_AbortedError):
        await service.start_spec_creation(f"p:{SPEC}", tmp_path / "repo", "t", "d")

    assert ("--no-build" in spawn_exec.await_args_list[-1].args) is delegated


@pytest.mark.asyncio
@pytest.mark.parametrize("retry", ["model", "profile"])
async def test_a_retried_run_keeps_its_command(tmp_path, monkeypatch, retry):
    service = AgentService()
    task_id = f"p:{SPEC}"
    cmd = ["python", "run.py", "--stop-after-planning"]
    again = AsyncMock()
    monkeypatch.setattr(service, "_monitor_process", again)
    monkeypatch.setattr(service, "_process_output", AsyncMock())
    monkeypatch.setattr(service, "_emit_progress", AsyncMock())
    new_proc = AsyncMock(return_value=MagicMock())
    if retry == "model":
        service._task_profiles[task_id] = {"model": "gpt-5", "attempt": 1}
        monkeypatch.setattr(service, "_retry_task_with_fallback_model", new_proc)
    else:
        service._task_profiles[task_id] = {"profileId": "a", "attempt": 1}
        service._task_rate_limits[task_id] = True
        monkeypatch.setattr(service, "_should_retry_with_failover", lambda: True)
        monkeypatch.setattr(service, "_retry_task_with_profile", new_proc)

    await monitor_process(service, task_id, _Exited(1), tmp_path, SPEC, cmd, {"A": "1"})
    await asyncio.sleep(0)

    assert again.call_args.kwargs == {"cmd": cmd, "env": None}


@pytest.mark.asyncio
async def test_a_planner_run_on_a_failed_plan_is_not_announced(tmp_path, monkeypatch):
    spec_dir = tmp_path / ".aifactory" / "specs" / SPEC
    spec_dir.mkdir(parents=True)
    plan = {"phases": [{"subtasks": [{"id": "1", "status": "failed"}]}]}
    (spec_dir / "implementation_plan.json").write_text(json.dumps(plan))
    service = AgentService()
    service._task_user_ids[f"p:{SPEC}"] = "u"
    monkeypatch.setattr(service, "_emit_progress", AsyncMock())
    monkeypatch.setattr(completion, "emit_usage_snapshot", MagicMock())
    notify = AsyncMock()
    monkeypatch.setattr(notification_service, "notify", notify)
    cmd = ["python", "run.py", "--stop-after-planning"]

    await service._monitor_process(f"p:{SPEC}", _Exited(), tmp_path, SPEC, cmd, None)

    notify.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_planner_run_is_still_recorded(tmp_path, monkeypatch):
    service = AgentService()
    record = AsyncMock(return_value=True)
    monkeypatch.setattr(service, "_update_plan_status", record)
    monkeypatch.setattr(service, "_emit_progress", AsyncMock())
    cmd = ["python", "run.py", "--stop-after-planning"]

    await service._monitor_process(
        f"p:{SPEC}", _Exited(1), tmp_path, SPEC, cmd, {"A": "1"}
    )

    record.assert_awaited()


@pytest.mark.parametrize("route", ["start", "approve-plan"])
def test_the_route_says_why_when_the_planner_wrote_no_plan(
    tmp_path, monkeypatch, route
):
    _delegated(tmp_path)
    monkeypatch.setattr(sys.modules[__name__], "_planner_writes", lambda _kw: None)
    body = {"auto_restart": True} if route == "approve-plan" else {}

    response, _runs, provider = _post(tmp_path, monkeypatch, route, body)

    assert response.status_code == 502, response.text
    assert "ot delegated" in response.json()["detail"]
    provider.assign_to_user.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("stopped", [False, True], ids=["failed", "stopped_exit_0"])
async def test_a_failed_planners_plan_is_not_reused(tmp_path, monkeypatch, stopped):
    """#2555: set aside before the monitor's retry or stop, in both copies."""
    main = tmp_path / ".aifactory" / "specs" / SPEC
    work = tmp_path / ".aifactory" / "worktrees" / "tasks" / SPEC
    work = work / ".aifactory" / "specs" / SPEC
    for spec_dir in (main, work):
        spec_dir.mkdir(parents=True)
        plan = {"feature": "f", "phases": [{"subtasks": [{"id": "1"}]}]}
        (spec_dir / "implementation_plan.json").write_text(json.dumps(plan))
    service = AgentService()
    task_id = f"p:{SPEC}"
    service._task_profiles[task_id] = {"model": "gpt-5", "attempt": 1}
    seen: list[dict[str, Any]] = []

    async def retry(*_a: object, **_k: object) -> None:
        seen.extend(
            json.loads((d / "implementation_plan.json").read_text())
            for d in (main, work)
        )

    monkeypatch.setattr(service, "_retry_task_with_fallback_model", retry)
    monkeypatch.setattr(service, "_update_plan_status", AsyncMock())
    monkeypatch.setattr(service, "_emit_progress", AsyncMock())
    monkeypatch.setattr(completion, "emit_usage_snapshot", MagicMock())
    cmd = ["python", "run.py", "--stop-after-planning"]

    proc = _Exited(0 if stopped else 1)
    proc.stopped_by_user = stopped
    await service._monitor_process(task_id, proc, tmp_path, SPEC, cmd, {"A": "1"})

    assert [(p["feature"], p["phases"]) for p in seen] == (
        [] if stopped else [("f", [])] * 2
    )
    for spec_dir in (main, work):
        assert (spec_dir / "implementation_plan.failed.json").exists()


def _planned(tmp_path: Path) -> Path:
    spec_dir = tmp_path / ".aifactory" / "specs" / SPEC
    spec_dir.mkdir(parents=True)
    plan = {"phases": [{"subtasks": [{"id": "1"}]}]}
    (spec_dir / "implementation_plan.json").write_text(json.dumps(plan))
    return spec_dir


@pytest.mark.asyncio
async def test_a_stopped_planners_plan_is_gone_when_stop_returns(tmp_path, monkeypatch):
    """#2555: the next Start may come before the monitor has finished."""
    spec_dir = _planned(tmp_path)
    service = AgentService()
    task_id = f"p:{SPEC}"
    exited = asyncio.Event()

    class _Running(_Exited):
        async def wait(self, **_kw: Any) -> int:
            await exited.wait()
            return self.code

    proc = _Running()

    async def stop(_proc: object) -> None:
        proc.returncode = 0
        exited.set()

    async def slow_sync(*_a: object) -> None:
        await asyncio.sleep(30)

    monkeypatch.setattr(service, "_stop_process", stop)
    monkeypatch.setattr(service, "_sync_worktree_files", slow_sync)
    monkeypatch.setattr(service, "_update_plan_status", AsyncMock())
    monkeypatch.setattr(service, "_emit_progress", AsyncMock())
    monkeypatch.setattr(service, "_safe_emit_task_status", AsyncMock())
    monkeypatch.setattr(service, "_drain_queue", AsyncMock())
    service.running_tasks[task_id] = proc
    service._spec_dirs[task_id] = spec_dir
    cmd = ["python", "run.py", "--stop-after-planning"]
    monitor = asyncio.create_task(
        service._monitor_process(task_id, proc, tmp_path, SPEC, cmd, None)
    )
    await asyncio.sleep(0.05)

    assert await service.stop_task(task_id)
    plan = json.loads((spec_dir / "implementation_plan.json").read_text())
    monitor.cancel()

    assert plan["phases"] == []


@pytest.mark.asyncio
async def test_a_stopped_planning_jobs_plan_is_set_aside(tmp_path, monkeypatch):
    spec_dir = _planned(tmp_path)
    task_control.record_delegation(spec_dir, 7)
    monkeypatch.setattr(delegation_runner, "_job_spec_dir", lambda _j: spec_dir)
    service = AgentService()
    monkeypatch.setattr(service, "_kubejob_backend_enabled", lambda: True)
    monkeypatch.setattr(service, "_stop_kubejob_build", AsyncMock(return_value=True))

    assert await service.stop_task(f"p:{SPEC}")

    plan = json.loads((spec_dir / "implementation_plan.json").read_text())
    assert plan["phases"] == []
    assert (spec_dir / "implementation_plan.failed.json").exists()
