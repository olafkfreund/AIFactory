"""#2533: a task is not worked on by a local build and by Copilot at once."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

_ROOT = Path(__file__).parent.parent
for _p in (_ROOT / "apps" / "web-server", _ROOT / "apps" / "backend", _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import test_status_edit_queued as _edit  # noqa: E402
import test_stop_queued_task as _stop  # noqa: E402
from server.database.models import JobState  # noqa: E402
from server.routes import execution  # noqa: E402
from server.services import copilot_dispatch_service  # noqa: E402
from server.services.agent_service import AgentService  # noqa: E402
from server.services.tfactory_route import SpecRoutingError  # noqa: E402

_copilot, _dispatch = _edit._copilot, _edit._dispatch
TASK, _Proc, _service = _stop.TASK, _stop._Proc, _stop._service
# Shared fixtures; pytest finds them by these names.
factory, spec = _stop.factory, _stop.spec


@pytest.fixture(autouse=True)
def _project(spec, monkeypatch) -> None:
    """The spec fixture's project, also seen by the execution routes."""
    registry = {"proj": {"path": str(spec.parent.parent.parent)}}
    monkeypatch.setattr(execution, "load_projects", lambda: registry)
    monkeypatch.setattr(
        execution, "_resolve_task", lambda _t: ("proj", None, None, spec)
    )


async def _refused(call) -> HTTPException:
    with pytest.raises(HTTPException) as err:
        await call()
    assert err.value.status_code == 409
    return err.value


async def _row(factory, state: str) -> None:
    async with factory() as session, session.begin():
        row = JobState(job_id=TASK, service="aifactory", kind="build")
        row.lifecycle_state, row.attempt = state, 1
        session.add(row)


@pytest.mark.parametrize("durable", [False, True])
async def test_a_running_build_is_not_sent(monkeypatch, factory, durable) -> None:
    service, _ = _service(monkeypatch, factory if durable else None)
    service.running_tasks[TASK] = _Proc()
    handed = _copilot(monkeypatch)

    await _refused(_dispatch)

    assert handed == []


@pytest.mark.parametrize("state", ["queued", "running"])
async def test_a_build_on_another_replica_is_not_sent(
    monkeypatch, factory, state
) -> None:
    """A store row only: a queued build, or a starting one or a Kubernetes Job."""
    service, _ = _service(monkeypatch, factory)
    await _row(factory, state)
    handed = _copilot(monkeypatch)

    await _refused(_dispatch)

    assert handed == []


@pytest.mark.parametrize("durable", [False, True])
async def test_a_finished_build_is_sent_and_the_claim_freed(
    monkeypatch, factory, durable
) -> None:
    service, _ = _service(monkeypatch, factory if durable else None)
    if durable:
        await _row(factory, "done")
    handed = _copilot(monkeypatch)

    await _dispatch()

    assert handed == [7]
    assert not await service.fixer_works(TASK)


def _sent(spec: Path, minutes_ago: int) -> None:
    at = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    (spec / "task_metadata.json").write_text(
        json.dumps({"copilot_dispatch": {"dispatched_at": at.isoformat()}})
    )


async def _start() -> object:
    request = SimpleNamespace(state=SimpleNamespace())
    return await execution.start_task(TASK, execution.StartTaskRequest(), request, {})


async def test_start_is_refused_while_copilot_may_work(monkeypatch, spec) -> None:
    service, spawned = _service(monkeypatch)
    _sent(spec, 5)

    assert "Copilot" in (await _refused(_start)).detail
    assert spawned == []
    assert not (spec / "task_control.json").exists()


@pytest.mark.parametrize("record", ["{", "[]", "2026-01-01T00:00:00"])
def test_an_unreadable_record_refuses_nothing(spec, record) -> None:
    text = record
    if record.startswith("2026"):  # no time zone
        at = datetime.now(UTC).replace(tzinfo=None).isoformat()
        text = json.dumps({"copilot_dispatch": {"dispatched_at": at}})
    (spec / "task_metadata.json").write_text(text)

    assert copilot_dispatch_service.copilot_refusal(spec) is None


@pytest.mark.parametrize("minutes_ago", [None, 60])
async def test_start_goes_on_after_the_session_limit(
    monkeypatch, spec, minutes_ago
) -> None:
    _service(monkeypatch)
    if minutes_ago:
        _sent(spec, minutes_ago)

    class Passed(Exception):
        pass

    async def passed(*_a: object) -> bool:
        raise Passed

    monkeypatch.setattr(execution, "keeps_queued_place", passed)
    with pytest.raises(Passed):
        await _start()


async def test_the_claim_is_held_until_the_dispatch_is_recorded(
    monkeypatch, spec
) -> None:
    service, _ = _service(monkeypatch)
    _copilot(monkeypatch)
    held: list[bool] = []
    fake = copilot_dispatch_service.CopilotDispatchService
    patch = execution._patch_task_metadata

    class Watched(fake):
        def dispatch(self, repo: str, issue: int) -> dict:
            held.append(TASK in service._fixers)
            return super().dispatch(repo, issue)

    def record(*args: object) -> None:
        held.append(TASK in service._fixers)
        patch(*args)

    monkeypatch.setattr(copilot_dispatch_service, "CopilotDispatchService", Watched)
    monkeypatch.setattr(execution, "_patch_task_metadata", record)

    await _dispatch()

    assert held == [True, True]


async def test_no_other_path_starts_a_build_of_a_sent_task(monkeypatch, spec) -> None:
    """Recover, plan approval, auto-fix and the rest all admit through here."""
    service, spawned = _service(monkeypatch)
    _sent(spec, 5)

    with pytest.raises(SpecRoutingError, match="Copilot"):
        await service.start_task_execution(
            task_id=TASK,
            project_path=spec.parent.parent.parent,
            spec_id=TASK.split(":")[1],
        )

    assert spawned == []


async def test_start_does_not_create_a_spec_after_a_late_hand_over(
    monkeypatch, spec
) -> None:
    """The task is sent after Start's first check and before spec creation."""
    service, spawned = _service(monkeypatch)
    (spec / "requirements.json").write_text('{"description": "d"}')

    async def sent_meanwhile(*_a: object) -> bool:
        _sent(spec, 0)
        return False

    async def create_spec(**_kw: object) -> None:
        spawned.append("spec")

    monkeypatch.setattr(execution, "keeps_queued_place", sent_meanwhile)
    monkeypatch.setattr(service, "start_spec_creation", create_spec)

    assert "Copilot" in (await _refused(_start)).detail
    assert spawned == []


@pytest.mark.parametrize("durable", [False, True])
async def test_a_build_past_the_first_check_is_refused_once_admitted(
    monkeypatch, spec, factory, durable
) -> None:
    """The task is sent after the check and before the build is admitted."""
    unit = AgentService._start_build_unit
    service, spawned = _service(monkeypatch, factory if durable else None)
    # The real launch point, with only the process behind it faked.
    monkeypatch.setattr(service, "_spawn_task_execution", service._start_build_unit)
    monkeypatch.setattr(service, "_start_build_unit", unit.__get__(service))

    def sent_meanwhile(*_a: object) -> tuple[bool, None]:
        _sent(spec, 0)
        return False, None

    monkeypatch.setattr(service, "_read_parallel_opts", sent_meanwhile)

    with pytest.raises(SpecRoutingError, match="Copilot"):
        await service.start_task_execution(
            task_id=TASK,
            project_path=spec.parent.parent.parent,
            spec_id=TASK.split(":")[1],
        )

    assert spawned == []
    assert not await service.is_running_anywhere(TASK)


async def test_a_start_that_lost_the_folder_to_a_hand_over_is_a_409(
    monkeypatch, spec
) -> None:
    """The dispatch held the folder at admission and has let go of it since."""
    service, spawned = _service(monkeypatch)
    (spec / "requirements.json").write_text("{}")
    (spec / "implementation_plan.json").write_text('{"phases": []}')
    (spec / "spec.md").write_text("# s\n")

    async def lost(*_a: object, **_k: object) -> None:
        _sent(spec, 0)
        raise ValueError("Task has a fixer working")

    monkeypatch.setattr(service, "start_task_execution", lost)
    assert "Copilot" in (await _refused(_start)).detail
    assert spawned == []


@pytest.mark.parametrize("complexity", ["simple", None])
async def test_a_late_hand_over_is_a_409_not_a_500(
    monkeypatch, spec, complexity
) -> None:
    """Sent after Start's first check: the fast path and the build both refuse."""
    service, spawned = _service(monkeypatch)
    meta = {"complexity": complexity} if complexity else {}
    (spec / "requirements.json").write_text(json.dumps({"metadata": meta}))
    if not complexity:  # a ready plan: straight to the build
        (spec / "implementation_plan.json").write_text('{"phases": []}')
        (spec / "spec.md").write_text("# s\n")

    async def sent_meanwhile(*_a: object) -> bool:
        _sent(spec, 0)
        return False

    monkeypatch.setattr(execution, "keeps_queued_place", sent_meanwhile)

    assert "Copilot" in (await _refused(_start)).detail
    assert spawned == []
    if complexity:  # the fast path wrote nothing
        assert not (spec / "implementation_plan.json").exists()
        assert not (spec / "spec.md").exists()


async def test_recover_with_restart_is_refused_before_any_write(
    monkeypatch, spec
) -> None:
    service, spawned = _service(monkeypatch)
    _sent(spec, 5)
    plan = spec / "implementation_plan.json"
    plan.write_text('{"status": "copilot_running"}')
    request = execution.RecoverTaskRequest(autoRestart=True, targetStatus="in_progress")

    err = await _refused(lambda: execution.recover_task(TASK, request, _access={}))

    assert "Copilot" in err.detail
    assert plan.read_text() == '{"status": "copilot_running"}'
    assert not (spec / "task_control.json").exists()
    assert spawned == []
