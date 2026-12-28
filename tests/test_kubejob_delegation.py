"""Delegation on Kubernetes waits for the planning Job (#2422). No cluster, no GitHub."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from kubernetes_asyncio.client import ApiException

sys.path.insert(0, str(Path(__file__).parent.parent / "apps" / "web-server"))
sys.path.insert(0, str(Path(__file__).parent.parent / "apps" / "backend"))

from agents.questions import write_question
from core.job_dispatch import JOB_ID_ANNOTATION
from server.services import (
    agent_kubejob,
    auto_fix_service,
    delegation_runner,
    question_answers,
    question_pause,
    task_control,
)
from server.services.build_backend import KubeJobBuildBackend
from server.services.question_answers import AnswerIdentity
from server.websockets import events

from tests.test_agent_service_kubejob_backend import (
    PHASED,
    SPEC,
    TASK,
    _kj,
    _rtc,
)

PROJECT, _, _ = TASK.partition(":")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A real launch point with a faked Job dispatch and a faked provider."""
    k = _kj(tmp_path, monkeypatch)
    svc = k.svc
    svc._store_enabled = True
    svc.running_tasks = {}
    monkeypatch.setattr(svc, "_kubejob_backend_enabled", lambda: True)
    monkeypatch.setattr(svc, "_dispatch_build_job", AsyncMock())
    monkeypatch.setattr(
        "server.services.agent_kubejob.backend_config_error", lambda _s: None
    )
    queued: list[bool] = []

    async def start(**kw: object) -> object:
        if queued:
            return None  # no free slot: the launch happens later, from the queue
        return await svc._start_build_unit(
            task_id=TASK,
            project_path=tmp_path,
            spec_id=SPEC,
            stop_after_planning=True,
        )

    monkeypatch.setattr(svc, "start_task_execution", start)
    monkeypatch.setattr("server.services.agent_service.get_agent_service", lambda: svc)
    monkeypatch.setattr(events, "emit_task_status", AsyncMock())
    monkeypatch.setattr(events, "broadcast_event", AsyncMock())
    provider = SimpleNamespace(
        fetch_comments=AsyncMock(return_value=[]),
        add_comment=AsyncMock(),
        assign_to_user=AsyncMock(),
    )
    monkeypatch.setattr(auto_fix_service, "_provider_for", lambda _p: provider)
    monkeypatch.setattr(auto_fix_service, "mark_delegated", Mock())
    monkeypatch.setattr(
        "server.project_registry.load_projects", lambda: {PROJECT: {"settings": {}}}
    )
    monkeypatch.setattr(delegation_runner, "delegation_issue", lambda *_a: 7)
    _rtc(monkeypatch)

    async def delegate() -> dict[str, object]:
        return await delegation_runner.run_delegation(
            project_id=PROJECT,
            project_path=tmp_path,
            spec_id=SPEC,
            issue_number=7,
            provider=provider,
        )

    def plan() -> None:
        (k.spec_dir / "implementation_plan.json").write_text(json.dumps(PHASED))

    return SimpleNamespace(
        k=k, svc=svc, p=provider, delegate=delegate, plan=plan, queued=queued
    )


def _posted(env: SimpleNamespace, times: int) -> None:
    assert env.p.add_comment.await_count == times
    assert env.p.assign_to_user.await_count == times


async def test_posts_only_when_the_job_ends_and_only_once(env) -> None:
    result = await env.delegate()
    assert result["status"] == "planning"
    _posted(env, 0)
    env.plan()
    # A new portal process: the mark on disk is all there is.
    await env.svc._on_kubejob_build_done(TASK)
    await env.svc._on_kubejob_build_done(TASK)
    _posted(env, 1)


async def test_a_queued_start_waits_and_gets_no_time_limit(env) -> None:
    env.queued.append(True)
    await env.delegate()
    _posted(env, 0)
    assert not delegation_runner.planner_overdue(TASK)
    env.queued.clear()
    await env.svc._start_build_unit(
        task_id=TASK,
        project_path=env.k.spec_dir.parents[2],
        spec_id=SPEC,
        stop_after_planning=True,
    )
    env.plan()
    await env.svc._on_kubejob_build_done(TASK)
    _posted(env, 1)


async def test_a_failed_job_posts_nothing(env) -> None:
    await env.delegate()
    env.plan()  # even a plan it left behind is not posted
    await env.svc._on_kubejob_build_failed(TASK, "boom")
    _posted(env, 0)
    assert "delegation" not in task_control.read_control(env.k.spec_dir)


def _cluster(
    env,
    monkeypatch: pytest.MonkeyPatch,
    *,
    status: tuple[int, int] = (0, 0),
    owner: str = TASK,
    error: Exception | None = None,
    job_name: str | None = "job-1",
    delete_error: Exception | None = None,
) -> SimpleNamespace:
    """The real Job backend over a fake Kubernetes client, one active row."""
    job = SimpleNamespace(
        status=SimpleNamespace(succeeded=status[0], failed=status[1]),
        metadata=SimpleNamespace(annotations={JOB_ID_ANNOTATION: owner}, uid="uid-1"),
    )
    batch = SimpleNamespace(
        read_namespaced_job=AsyncMock(return_value=job, side_effect=error),
        delete_namespaced_job=AsyncMock(side_effect=delete_error),
        api_client=None,
    )
    row = {"job_id": TASK, "job_name": job_name, "namespace": "ns"}
    store = SimpleNamespace(
        get_active_kubejobs=AsyncMock(return_value=[row]),
        mark_terminal=AsyncMock(),
    )
    backend = KubeJobBuildBackend(store)
    monkeypatch.setattr(backend, "_batch_api", AsyncMock(return_value=batch))
    backend.batch = batch
    monkeypatch.setattr(backend, "sweep_orphan_jobs", AsyncMock())
    monkeypatch.setattr(backend, "reap_vanished_jobs", AsyncMock(return_value=[]))
    monkeypatch.setattr(env.svc, "_store", lambda: store)
    monkeypatch.setattr(env.svc, "_build_backend", lambda: backend)
    monkeypatch.setattr(env.svc, "_held_credentials", set(), raising=False)
    monkeypatch.setattr(env.svc, "_cancel_kubejob_log_stream", lambda _t: None)
    monkeypatch.setattr(env.svc, "_reap_kubejob_console", AsyncMock())
    monkeypatch.setattr(env.svc, "_active_job_ids", AsyncMock(return_value=set()))
    monkeypatch.setattr(env.svc, "_report_kubejob_usage", AsyncMock())
    return backend


def _dispatched(env, seconds_ago: int) -> None:
    control = task_control.read_control(env.k.spec_dir)
    started = datetime.now(UTC) - timedelta(seconds=seconds_ago)
    control["delegation"]["startedAt"] = started.isoformat()
    path = task_control.control_file_path(env.k.spec_dir)
    path.write_text(json.dumps(control))


async def test_a_job_over_the_time_limit_is_ended_and_not_posted(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await env.delegate()
    backend = _cluster(env, monkeypatch)
    _dispatched(env, 400)  # over the planner's own limit, not over the Job's
    await env.svc.reap_kubejob_builds()
    backend.batch.delete_namespaced_job.assert_not_awaited()
    _dispatched(env, 901)
    await env.svc.reap_kubejob_builds()
    call = backend.batch.delete_namespaced_job.await_args
    assert call.args == ("job-1", "ns")
    assert call.kwargs["body"].preconditions.uid == "uid-1"
    _posted(env, 0)


@pytest.mark.parametrize(
    "cluster",
    [
        {"status": (1, 0)},
        {"status": (0, 1)},
        {"error": RuntimeError("api down")},
        {"owner": "other:task"},
        {"job_name": None},
    ],
    ids=["succeeded", "failed", "unreadable", "another_task", "pending_row"],
)
async def test_the_time_limit_ends_only_a_job_seen_running(
    env, monkeypatch: pytest.MonkeyPatch, cluster: dict[str, object]
) -> None:
    await env.delegate()
    backend = _cluster(env, monkeypatch, **cluster)
    _dispatched(env, 9000)
    await env.svc.reap_kubejob_builds()
    backend.batch.delete_namespaced_job.assert_not_awaited()
    _posted(env, 0)


@pytest.mark.parametrize("status", [404, 409])
async def test_a_job_replaced_before_the_delete_is_left_alone(
    env, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    await env.delegate()
    backend = _cluster(env, monkeypatch, delete_error=ApiException(status=status))
    _dispatched(env, 9000)
    await env.svc.reap_kubejob_builds()
    backend.batch.delete_namespaced_job.assert_awaited_once()
    backend._store.mark_terminal.assert_not_awaited()
    _posted(env, 0)


async def test_a_newer_run_seen_while_reading_the_job_is_left_alone(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await env.delegate()
    backend = _cluster(env, monkeypatch)
    _dispatched(env, 9000)
    job = backend.batch.read_namespaced_job.return_value

    async def read(*_a: object, **_kw: object) -> object:
        _dispatched(env, 1)  # a new planner started meanwhile
        return job

    backend.batch.read_namespaced_job.side_effect = read
    await env.svc.reap_kubejob_builds()
    backend.batch.delete_namespaced_job.assert_not_awaited()
    backend._store.mark_terminal.assert_not_awaited()


async def test_no_time_limit_after_a_failed_reaper_pass(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await env.delegate()
    backend = _cluster(env, monkeypatch)
    backend.reap_vanished_jobs.side_effect = RuntimeError("api down")
    _dispatched(env, 9000)
    await env.svc.reap_kubejob_builds()
    backend.batch.delete_namespaced_job.assert_not_awaited()


async def test_the_clock_starts_when_the_job_is_dispatched(env) -> None:
    def started() -> object:
        return task_control.read_control(env.k.spec_dir)["delegation"].get("startedAt")

    seen: list[object] = []
    env.svc._dispatch_build_job.side_effect = lambda **_kw: seen.append(started())
    await env.delegate()
    assert seen == [None]  # packing and Job creation are not counted
    assert started()
    _dispatched(env, 9000)
    await env.delegate()  # a new planner run: its own clock
    assert seen == [None, None]


@pytest.mark.parametrize("act", ["paused", "stopped", "moved", "built", "disabled"])
async def test_nothing_is_posted_after_a_person_stepped_in(
    env, monkeypatch: pytest.MonkeyPatch, act: str
) -> None:
    await env.delegate()
    spec = env.k.spec_dir
    if act == "paused":
        task_control.write_control(spec, review_reason="needs_input")
    elif act == "stopped":
        env.svc._task_queue = []
        monkeypatch.setattr(env.svc, "_store", Mock(return_value=AsyncMock()))
        await env.svc.stop_task(TASK)
    elif act == "moved":
        task_control.write_control(spec, status="done", updated_by="web_user")
    elif act == "disabled":
        monkeypatch.setattr(delegation_runner, "delegation_issue", lambda *_a: None)
    else:
        task_control.record_planning_only(spec, False)
    env.plan()
    await env.svc._on_kubejob_build_done(TASK)
    _posted(env, 0)


async def test_a_newer_run_keeps_the_pending_delegation(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await env.delegate()
    env.plan()
    active = AsyncMock(return_value={TASK})
    monkeypatch.setattr(env.svc, "_active_job_ids", active)
    await env.svc._on_kubejob_build_done(TASK)
    _posted(env, 0)
    active.return_value = set()
    await env.svc._on_kubejob_build_done(TASK)
    _posted(env, 1)


def _refuse(env, monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    monkeypatch.setattr(env.svc, "start_task_execution", AsyncMock(side_effect=error))


@pytest.mark.parametrize("approved", [False, True])
async def test_a_second_start_while_queued_keeps_the_delegation(
    env, monkeypatch: pytest.MonkeyPatch, approved: bool
) -> None:
    env.queued.append(True)
    await env.delegate()
    launch = env.svc._start_build_unit
    if approved:  # the Approve route writes as web_user, then delegates again
        task_control.write_control(
            env.k.spec_dir, status="backlog", updated_by="web_user"
        )
    _refuse(env, monkeypatch, ValueError(f"Task {TASK} is already queued"))
    assert (await env.delegate())["status"] == "planning"
    await launch(
        task_id=TASK,
        project_path=env.k.spec_dir.parents[2],
        spec_id=SPEC,
        stop_after_planning=True,
    )
    env.plan()
    await env.svc._on_kubejob_build_done(TASK)
    _posted(env, 1)


async def test_a_second_start_while_planning_keeps_the_delegation(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await env.delegate()
    _refuse(env, monkeypatch, ValueError(f"Task {TASK} is already running"))
    assert (await env.delegate())["status"] == "planning"
    env.plan()
    await env.svc._on_kubejob_build_done(TASK)
    _posted(env, 1)


async def test_a_running_full_build_is_not_waited_for(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _refuse(env, monkeypatch, ValueError(f"Task {TASK} is already running"))
    assert (await env.delegate())["status"] == "started"
    env.plan()
    await env.svc._on_kubejob_build_done(TASK)
    _posted(env, 0)


@pytest.mark.parametrize("earlier", [False, True])
async def test_a_refused_start_drops_only_its_own_delegation(
    env, monkeypatch: pytest.MonkeyPatch, earlier: bool
) -> None:
    if earlier:
        await env.delegate()
    _refuse(env, monkeypatch, RuntimeError("refused"))
    with pytest.raises(RuntimeError):
        await env.delegate()
    env.plan()
    await delegation_runner.continue_delegation(TASK)
    _posted(env, int(earlier))


async def test_a_plan_already_there_is_posted_once(env) -> None:
    await env.delegate()
    env.plan()
    await env.delegate()
    await env.svc._on_kubejob_build_done(TASK)
    _posted(env, 1)


async def test_an_unreadable_planning_flag_still_posts(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await env.delegate()
    _posted(env, 0)
    env.plan()
    monkeypatch.setattr(
        "server.services.agent_kubejob._planning_only_spec_dir", lambda _j: None
    )
    await env.svc._on_kubejob_build_done(TASK)
    _posted(env, 1)


async def test_a_queued_planner_that_cannot_start_posts_nothing(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.queued.append(True)
    await env.delegate()
    _posted(env, 0)
    args = SimpleNamespace(
        project_path=str(env.k.spec_dir.parents[2]),
        spec_id=SPEC,
        auto_continue=True,
        base_branch=None,
        mode="full",
        force=True,
        user_id="",
        stop_after_planning=True,
        parallel=False,
        workers=None,
    )
    store = SimpleNamespace(
        drain=AsyncMock(return_value=[(TASK, args)]), mark_terminal=AsyncMock()
    )
    monkeypatch.setattr(env.svc, "_store", lambda: store)
    monkeypatch.setattr(env.svc, "_concurrency_cap", lambda: 1)
    monkeypatch.setattr(
        env.svc, "_start_build_unit", AsyncMock(side_effect=RuntimeError("no"))
    )
    await env.svc._drain_queue_durable()
    _posted(env, 0)


async def test_a_start_during_a_post_without_a_plan_starts_no_planner(env) -> None:
    await env.delegate()
    env.plan()
    posting = asyncio.Event()
    go = asyncio.Event()

    async def add(_issue: int, _body: str) -> None:
        posting.set()
        await go.wait()

    env.p.add_comment.side_effect = add
    first = asyncio.create_task(env.svc._on_kubejob_build_done(TASK))
    await asyncio.wait_for(posting.wait(), 5)
    (env.k.spec_dir / "implementation_plan.json").unlink()  # being rewritten
    second = asyncio.create_task(env.delegate())
    await asyncio.sleep(0.05)
    go.set()
    result = await second
    await first
    assert result["status"] == "delegated"
    assert "delegation" not in task_control.read_control(env.k.spec_dir)
    _posted(env, 1)


async def test_a_failed_post_is_written_to_the_task_log(env) -> None:
    await env.delegate()
    env.plan()
    env.p.assign_to_user.side_effect = RuntimeError("github down")
    await env.svc._on_kubejob_build_done(TASK)
    log = (env.k.spec_dir / "task_logs.json").read_text()
    assert "Press Start to retry" in log


async def test_a_task_paused_meanwhile_says_so(env) -> None:
    await env.delegate()
    env.plan()
    task_control.write_control(env.k.spec_dir, review_reason="needs_input")
    await env.svc._on_kubejob_build_done(TASK)
    _posted(env, 0)
    log = (env.k.spec_dir / "task_logs.json").read_text()
    assert "task is paused: needs_input" in log
    assert "Press Start to retry" not in log


@pytest.mark.parametrize("act", ["reject", "archive", "copilot"])
async def test_reject_archive_and_manual_dispatch_drop_it(
    env, monkeypatch: pytest.MonkeyPatch, act: str
) -> None:
    from server.routes import execution, plan_approval, projects
    from server.services import copilot_dispatch_service as copilot

    await env.delegate()
    spec = env.k.spec_dir
    found = {PROJECT: {"path": str(spec.parents[2])}}
    if act == "reject":
        monkeypatch.setattr(plan_approval, "load_projects", lambda: found)
        monkeypatch.setattr(plan_approval, "audit_task_action", AsyncMock())
        await plan_approval.reject_plan(TASK, plan_approval.RejectPlanRequest(), {})
    elif act == "archive":
        env.svc.is_running_anywhere = AsyncMock(return_value=False)  # build is over
        monkeypatch.setattr(projects, "load_projects", lambda: found)
        await projects.archive_tasks(
            PROJECT, projects.ArchiveTasksRequest(taskIds=[TASK]), None
        )
    else:
        monkeypatch.setattr(copilot, "is_dispatch_enabled", lambda: True)
        monkeypatch.setattr(
            execution,
            "_resolve_task",
            lambda _t: (PROJECT, SPEC, spec.parents[2], spec),
        )
        monkeypatch.setattr(execution, "load_projects", lambda: found)
        monkeypatch.setattr(execution, "get_agent_service", lambda: env.svc)
        # The fake store has no claim rows; the build here is not running.
        env.svc.claim_fixer = AsyncMock(return_value=AsyncMock())
        monkeypatch.setattr(execution, "_bound_github_repo", lambda _p: "o/r")
        monkeypatch.setattr(execution, "_github_repo_identity", lambda r: r)
        monkeypatch.setattr(
            copilot.CopilotDispatchService,
            "dispatch",
            Mock(side_effect=RuntimeError("gh")),
        )
        await execution.dispatch_task_to_copilot(
            TASK,
            execution.CopilotDispatchRequest(
                repo_full_name="o/r", issue_number=7, fallback_to_local=True
            ),
            {},
        )
    env.plan()
    await env.svc._on_kubejob_build_done(TASK)
    _posted(env, 0)


async def test_start_and_auto_fix_answer_what_the_runner_says(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server.routes import execution

    spec = env.k.spec_dir
    found = {PROJECT: {"path": str(spec.parents[2]), "settings": {}}}
    outcome = {
        "status": "planning",
        "delegatedAt": None,
        "commentPosted": False,
        "commentSkippedAsDuplicate": False,
        "copilotAssigned": False,
    }
    monkeypatch.setattr(
        delegation_runner, "run_delegation", AsyncMock(return_value=outcome)
    )
    env.svc.stop_stale_spec_creation = AsyncMock()
    env.svc.is_running_anywhere = AsyncMock(return_value=False)
    monkeypatch.setattr(execution, "load_projects", lambda: found)
    monkeypatch.setattr(execution, "get_agent_service", lambda: env.svc)
    monkeypatch.setattr(execution, "emit_task_status", AsyncMock())
    env.plan()
    answer = await execution.start_task(
        TASK, execution.StartTaskRequest(), SimpleNamespace(state=SimpleNamespace())
    )
    assert answer["status"] == "planning"

    monkeypatch.setattr("server.project_registry.load_projects", lambda: found)
    monkeypatch.setattr(auto_fix_service, "_upsert_queue_item", Mock())
    monkeypatch.setattr(
        auto_fix_service, "_read_task_metadata", lambda _d: {"enableDelegation": True}
    )
    env.p.fetch_issue = AsyncMock(
        return_value=SimpleNamespace(
            number=7, title="x", body="b", state="open", labels=[], url="u"
        )
    )
    env.svc.claim_fixer = AsyncMock(return_value=AsyncMock())
    assert (await auto_fix_service.start_auto_fix(PROJECT, 7))["status"] == "planning"


@pytest.mark.parametrize("reason", ["plan_review", "injection_scan", "needs_input"])
async def test_a_planner_paused_for_a_person_posts_nothing(
    env, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    await env.delegate()
    env.plan()
    monkeypatch.setattr(
        agent_kubejob,
        "_kubejob_review_reason",
        AsyncMock(return_value=(env.k.spec_dir, reason)),
    )
    monkeypatch.setattr(question_pause, "on_question_open", Mock())
    log = Mock()
    monkeypatch.setattr(delegation_runner, "TaskLogWriter", log)
    await env.svc._on_kubejob_build_done(TASK)
    _posted(env, 0)
    assert "delegation" not in task_control.read_control(env.k.spec_dir)
    log.assert_not_called()  # no "Press Start to retry" for a pause


@pytest.mark.parametrize("answer", ["planning", "started"])
async def test_an_answer_is_delivered_once_and_delegation_goes_on(
    env, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    spec = env.k.spec_dir
    task_control.write_control(spec, status="human_review", review_reason="needs_input")
    qid = write_question(
        spec, question="Which zone?", run_id="a" * 32, asked_by_model="claude-test"
    )["id"]
    question_answers.record_answer(
        spec, qid, {"answer": "UTC"}, AnswerIdentity("alice", "portal", "session")
    )
    starts: list[str] = []

    async def start(*_a: object) -> dict[str, object]:
        result = await env.delegate()  # what /start answers for a delegated task
        starts.append(str(result["status"]))
        return {"success": True, "status": answer}

    monkeypatch.setattr(question_answers, "_start", start)
    for _ in range(2):
        record = await question_answers.advance_delivery(spec, TASK, str(qid))
    assert record["delivery"] == "launched"
    assert starts == ["planning"]
    control = task_control.read_control(spec)
    assert not control.get("reviewReason")
    assert control["delegation"]["issue"] == 7
    env.plan()
    await env.svc._on_kubejob_build_done(TASK)
    _posted(env, 1)


async def test_a_start_during_the_post_does_not_post_twice(env) -> None:
    await env.delegate()
    env.plan()
    thread: list[SimpleNamespace] = []
    fetching = asyncio.Event()

    async def fetch(_issue: int) -> list[SimpleNamespace]:
        seen = list(thread)
        fetching.set()
        await asyncio.sleep(0.01)
        return seen

    async def add(_issue: int, body: str) -> None:
        await asyncio.sleep(0.01)
        thread.append(SimpleNamespace(id="1", body=body))

    env.p.fetch_comments.side_effect = fetch
    env.p.add_comment.side_effect = add
    first = asyncio.create_task(env.svc._on_kubejob_build_done(TASK))
    await asyncio.wait_for(fetching.wait(), 5)  # the Job's end is posting
    await env.delegate()
    await first
    _posted(env, 1)
