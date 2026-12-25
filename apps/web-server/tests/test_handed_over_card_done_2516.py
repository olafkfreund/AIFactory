"""A card handed over to TFactory can be closed by a person (#2516)."""

import asyncio
import importlib
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from server.routes import task_service
from server.services import task_control
from test_start_task_tfactory_route import SENT, no_contract_db, spec_dir
from test_start_tfactory_outcome_2497 import TAKEN, _run

__all__ = ["no_contract_db", "spec_dir"]  # fixtures

tasks = importlib.import_module("server.routes.tasks")


async def _move(spec_dir: Path, route: str, status: str = "done") -> None:
    """Move the card as the page (drag) or the task update API does."""
    projects = {"p": {"path": str(spec_dir.parents[2])}}
    update = (
        tasks.TaskStatusUpdate(status=status)
        if route == "update_task_status"
        else tasks.TaskUpdate(status=status)
    )
    with (
        patch.object(tasks, "load_projects", return_value=projects),
        patch.object(tasks, "audit_task_action", new=AsyncMock()),
        patch.object(tasks, "_try_close_github_issue"),
        patch("server.services.completion.emit_terminal_completion"),
    ):
        await getattr(tasks, route)("p:001-x", update, _access={})


ROUTES = ["update_task_status", "update_task"]


@pytest.mark.parametrize("route", ROUTES)
def test_a_handed_over_card_with_open_subtasks_can_be_closed(
    spec_dir: Path, route: str
) -> None:
    _run(spec_dir, SENT)  # Start, which runs its own event loop

    asyncio.run(_move(spec_dir, route))

    assert task_control.read_control(spec_dir)["status"] == "done"
    assert tasks.spec_to_task("p", spec_dir).status == "done"


@pytest.mark.parametrize("route", ROUTES)
def test_an_older_card_can_be_closed_after_backlog_and_start(
    spec_dir: Path, route: str
) -> None:
    # Before #2497: In progress, nothing running, no reason.
    task_control.write_control(spec_dir, status="in_progress")

    asyncio.run(_move(spec_dir, route, "backlog"))
    asyncio.run(_move(spec_dir, route, "in_progress"))  # what the page's Start does
    _run(spec_dir, TAKEN)  # TFactory already has the spec
    asyncio.run(_move(spec_dir, route))

    assert task_control.read_control(spec_dir)["status"] == "done"


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize(
    "reason", [None, "incomplete", "completed", "qa_rejected", "errors"]
)
def test_an_unfinished_build_is_still_refused(
    spec_dir: Path, route: str, reason: str | None
) -> None:
    task_control.write_control(spec_dir, status="human_review", review_reason=reason)

    with pytest.raises(HTTPException) as refused:
        asyncio.run(_move(spec_dir, route))

    assert refused.value.status_code == 400
    assert "0/1 subtasks" in refused.value.detail


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("labels", ["{}", "{broken"], ids=["coder", "unreadable"])
def test_a_card_no_longer_routed_to_tfactory_is_still_refused(
    spec_dir: Path, route: str, labels: str
) -> None:
    _run(spec_dir, SENT)
    (spec_dir / "requirements.json").write_text(labels)  # the coder may run again

    with pytest.raises(HTTPException) as refused:
        asyncio.run(_move(spec_dir, route))

    assert "0/1 subtasks" in refused.value.detail


@pytest.mark.parametrize("route", ROUTES)
def test_the_plan_alone_cannot_mark_a_card_as_handed_over(
    spec_dir: Path, route: str
) -> None:
    plan_file = spec_dir / "implementation_plan.json"
    plan = json.loads(plan_file.read_text())
    plan |= {"status": "human_review", "reviewReason": "handed_to_tfactory"}
    plan_file.write_text(json.dumps(plan))
    task_control.control_file_path(spec_dir).unlink(missing_ok=True)

    with pytest.raises(HTTPException) as refused:
        asyncio.run(_move(spec_dir, route))

    assert "0/1 subtasks" in refused.value.detail


def test_only_a_card_in_human_review_counts_as_handed_over(spec_dir: Path) -> None:
    _run(spec_dir, SENT)
    task_control.write_control(spec_dir, status="in_progress")

    assert task_control.read_control(spec_dir)["reviewReason"] == "handed_to_tfactory"
    assert not task_service._handed_to_tfactory(spec_dir)
