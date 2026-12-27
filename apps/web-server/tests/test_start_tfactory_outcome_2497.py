"""Start says whether the hand-over to TFactory was sent (#2497)."""

import asyncio
import importlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi.responses import JSONResponse
from pfactory.tfactory_client import send_handoff
from server.routes import execution
from server.services import audit_service, task_control
from starlette.requests import Request
from test_start_task_tfactory_route import SENT, _start, no_contract_db, spec_dir

__all__ = ["no_contract_db", "spec_dir"]  # fixtures

# The package's `router` attribute is the APIRouter, not this module.
router = importlib.import_module("server.mcp_stdio.router")

# What TFactory's ingest answers for a spec it already has.
TAKEN = {"sent": False, "reason": "http_error", "status": 409, "spec_taken": True}


def _run(
    spec_dir: Path, transport: dict[str, Any], emitted: list[Any] | None = None
) -> tuple[int, Any, AsyncMock]:
    """Run Start. Returns (status code, body, audit mock)."""
    with patch.object(execution, "audit_task_action", new=AsyncMock()) as audit:
        result, svc = _start(spec_dir, AsyncMock(return_value=transport))
    svc.start_task_execution.assert_not_awaited()
    if emitted is not None:
        emitted.extend(c.args for c in svc.emit_task_status.await_args_list)
    if isinstance(result, JSONResponse):
        return result.status_code, json.loads(bytes(result.body)), audit
    return 200, result, audit


@pytest.mark.parametrize(
    ("transport", "why"),
    [
        ({"sent": False, "reason": "not_configured"}, "not configured"),
        (
            {"sent": False, "reason": "error", "unreached": True},
            "Not sent to TFactory: TFactory could not be reached",
        ),
        # A read timeout or a 5xx may follow a spec TFactory did receive.
        ({"sent": False, "reason": "error", "error": "timed out"}, "No confirmation"),
        ({"sent": False, "reason": "http_error", "status": 503}, "No confirmation"),
        (
            {"sent": False, "reason": "http_error", "status": 401},
            "refused it (HTTP 401)",
        ),
        ({"sent": False, "reason": "http_error", "status": 409}, "try again shortly"),
        (
            {"sent": False, "reason": "auth_preflight_failed", "detail": "no login"},
            "no login",
        ),
    ],
)
def test_a_hand_over_that_was_not_sent_is_refused_with_the_reason(
    spec_dir, transport, why
):
    code, body, audit = _run(spec_dir, transport)

    assert code == 409
    assert body["success"] is False
    assert why in body["message"]
    assert body["routed_to"] == "tfactory" and body["transport"] == transport
    assert task_control.read_control(spec_dir).get("status") is None
    audit.assert_not_awaited()


def test_a_card_stranded_in_progress_is_given_back(spec_dir):
    task_control.write_control(spec_dir, status="in_progress")
    failed = {"sent": False, "reason": "error", "error": "x" * 600}
    emitted: list[Any] = []

    code, body, _ = _run(spec_dir, failed, emitted)

    assert code == 409 and body["status"] == "backlog"
    assert task_control.read_control(spec_dir)["status"] == "backlog"
    assert emitted == [("p:001-x", "backlog", None)]
    # The MCP remote tool shows only the first 500 characters of the body.
    assert list(body)[1] == "message"


def test_a_sent_hand_over_waits_in_human_review_and_is_audited_once(spec_dir):
    task_control.write_control(spec_dir, status="in_progress")  # what the page did

    emitted: list[Any] = []

    code, body, audit = _run(spec_dir, SENT, emitted)

    assert emitted == [("p:001-x", "human_review", "handed_to_tfactory")]
    assert code == 200 and body["success"] is True
    assert (body["status"], body["reviewReason"]) == (
        "human_review",
        "handed_to_tfactory",
    )
    control = task_control.read_control(spec_dir)
    assert (control["status"], control["reviewReason"]) == (
        "human_review",
        "handed_to_tfactory",
    )
    audit.assert_awaited_once()
    assert audit.await_args is not None
    assert audit.await_args.args[1:] == (execution.ACTION_TASK_HANDOFF, "p:001-x")


def test_a_spec_tfactory_already_has_is_not_an_error(spec_dir):
    code, body, audit = _run(spec_dir, TAKEN)

    assert code == 200 and body["success"] is True
    assert body["status"] == "human_review"
    assert "already has" in body["message"]
    assert task_control.read_control(spec_dir)["reviewDetail"] == body["message"]
    audit.assert_not_awaited()


def test_a_spec_tfactory_already_has_leaves_a_waiting_question(spec_dir):
    task_control.write_control(
        spec_dir, status="human_review", review_reason="needs_input"
    )

    code, body, _ = _run(spec_dir, TAKEN)

    assert code == 200 and "status" not in body
    assert "already has" in body["message"]
    assert task_control.read_control(spec_dir)["reviewReason"] == "needs_input"


@pytest.mark.parametrize(
    ("error", "unreached"),
    [(httpx.ConnectError("refused"), True), (httpx.ReadTimeout("slow"), None)],
)
def test_only_a_connect_error_is_marked_unreached(error, unreached):
    result = asyncio.run(
        send_handoff(
            {},
            config={"base_url": "http://tfactory.invalid"},
            poster=AsyncMock(side_effect=error),
        )
    )

    assert result.get("unreached") is unreached


@pytest.mark.parametrize(
    ("result", "rows"),
    [
        (JSONResponse(status_code=409, content={"success": False}), []),
        (
            {"routed_to": "tfactory", "transport": SENT},
            [audit_service.ACTION_MCP_TASK_START, audit_service.ACTION_TASK_HANDOFF],
        ),
        (
            {"routed_to": "tfactory", "transport": TAKEN},
            [audit_service.ACTION_MCP_TASK_START],
        ),
    ],
)
async def test_mcp_start_audits_what_happened(result, rows):
    with (
        patch.object(router, "_read_json_body", new=AsyncMock(return_value={})),
        patch.object(router, "_audit_mcp_write", new=AsyncMock()) as audit,
        patch.object(execution, "start_task", new=AsyncMock(return_value=result)),
    ):
        answer = await router.proxy_start_task("p:001-x", MagicMock(), key=MagicMock())

    assert answer is result
    assert [c.args[1] for c in audit.await_args_list] == rows


def test_a_hand_over_by_the_answer_retry_is_audited_as_the_answerer(spec_dir):
    """The retry has no access: the request it builds names who answered."""
    raw = Request({"type": "http", "headers": [], "state": {"user": {"id": "u1"}}})
    with patch.object(audit_service, "log_audit_event_bg", new=AsyncMock()) as log:
        _start(spec_dir, AsyncMock(return_value=SENT), raw_request=raw, _access=None)

    log.assert_awaited_once()
    assert log.await_args is not None
    assert log.await_args.kwargs["action"] == execution.ACTION_TASK_HANDOFF
    assert log.await_args.kwargs["user_id"] == "u1"
