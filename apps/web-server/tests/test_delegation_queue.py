"""#2400: a delegation that paused and resumed is still tracked."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from server import project_registry
from server.routes import execution
from server.services import (
    agent_service,
    auto_fix_service,
    delegation_tracker,
    task_control,
)
from test_unreadable_control import _client, _quiet

SPEC = "001-gh1-x"
# /start only resumes a task that has a plan; without one it runs spec creation.
PLAN = (
    '{"phases": [{"id": "1", "name": "p", "subtasks": '
    '[{"id": "1.1", "description": "d", "status": "pending"}]}]}'
)
ISSUE: dict[str, Any] = {"number": 1, "title": "x", "body": "b", "labels": []}
# Another task's queue item: it must never change.
OTHER: dict[str, Any] = {"issueNumber": 2, "specId": "002-gh2-y", "status": "planning"}


def _setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, pauses: bool
) -> tuple[Path, TestClient, MagicMock, list[bool]]:
    """Auto-Fix delegates by default; its planner asks a question while ``pause[0]``."""
    (tmp_path / "repo").mkdir()
    spec_dir = tmp_path / "repo" / ".aifactory" / "specs" / SPEC
    settings = {"delegateByDefault": True}
    projects = {"p": {"path": str(tmp_path / "repo"), "settings": settings}}
    pause = [pauses]

    async def plan(**_kw: object) -> MagicMock:
        (spec_dir / "implementation_plan.json").write_text(PLAN)
        if pause[0]:
            task_control.write_control(
                spec_dir, status="human_review", review_reason="needs_input"
            )
        return MagicMock(wait=AsyncMock(return_value=0), returncode=0)

    service = MagicMock(
        running_tasks={},
        start_task_execution=plan,
        is_running_anywhere=AsyncMock(return_value=False),
        fixer_works=AsyncMock(return_value=False),
        is_queued_anywhere=AsyncMock(return_value=False),
        stop_stale_spec_creation=AsyncMock(),
        claim_fixer=AsyncMock(return_value=AsyncMock()),  # start_auto_fix (#2541)
    )
    issue = MagicMock(**ISSUE, state="open", url="u")
    provider = MagicMock(
        provider_type="github",
        fetch_issue=AsyncMock(return_value=issue),
        add_comment=AsyncMock(),
        assign_to_user=AsyncMock(),
        fetch_comments=AsyncMock(return_value=[]),
        fetch_prs=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: service)
    monkeypatch.setattr(execution, "get_agent_service", lambda: service)
    monkeypatch.setattr(auto_fix_service, "_provider_for", lambda _p: provider)
    monkeypatch.setattr(project_registry, "load_projects", lambda: projects)
    monkeypatch.setattr(project_registry, "save_projects", lambda _p: None)
    _quiet(monkeypatch)
    client = _client(tmp_path, monkeypatch, execution)
    monkeypatch.setattr(execution, "load_projects", lambda: projects)
    auto_fix_service._upsert_queue_item("p", dict(OTHER))

    return spec_dir, client, provider, pause


def _item() -> Any:
    """This task's queue item; the other one must be as seeded."""
    other, item = sorted(
        auto_fix_service.get_queue("p"), key=lambda q: q["specId"] != OTHER["specId"]
    )
    assert other == OTHER
    return item


def _resume(spec_dir: Path, client: TestClient) -> Any:
    task_control.write_control(spec_dir, status="in_progress", clear_review_reason=True)
    response = client.post(f"/api/tasks/p:{SPEC}/start", json={})
    assert response.status_code == 200, response.text
    return response.json()


async def test_auto_fix_marks_its_delegation_tracked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup(tmp_path, monkeypatch, pauses=False)

    await auto_fix_service.start_auto_fix("p", 1)

    assert _item()["status"] == "delegated"
    assert _item()["delegatedAt"]


async def test_a_resumed_delegation_is_tracked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir, client, provider, pause = _setup(tmp_path, monkeypatch, pauses=True)
    with pytest.raises(HTTPException):
        await auto_fix_service.start_auto_fix("p", 1)
    assert _item()["status"] == "planning"
    assert not (spec_dir / "task_metadata.json").exists()
    pause[0] = False

    body = _resume(spec_dir, client)

    provider.assign_to_user.assert_awaited_once()
    assert (_item()["status"], _item()["delegatedAt"]) == (
        "delegated",
        body["delegatedAt"],
    )
    assert (await delegation_tracker.scan_delegated_tasks("p"))["checked"] == 1


def test_a_task_without_a_queue_item_gets_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir, client, provider, _ = _setup(tmp_path, monkeypatch, pauses=False)
    auto_fix_service._write_spec_dir(
        tmp_path / "repo", ISSUE, "github", delegate_by_default=True
    )
    (spec_dir / "implementation_plan.json").write_text(PLAN)

    _resume(spec_dir, client)

    provider.assign_to_user.assert_awaited_once()
    assert auto_fix_service.get_queue("p") == [OTHER]


async def test_task_metadata_can_turn_delegation_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir, client, provider, pause = _setup(tmp_path, monkeypatch, pauses=True)
    with pytest.raises(HTTPException):
        await auto_fix_service.start_auto_fix("p", 1)
    (spec_dir / "task_metadata.json").write_text('{"enableDelegation": false}')
    pause[0] = False

    _resume(spec_dir, client)

    provider.assign_to_user.assert_not_awaited()
    assert _item()["status"] == "planning"


@pytest.mark.parametrize("status", ["declined", "in_review"])
async def test_a_closed_delegation_starts_locally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    spec_dir, client, provider, _ = _setup(tmp_path, monkeypatch, pauses=True)
    with pytest.raises(HTTPException):
        await auto_fix_service.start_auto_fix("p", 1)
    auto_fix_service._upsert_queue_item("p", {**_item(), "status": status})
    before = _item()
    local = AsyncMock(
        return_value=MagicMock(wait=AsyncMock(return_value=0), returncode=0)
    )
    monkeypatch.setattr(
        agent_service.get_agent_service(), "start_task_execution", local
    )

    _resume(spec_dir, client)

    local.assert_awaited_once()
    provider.assign_to_user.assert_not_awaited()
    assert _item() == before
