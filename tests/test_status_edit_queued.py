"""#2442: moving a queued card out of in_progress takes it out of the queue."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

_ROOT = Path(__file__).parent.parent
for _p in (_ROOT / "apps" / "web-server", _ROOT / "apps" / "backend", _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from agents.questions import write_question  # noqa: E402
from review.state import ReviewState  # noqa: E402
from server.routes import (  # noqa: E402
    execution,
    plan_approval,
    questions,
    task_service,
    tasks,
    worktree_merge,
)
from server.services import (  # noqa: E402
    copilot_dispatch_service,
    delegation_runner,
    question_answers,
    task_control,
)
from test_stop_queued_task import (  # noqa: E402,F401 - shared fixtures
    ACCESS,
    TASK,
    _finish_first,
    _queue_second,
    _service,
    factory,
    spec,
)


@pytest.fixture(autouse=True)
def execution_registry(monkeypatch, spec):
    registry = {"proj": {"path": str(spec.parent.parent.parent)}}
    for module in (execution, plan_approval, task_service, worktree_merge):
        monkeypatch.setattr(module, "load_projects", lambda: registry)


async def _patch(status: str) -> None:
    await tasks.update_task_status(
        TASK, tasks.TaskStatusUpdate(status=status, force=True), ACCESS
    )


async def _put(status: str) -> None:
    await tasks.update_task(TASK, tasks.TaskUpdate(status=status), ACCESS)


async def _recover(status: str) -> None:
    await execution.recover_task(
        TASK,
        execution.RecoverTaskRequest(targetStatus=status, autoRestart=False),
        ACCESS,
    )


@pytest.mark.parametrize("durable", [False, True])
@pytest.mark.parametrize("move", [_patch, _put, _recover])
@pytest.mark.parametrize("column", ["backlog", "human_review"])
async def test_moving_a_queued_card_dequeues_it(
    monkeypatch, spec, factory, durable, move, column
):
    service, spawned = _service(monkeypatch, factory if durable else None)
    await _queue_second(service, spec)

    await move(column)
    await _finish_first(service)

    assert TASK not in spawned
    assert task_control.read_control(spec)["status"] == column


@pytest.mark.parametrize("column", ["ai_review", "done"])
async def test_other_columns_dequeue_too(monkeypatch, spec, column):
    service, spawned = _service(monkeypatch)
    await _queue_second(service, spec)

    await _patch(column)
    await _finish_first(service)

    assert TASK not in spawned


@pytest.mark.parametrize("durable", [False, True])
@pytest.mark.parametrize("move", [_patch, _put, _recover])
async def test_in_progress_keeps_the_place_and_stays_queued(
    monkeypatch, spec, factory, durable, move
):
    """A queued card never reads as in_progress: the stale reaper skips queued."""
    service, spawned = _service(monkeypatch, factory if durable else None)
    await _queue_second(service, spec)

    await move("in_progress")
    assert task_control.read_control(spec)["status"] == "queued"
    await _finish_first(service)

    assert TASK in spawned


async def test_recover_restart_at_the_cap_reads_as_queued(monkeypatch, spec):
    service, _ = _service(monkeypatch)
    await _queue_second(service, spec)

    result = await execution.recover_task(
        TASK,
        execution.RecoverTaskRequest(targetStatus="backlog", autoRestart=True),
        ACCESS,
    )

    assert result["data"]["newStatus"] == "queued"
    assert service.is_queued(TASK)
    assert task_control.read_control(spec)["status"] == "queued"


async def _start() -> dict:
    request = SimpleNamespace(state=SimpleNamespace(), headers={})
    return await execution.start_task(
        TASK, execution.StartTaskRequest(), request, ACCESS
    )


async def _reject() -> None:
    await plan_approval.reject_plan(TASK, plan_approval.RejectPlanRequest(), ACCESS)


async def _approve(auto_restart: bool) -> dict:
    return await plan_approval.approve_plan(
        TASK, plan_approval.ApprovePlanRequest(auto_restart=auto_restart), ACCESS
    )


async def _merge() -> None:
    await worktree_merge.merge_worktree(TASK, None, ACCESS)


def _copilot(monkeypatch, fails: bool = False) -> list[int]:
    """Fake every outside call of dispatch-to-copilot."""
    handed: list[int] = []

    class Service:
        def dispatch(self, _repo: str, issue: int) -> dict:
            if fails:
                raise RuntimeError("gh said no")
            handed.append(issue)
            return {"agent_handle": "copilot", "dispatched_at": "now"}

    async def watch(**_kw: object) -> None:
        return None

    for name, value in (
        ("is_dispatch_enabled", lambda: True),
        ("CopilotDispatchService", Service),
        ("watch_for_copilot_pr", watch),
    ):
        monkeypatch.setattr(copilot_dispatch_service, name, value)
    repo = execution._github_repo_identity("o/r")
    monkeypatch.setattr(execution, "_bound_github_repo", lambda _p: repo)
    monkeypatch.setattr(execution, "project_github_token", lambda _p: nullcontext())
    monkeypatch.setattr(execution, "spawn", lambda coro: coro.close())
    return handed


async def _dispatch() -> None:
    await execution.dispatch_task_to_copilot(
        TASK,
        execution.CopilotDispatchRequest(
            repo_full_name="o/r", issue_number=7, fallback_to_local=False
        ),
        ACCESS,
    )


def _snapshot(spec: Path) -> dict:
    files = {p.name: p.read_bytes() for p in spec.iterdir() if p.is_file()}
    return {"files": files, "control": task_control.read_control(spec)}


_PLAN = '{"phases": [{"subtasks": [{"id": "1", "status": "pending"}]}]}'


@pytest.mark.parametrize("durable", [False, True])
@pytest.mark.parametrize("shape", ["plan", "no plan", "delegated", "review"])
async def test_start_on_a_queued_task_says_queued(
    monkeypatch, spec, factory, durable, shape
):
    """The board patches in_progress, starts, and patches back if Start fails."""
    service, spawned = _service(monkeypatch, factory if durable else None)
    await _queue_second(service, spec)
    (spec / "requirements.json").write_text('{"title": "t", "description": "d"}')
    if shape != "no plan":
        (spec / "implementation_plan.json").write_text(_PLAN)
    if shape == "delegated":
        monkeypatch.setattr(delegation_runner, "delegation_issue", lambda *_a: 7)
    if shape == "review":
        (spec / "task_metadata.json").write_text('{"requireReviewBeforeCoding": true}')
    await _patch("in_progress")
    before = _snapshot(spec)

    result = await _start()

    assert result["status"] == "queued"
    assert _snapshot(spec) == before
    await _finish_first(service)
    assert TASK in spawned


@pytest.mark.parametrize("move", [_patch, _put, _recover])
async def test_an_unreadable_queue_writes_nothing_for_in_progress(
    monkeypatch, spec, factory, move
):
    """A guess of "queued" would write over a task that was never queued."""
    service, _ = _service(monkeypatch, factory)
    (spec / "implementation_plan.json").write_text(_PLAN)
    task_control.write_control(spec, status="backlog")
    monkeypatch.setattr(service._store(), "get_state", _down)
    before = _snapshot(spec)

    with pytest.raises(HTTPException) as err:
        await move("in_progress")

    assert err.value.status_code == 503
    assert _snapshot(spec) == before


async def test_start_with_an_unreadable_queue_writes_nothing(
    monkeypatch, spec, factory
):
    service, _ = _service(monkeypatch, factory)
    await _queue_second(service, spec)
    monkeypatch.setattr(service._store(), "get_state", _down)
    before = _snapshot(spec)

    with pytest.raises(HTTPException) as err:
        await _start()

    assert err.value.status_code == 503
    assert _snapshot(spec) == before


async def _down(*_a: object) -> None:
    raise OSError("store down")


async def _put_with_title(status: str) -> None:
    update = tasks.TaskUpdate(status=status, title="New", description="New text")
    await tasks.update_task(TASK, update, ACCESS)


@pytest.mark.parametrize(
    "edit",
    [
        lambda: _patch("backlog"),
        lambda: _put_with_title("backlog"),
        lambda: _recover("backlog"),
        _reject,
        _merge,
    ],
    ids=["patch", "put", "recover", "reject", "merge"],
)
async def test_unreadable_queue_refuses_the_edit(monkeypatch, spec, factory, edit):
    service, _ = _service(monkeypatch, factory)
    await _queue_second(service, spec)
    (spec / "implementation_plan.json").write_text(_PLAN)
    (spec / "spec.md").write_text("# Old\n\nOld text\n")
    _stub_merge(monkeypatch, pr_merged=True)
    handed = _copilot(monkeypatch)
    monkeypatch.setattr(service._store(), "remove_queued", _down)
    before = _snapshot(spec)

    with pytest.raises(HTTPException) as err:
        await edit()

    assert err.value.status_code == 503
    assert _snapshot(spec) == before
    assert handed == []


@pytest.mark.parametrize("move", [_patch, _put_with_title])
async def test_refused_done_keeps_the_place(monkeypatch, spec, move):
    service, _ = _service(monkeypatch)
    await _queue_second(service, spec)
    (spec / "implementation_plan.json").write_text(
        '{"phases": [{"subtasks": [{"id": "1", "status": "pending"}]}]}'
    )
    (spec / "spec.md").write_text("# Old\n\nOld text\n")

    with pytest.raises(HTTPException) as err:
        if move is _patch:  # _patch forces; a person's "done" does not
            await tasks.update_task_status(
                TASK, tasks.TaskStatusUpdate(status="done"), ACCESS
            )
        else:
            await move("done")

    assert err.value.status_code == 400
    assert service.is_queued(TASK)
    assert (spec / "spec.md").read_text().startswith("# Old")


async def test_rejecting_the_plan_dequeues(monkeypatch, spec):
    service, spawned = _service(monkeypatch)
    await _queue_second(service, spec)

    await plan_approval.reject_plan(TASK, plan_approval.RejectPlanRequest(), ACCESS)
    await _finish_first(service)

    assert TASK not in spawned


def _stub_merge(monkeypatch, pr_merged: bool) -> None:
    monkeypatch.setattr(
        worktree_merge,
        "resolve_task_branch_fetching",
        lambda **_kw: ("aifactory/002-queued", None),
    )
    monkeypatch.setattr(
        worktree_merge,
        "merge_pull_request",
        lambda *_a, **_kw: (pr_merged, "merged" if pr_merged else None),
    )


@pytest.mark.parametrize("pr_merged", [True, False])  # the PR and the local path
async def test_merge_dequeues(monkeypatch, spec, pr_merged):
    service, spawned = _service(monkeypatch)
    await _queue_second(service, spec)
    # Unlike a board move, a merge writes no web_user status that would drop it.
    task_control.record_delegation(spec, 7)
    _stub_merge(monkeypatch, pr_merged)

    await worktree_merge.merge_worktree(TASK, None, ACCESS)
    await _finish_first(service)

    assert TASK not in spawned
    assert "delegation" not in task_control.read_control(spec)


@pytest.mark.parametrize("durable", [False, True])
async def test_dispatch_to_copilot_refuses_a_queued_task(
    monkeypatch, spec, factory, durable
):
    """#2533: the queued build keeps its place; nothing is handed over."""
    service, spawned = _service(monkeypatch, factory if durable else None)
    await _queue_second(service, spec)
    handed = _copilot(monkeypatch)

    with pytest.raises(HTTPException) as err:
        await _dispatch()
    await _finish_first(service)

    assert err.value.status_code == 409
    assert handed == []
    assert TASK in spawned


async def test_a_failed_dispatch_leaves_the_card_in_backlog(monkeypatch, spec):
    service, spawned = _service(monkeypatch)
    task_control.write_control(spec, status="backlog")
    _copilot(monkeypatch, fails=True)

    with pytest.raises(HTTPException) as err:
        await _dispatch()

    assert err.value.status_code == 502
    assert task_control.read_control(spec)["status"] == "backlog"
    assert spawned == []
    assert not await service.fixer_works(TASK)


# -- real ordering with the queue drain ---------------------------------------


def _assert_only_the_drain_wrote(spec, before):
    """The drain stores in_progress (#2476); the refused Recover writes nothing."""
    after = _snapshot(spec)
    plan = "implementation_plan.json"
    assert after["files"][plan] == before["files"][plan]
    assert after["control"]["status"] == "in_progress"


async def test_recover_while_the_drain_is_starting_it_is_refused(monkeypatch, spec):
    """One replica: the task is popped from the queue, not yet in running_tasks."""
    gate = asyncio.Event()
    service, spawned = _service(monkeypatch, gate=gate)
    await _queue_second(service, spec)
    (spec / "implementation_plan.json").write_text(_PLAN)
    before = _snapshot(spec)
    drain = asyncio.create_task(_finish_first(service))
    await asyncio.sleep(0.05)

    recover = asyncio.create_task(_recover("backlog"))
    await asyncio.sleep(0.05)
    gate.set()
    await drain

    with pytest.raises(HTTPException) as err:
        await recover
    assert err.value.status_code == 409
    _assert_only_the_drain_wrote(spec, before)
    assert TASK in spawned


async def _two_replicas(monkeypatch, spec, factory):
    """A holds the slot and drains; B (the current service) gets the request."""
    first, spawned = _service(monkeypatch, factory)
    await _queue_second(first, spec)
    second, _ = _service(monkeypatch, factory)
    (spec / "implementation_plan.json").write_text(_PLAN)
    return first, spawned, second


async def test_edit_on_another_replica_dequeues(monkeypatch, spec, factory):
    first, spawned, _ = await _two_replicas(monkeypatch, spec, factory)

    await _patch("backlog")
    await _finish_first(first)

    assert TASK not in spawned


async def test_recover_while_another_replica_drains_it_is_refused(
    monkeypatch, spec, factory
):
    first, spawned, second = await _two_replicas(monkeypatch, spec, factory)
    store = second._store()
    real_remove = store.remove_queued

    async def drained_first(job_id: str) -> bool:
        await _finish_first(first)
        return await real_remove(job_id)

    monkeypatch.setattr(store, "remove_queued", drained_first)
    before = _snapshot(spec)

    with pytest.raises(HTTPException) as err:
        await _recover("backlog")

    assert err.value.status_code == 409
    _assert_only_the_drain_wrote(spec, before)
    assert TASK in spawned


@pytest.mark.parametrize("move", [_patch, _put, _recover])
async def test_in_progress_never_writes_over_a_drained_build(
    monkeypatch, spec, factory, move
):
    """Replica A starts the build right after B has read it as queued."""
    first, spawned, second = await _two_replicas(monkeypatch, spec, factory)
    store = second._store()
    real_get = store.get_state

    async def read_then_drain(job_id: str):
        state = await real_get(job_id)
        if TASK not in spawned:
            await _finish_first(first)
            task_control.write_control(
                spec, status="in_progress", updated_by="the_build"
            )
        return state

    monkeypatch.setattr(store, "get_state", read_then_drain)

    await move("in_progress")

    control = task_control.read_control(spec)
    assert TASK in spawned
    assert (control["status"], control["updatedBy"]) == ("in_progress", "the_build")


async def test_recover_to_queued_keeps_the_place(monkeypatch, spec):
    service, _ = _service(monkeypatch)
    await _queue_second(service, spec)
    (spec / "implementation_plan.json").write_text(_PLAN)
    before = _snapshot(spec)

    await _recover("queued")

    assert service.is_queued(TASK)
    assert _snapshot(spec) == before


@pytest.mark.parametrize("durable", [False, True])
@pytest.mark.parametrize("delegated", [False, True])
@pytest.mark.parametrize("auto_restart", [False, True])
async def test_approving_a_queued_task_keeps_it_queued(
    monkeypatch, spec, factory, auto_restart, delegated, durable
):
    service, spawned = _service(monkeypatch, factory if durable else None)
    await _queue_second(service, spec)
    (spec / "implementation_plan.json").write_text(_PLAN)
    handed_over: list[str] = []

    async def delegate(**kwargs) -> dict:
        handed_over.append(kwargs["spec_id"])
        return {"status": "delegated", "copilotAssigned": True}

    monkeypatch.setattr(delegation_runner, "run_delegation", delegate)
    monkeypatch.setattr(
        delegation_runner, "delegation_issue", lambda *_a: 7 if delegated else None
    )
    monkeypatch.setattr(plan_approval, "audit_task_action", AsyncMock())

    result = await _approve(auto_restart)

    assert result["status"] == "queued"
    assert result["autoRestarted"] is False and result["delegated"] is False
    assert not handed_over
    assert (spec / "implementation_plan.json").read_text() == _PLAN
    assert task_control.read_control(spec)["status"] == "queued"
    await _finish_first(service)
    assert TASK in spawned


async def test_approval_a_queued_task_waits_for_is_recorded(monkeypatch, spec):
    """Review switched on after queueing: the parked build still needs it."""
    service, _ = _service(monkeypatch)
    await _queue_second(service, spec)
    (spec / "task_metadata.json").write_text('{"requireReviewBeforeCoding": true}')
    monkeypatch.setattr(plan_approval, "audit_task_action", AsyncMock())

    await _approve(False)

    control = task_control.read_control(spec)
    assert control["planApproved"] is True
    assert control["status"] == "queued"
    assert ReviewState.load(spec).is_approval_valid(spec)


async def test_approving_with_an_unreadable_queue_writes_nothing(
    monkeypatch, spec, factory
):
    service, _ = _service(monkeypatch, factory)
    await _queue_second(service, spec)
    monkeypatch.setattr(service._store(), "get_state", _down)
    before = _snapshot(spec)

    with pytest.raises(HTTPException) as err:
        await _approve(True)

    assert err.value.status_code == 503
    assert _snapshot(spec) == before


async def _answer(
    monkeypatch, spec, decision: str, approval: bool = True, note: object = "no"
) -> None:
    qid = write_question(
        spec,
        question="ok?",
        run_id="a" * 32,
        asked_by_model="m",
        needs_approval=approval,
    )["id"]
    monkeypatch.setattr(questions, "_source_spec", lambda *_a: spec)
    monkeypatch.setattr(questions, "_verified_digest", lambda *_a: "digest")
    monkeypatch.setattr(questions, "_personal_identity", lambda _r: {"id": "alice"})
    monkeypatch.setattr(
        question_answers, "advance_delivery", AsyncMock(return_value={})
    )
    monkeypatch.setattr(questions, "serialize_question", lambda *_a: {})
    await questions.answer_question(
        TASK, qid, None, ACCESS, {"decision": decision, "note": note}
    )


@pytest.mark.parametrize("durable", [False, True])
async def test_rejecting_an_approval_question_dequeues(
    monkeypatch, spec, factory, durable
):
    service, spawned = _service(monkeypatch, factory if durable else None)
    await _queue_second(service, spec)

    await _answer(monkeypatch, spec, "reject")

    assert task_control.read_control(spec)["status"] == "human_review"
    await _finish_first(service)
    assert TASK not in spawned


async def test_a_malformed_rejection_keeps_the_place(monkeypatch, spec):
    service, spawned = _service(monkeypatch)
    await _queue_second(service, spec)

    with pytest.raises(HTTPException) as err:
        await _answer(monkeypatch, spec, "reject", note=7)
    await _finish_first(service)

    assert err.value.status_code == 422
    assert TASK in spawned


async def test_approving_an_approval_question_keeps_the_place(monkeypatch, spec):
    service, spawned = _service(monkeypatch)
    await _queue_second(service, spec)

    await _answer(monkeypatch, spec, "approve")
    await _finish_first(service)

    assert TASK in spawned


async def test_a_refused_decision_on_a_factual_question_keeps_the_place(
    monkeypatch, spec
):
    service, spawned = _service(monkeypatch)
    await _queue_second(service, spec)

    with pytest.raises(HTTPException) as err:
        await _answer(monkeypatch, spec, "reject", approval=False)
    await _finish_first(service)

    assert err.value.status_code == 422
    assert TASK in spawned


@pytest.mark.parametrize(
    "module",
    ["plan_approval", "worktree_merge", "questions", "task_service", "execution"],
)
def test_each_sub_router_imports_on_its_own(module, tmp_path):
    """tasks.py imports the sub-routers, so they must not import it at load time."""
    paths = os.pathsep.join(str(_ROOT / "apps" / p) for p in ("web-server", "backend"))
    done = subprocess.run(
        [sys.executable, "-c", f"import server.routes.{module}"],
        env={**os.environ, "PYTHONPATH": paths, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr[-2000:]
