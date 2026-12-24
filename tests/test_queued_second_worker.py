"""#2472: Auto-Fix and apply-correction never add a second worker to a queued task."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

_ROOT = Path(__file__).parent.parent
for _p in (_ROOT / "apps" / "web-server", _ROOT / "apps" / "backend", _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from qa import correction  # noqa: E402
from server.routes import execution, task_service  # noqa: E402
from server.services import (  # noqa: E402
    auto_fix_service,
    delegation_runner,
    task_control,
)
from server.specpath import spec_dir_for  # noqa: E402
from test_stop_queued_task import (  # noqa: E402,F401 - shared fixtures
    ACCESS,
    FIRST,
    _finish_first,
    _service,
    factory,
    spec,
)

ISSUE_SPEC = "002-gh7-queued"
TASK = f"proj:{ISSUE_SPEC}"


@pytest.fixture
def issue_spec(spec, monkeypatch) -> Path:
    """The spec dir Auto-Fix made earlier for issue 7."""
    project = spec.parent.parent.parent
    registry = {"proj": {"path": str(project)}}
    for module in (execution, task_service):
        monkeypatch.setattr(module, "load_projects", lambda: registry)
    spec_dir = spec_dir_for(project, ISSUE_SPEC)
    spec_dir.mkdir(parents=True)
    return spec_dir


async def _queue(service, spec_dir: Path) -> None:
    project = spec_dir.parent.parent.parent
    for task_id in (FIRST, TASK):
        await service.start_task_execution(
            task_id=task_id, project_path=project, spec_id=task_id.split(":")[1]
        )
    assert task_control.read_control(spec_dir)["status"] == "queued"


@pytest.mark.parametrize("durable", [False, True])
@pytest.mark.parametrize("delegated", [False, True])
async def test_auto_fix_on_a_queued_task_keeps_its_place(
    monkeypatch, issue_spec, factory, durable, delegated
):
    service, spawned = _service(monkeypatch, factory if durable else None)
    await _queue(service, issue_spec)
    if delegated:  # delegation switched on after the task was queued
        (issue_spec / "task_metadata.json").write_text('{"enableDelegation": true}')
    handover = AsyncMock(return_value={"status": "delegated"})
    monkeypatch.setattr(delegation_runner, "run_delegation", handover)
    monkeypatch.setattr(auto_fix_service, "_provider_for", lambda _p: object())

    result = await auto_fix_service.start_auto_fix("proj", 7)

    handover.assert_not_awaited()
    assert result["status"] == "queued"
    await _finish_first(service)
    assert spawned.count(TASK) == 1


@pytest.mark.parametrize("durable", [False, True])
async def test_apply_correction_on_a_queued_task_is_refused(
    monkeypatch, issue_spec, factory, durable
):
    service, spawned = _service(monkeypatch, factory if durable else None)
    await _queue(service, issue_spec)
    fixer = AsyncMock(return_value={"status": "started"})
    monkeypatch.setattr(correction, "_default_fixer", fixer)
    monkeypatch.setattr(execution, "inpod_agent_refusal", lambda: None)
    monkeypatch.setattr(
        execution,
        "get_settings",
        lambda: SimpleNamespace(REQUIRE_CORRECTION_TRIAGE=False),
    )
    for name in ("record_handback_receipt", "audit_task_action"):
        monkeypatch.setattr(execution, name, AsyncMock())
    before = {p.name: p.read_bytes() for p in issue_spec.iterdir() if p.is_file()}

    async def send(confirm: bool) -> dict:
        request = execution.ApplyCorrectionRequest(
            fix_request_md="fix it", confirm=confirm
        )
        return await execution.apply_task_correction(TASK, request, ACCESS)

    assert (await send(confirm=False))["success"] is True  # preview still works
    with pytest.raises(HTTPException) as refused:
        await send(confirm=True)

    assert refused.value.status_code == 409

    with monkeypatch.context() as broken:
        broken.setattr(
            service, "is_queued_anywhere", AsyncMock(side_effect=RuntimeError("down"))
        )
        with pytest.raises(HTTPException) as refused:
            await send(confirm=True)
    assert refused.value.status_code == 503

    fixer.assert_not_awaited()
    after = {p.name: p.read_bytes() for p in issue_spec.iterdir() if p.is_file()}
    assert after == before
    await _finish_first(service)
    assert spawned.count(TASK) == 1


async def test_unreadable_queue_blocks_only_an_existing_task(monkeypatch, issue_spec):
    service, _ = _service(monkeypatch, None)
    service.is_queued_anywhere = AsyncMock(side_effect=RuntimeError("store down"))
    issue = SimpleNamespace(
        number=8, title="new", body="b", state="open", labels=[], url="u"
    )
    provider = SimpleNamespace(fetch_issue=AsyncMock(return_value=issue))
    monkeypatch.setattr(auto_fix_service, "_provider_for", lambda _p: provider)

    with pytest.raises(HTTPException) as refused:
        await auto_fix_service.start_auto_fix("proj", 7)  # reused spec
    assert refused.value.status_code == 503

    started = await auto_fix_service.start_auto_fix("proj", 8)  # new spec
    assert started["taskId"].startswith("proj:")
    service.is_queued_anywhere.assert_awaited_once()
