"""A planner that failed posts and assigns nothing (#2555). Fake planner and provider."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "apps" / "web-server"))
sys.path.insert(0, str(Path(__file__).parent.parent / "apps" / "backend"))

from fastapi import HTTPException
from server.services import auto_fix_service, delegation_runner, task_control
from server.websockets import events

SPEC = "001-gh7-x"
TASK = f"p:{SPEC}"
PLAN = {"phases": [{"subtasks": [{"id": "1", "description": "do it"}]}]}


class _Proc:
    pid = None  # no real process to walk

    def __init__(self, code: int = 0, hang: bool = False) -> None:
        self.returncode, self.hang, self.killed = code, hang, False
        self.gate = asyncio.Event()
        if not hang:
            self.gate.set()

    async def wait(self) -> int:
        await self.gate.wait()
        return self.returncode

    def kill(self) -> None:
        self.killed, self.returncode = True, -9
        self.gate.set()


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    spec_dir = tmp_path / ".aifactory" / "specs" / SPEC
    spec_dir.mkdir(parents=True)
    (spec_dir / "spec.md").write_text("# x\n")
    svc = SimpleNamespace(
        running_tasks={},
        _task_profiles={},
        _kubejob_backend_enabled=lambda: False,
        _kill_group=lambda proc: proc.kill(),
        starts=[],
        procs=[],  # what the next starts return
        on_exit=[],  # what the monitor does after each process
    )

    async def monitor(proc: _Proc) -> None:
        await proc.wait()
        await asyncio.sleep(0.02)  # the copy back comes after the exit
        then = svc.on_exit.pop(0) if svc.on_exit else None
        svc.running_tasks.pop(TASK, None)
        if then:
            then()

    def run(proc: _Proc) -> None:
        svc.running_tasks[TASK] = proc
        svc.monitor = asyncio.get_running_loop().create_task(monitor(proc))

    async def start(**_kw: object) -> object:
        if TASK in svc.running_tasks:
            raise ValueError(f"Task {TASK} is already running")
        svc.starts.append(_kw)
        proc = svc.procs.pop(0)
        if proc is not None:
            run(proc)
        return proc

    svc.start_task_execution, svc.run = start, run
    monkeypatch.setattr("server.services.agent_service.get_agent_service", lambda: svc)
    monkeypatch.setattr(events, "emit_task_status", AsyncMock())
    monkeypatch.setattr(events, "broadcast_event", AsyncMock())
    monkeypatch.setattr(auto_fix_service, "mark_delegated", Mock())
    provider = SimpleNamespace(
        fetch_comments=AsyncMock(return_value=[]),
        add_comment=AsyncMock(),
        assign_to_user=AsyncMock(),
    )

    def plan(content: object = PLAN) -> None:
        (spec_dir / "implementation_plan.json").write_text(json.dumps(content))

    async def delegate() -> object:
        try:
            return await delegation_runner.run_delegation(
                project_id="p",
                project_path=tmp_path,
                spec_id=SPEC,
                issue_number=7,
                provider=provider,
            )
        except Exception as exc:  # noqa: BLE001 - the tests look at what was sent
            return exc

    return SimpleNamespace(
        svc=svc, p=provider, spec=spec_dir, plan=plan, delegate=delegate
    )


def _posted(env: SimpleNamespace, times: int) -> None:
    assert env.p.add_comment.await_count == times
    assert env.p.assign_to_user.await_count == times


def _log(env: SimpleNamespace) -> str:
    path = env.spec / "task_logs.json"
    return path.read_text() if path.exists() else ""


@pytest.mark.parametrize(
    ("code", "content"),
    [(1, None), (0, None), (0, {"phases": []}), (1, PLAN)],
    ids=["crashed", "session_failed_exit_0", "empty_plan", "crashed_with_plan"],
)
async def test_a_failed_planner_sends_nothing_and_can_be_retried(
    env, code: int, content: object
) -> None:
    env.svc.procs = [_Proc(code), _Proc()]
    env.svc.on_exit = [(lambda: env.plan(content)) if content else None]
    await env.delegate()
    _posted(env, 0)
    assert "Not delegated" in _log(env)

    env.plan({"phases": []})
    env.svc.on_exit = [env.plan]
    await env.delegate()
    _posted(env, 1)


async def test_a_planner_over_its_time_limit_is_killed_and_not_retried(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(delegation_runner, "PLANNER_TIMEOUT_SECONDS", 0.05)
    proc = _Proc(hang=True)
    env.svc.procs, env.svc.on_exit = [proc], [env.plan]
    await env.delegate()
    assert proc.killed
    _posted(env, 0)
    # The monitor retries a failed run on attempt 1 only.
    assert env.svc._task_profiles[TASK]["attempt"] == 2


async def test_the_plan_copied_back_after_the_exit_is_posted(env) -> None:
    env.svc.procs, env.svc.on_exit = [_Proc()], [env.plan]
    await env.delegate()
    _posted(env, 1)
    assert "do it" in env.p.add_comment.await_args.args[1]


@pytest.mark.parametrize("code", [0, 1])
async def test_the_monitors_retry_is_the_run_that_counts(env, code: int) -> None:
    retry = _Proc(code, hang=True)  # a real run outlives the 0.1 s poll
    env.svc.procs = [_Proc(1)]

    def relaunch() -> None:
        env.svc.on_exit = [env.plan]
        env.svc.run(retry)
        asyncio.get_running_loop().call_later(0.3, retry.gate.set)

    env.svc.on_exit = [relaunch]
    await env.delegate()
    _posted(env, 1 if code == 0 else 0)


async def test_a_queued_planner_sends_nothing(env) -> None:
    env.svc.procs = [None]  # no free build slot
    result = await env.delegate()
    _posted(env, 0)
    assert "build slot" in str(result)


async def test_a_planner_started_from_the_queue_is_not_posted_mid_run(env) -> None:
    env.plan()  # the monitor's periodic copy: the planner has not finished
    env.svc.running_tasks[TASK] = _Proc(hang=True)
    result = await env.delegate()
    assert result["status"] == "planning"
    assert not env.svc.starts
    _posted(env, 0)


async def test_a_planner_paused_for_a_person_is_not_a_failure(env) -> None:
    env.svc.procs = [_Proc()]
    env.svc.on_exit = [
        lambda: task_control.write_control(
            env.spec, status="human_review", review_reason="needs_input"
        )
    ]
    result = await env.delegate()
    assert isinstance(result, HTTPException) and result.status_code == 409
    assert "Not delegated" not in _log(env)
    _posted(env, 0)


@pytest.mark.parametrize("code", [0, 1])
async def test_a_second_click_waits_for_the_running_planner(env, code: int) -> None:
    proc = _Proc(code, hang=True)
    env.svc.procs, env.svc.on_exit = [proc], [env.plan]
    first = asyncio.create_task(env.delegate())
    await asyncio.sleep(0.02)
    env.plan()  # the monitor's periodic copy: the planner has not finished
    second = asyncio.create_task(env.delegate())
    await asyncio.sleep(0.02)
    proc.gate.set()
    await asyncio.gather(first, second)
    assert len(env.svc.starts) == 1
    _posted(env, 1 if code == 0 else 0)


async def test_a_second_click_while_the_planning_job_runs_posts_nothing(env) -> None:
    task_control.record_delegation(env.spec, 7)
    env.svc._kubejob_backend_enabled = lambda: True
    env.svc._active_job_ids = AsyncMock(return_value={TASK})
    env.plan()  # pulled from the running Job
    result = await env.delegate()
    assert result["status"] == "planning"
    assert not env.svc.starts
    _posted(env, 0)


async def test_a_stopped_planner_that_exits_0_sends_nothing(env) -> None:
    proc = _Proc(0)
    proc.stopped_by_user = True
    env.svc.procs, env.svc.on_exit = [proc], [env.plan]
    await env.delegate()
    _posted(env, 0)
    assert "was stopped" in _log(env)


async def test_a_timeout_kills_the_group_and_the_setsid_child(
    env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server.services.agent_service import AgentService

    monkeypatch.setattr(delegation_runner, "PLANNER_TIMEOUT_SECONDS", 1)
    env.svc._kill_group = AgentService._kill_group
    pids = tmp_path / "pids"
    script = (
        f"(sleep 30 & echo $! >> {pids}); "  # orphaned: only the group kill has it
        f"setsid sleep 30 & echo $! >> {pids}; wait"
    )
    proc = await asyncio.create_subprocess_exec(
        "bash", "-c", script, start_new_session=True
    )
    env.svc.procs = [proc]
    await env.delegate()
    await asyncio.sleep(0.2)
    children = [int(pid) for pid in pids.read_text().split()]
    assert len(children) == 2
    assert not [pid for pid in children if _alive(pid)]
    _posted(env, 0)


def _alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rpartition(")")[2].split()[0] != "Z"


@pytest.mark.parametrize("root", [None, Path("/nonexistent")])
def test_setting_a_plan_aside_never_raises(root: Path | None) -> None:
    delegation_runner.discard_failed_plan(root, SPEC)


def test_the_auto_fix_start_route_answers_502(monkeypatch) -> None:
    from server.routes import auto_fix

    monkeypatch.setattr(
        auto_fix_service,
        "start_auto_fix",
        AsyncMock(side_effect=delegation_runner.PlannerFailedError("boom")),
    )
    with pytest.raises(HTTPException) as err:
        asyncio.run(auto_fix.start_auto_fix_one("p", 7, None))
    assert (err.value.status_code, err.value.detail) == (502, "Not delegated: boom")


@pytest.mark.parametrize("failed", [None, "planner timed out"])
async def test_a_planning_job_without_a_good_plan_sends_nothing(
    env, monkeypatch: pytest.MonkeyPatch, failed: str | None
) -> None:
    task_control.record_delegation(env.spec, 7)
    monkeypatch.setattr(delegation_runner, "delegation_issue", lambda *_a: 7)
    monkeypatch.setattr(delegation_runner, "_job_spec_dir", lambda _j: env.spec)
    monkeypatch.setattr("server.project_registry.load_projects", lambda: {"p": {}})
    monkeypatch.setattr(auto_fix_service, "_provider_for", lambda _p: env.p)
    if failed:
        env.plan()  # a failed Job may leave a partial plan behind
    with contextlib.suppress(TypeError):  # old code has no ``failed``
        kwargs = {"failed": failed} if failed else {}
        await delegation_runner.continue_delegation(TASK, **kwargs)
    _posted(env, 0)
    assert "Not delegated" in _log(env)
    # Set aside, so the next Start runs a planner again.
    assert not delegation_runner._has_subtasks(env.spec)
    assert (env.spec / "implementation_plan.failed.json").exists() is bool(failed)


async def test_auto_fix_marks_the_queue_item_failed(
    env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_delegation_v1b import _make_project_layout

    path = _make_project_layout(tmp_path / "af", enable_delegation=True)
    next(path.rglob("implementation_plan.json")).write_text("{}")
    project = {"path": str(path), "settings": {"gitProvider": "github"}}
    monkeypatch.setattr(
        "server.project_registry.load_projects", lambda: {"proj-1": project}
    )
    monkeypatch.setattr(auto_fix_service, "_provider_for", lambda _p: env.p)
    env.svc.is_queued_anywhere = AsyncMock(return_value=False)
    env.svc.claim_fixer = AsyncMock(return_value=AsyncMock())
    env.svc.procs = [_Proc(1)]
    items: list[dict] = []
    monkeypatch.setattr(
        auto_fix_service, "_upsert_queue_item", lambda _p, item: items.append(item)
    )
    with pytest.raises(delegation_runner.PlannerFailedError):
        await auto_fix_service.start_auto_fix("proj-1", 42)
    _posted(env, 0)
    assert items[-1]["status"] == "failed"
    assert "exited with code 1" in items[-1]["error"]


async def test_a_failed_planning_job_fails_the_auto_fix_item(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_control.record_delegation(env.spec, 7)
    monkeypatch.setattr(delegation_runner, "delegation_issue", lambda *_a: 7)
    monkeypatch.setattr(delegation_runner, "_job_spec_dir", lambda _j: env.spec)
    monkeypatch.setattr("server.project_registry.load_projects", lambda: {"p": {}})
    monkeypatch.setattr(auto_fix_service, "_provider_for", lambda _p: env.p)
    item = {"issueNumber": 7, "specId": SPEC, "status": "planning"}
    saved: list[dict] = []
    monkeypatch.setattr(auto_fix_service, "get_queue", lambda _p: [item])
    monkeypatch.setattr(
        auto_fix_service, "_upsert_queue_item", lambda _p, new: saved.append(new)
    )
    await delegation_runner.continue_delegation(TASK, failed="timed out")
    assert [(i["status"], i["error"]) for i in saved] == [("failed", "timed out")]
