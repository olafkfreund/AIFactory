"""Tests for the 8 task-control MCP tools.

Each tool is a thin wrapper over a REST call; we stub ``http_client.request``
and verify:
- the tool calls the right HTTP method + path + params
- the tool returns the MCP ``content[]`` envelope shape
- read tools' lean projections drop heavy fields
- write tools include the audit-able verb in their response shape
- MCPHTTPError propagates as an ``isError`` content block (not a raised exception)
"""

from __future__ import annotations

import sys
from unittest.mock import MagicMock

# conftest.py pre-mocks claude_agent_sdk to support test files that don't
# need the real SDK. These tests DO need the real SDK so the ``@tool``
# decorator produces actual SdkMcpTool dataclasses (not MagicMocks).
# Drop the mock before importing task_control so the import binds to the
# real ``tool`` decorator.
if isinstance(sys.modules.get("claude_agent_sdk"), MagicMock):
    sys.modules.pop("claude_agent_sdk", None)
    sys.modules.pop("claude_agent_sdk.types", None)
    # And drop the module-under-test so it re-imports the real SDK.
    sys.modules.pop("agents.tools_pkg.tools.task_control", None)

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from agents.tools_pkg import http_client as hc
from agents.tools_pkg.tools.task_control import create_task_control_tools


@pytest.fixture
def tools_by_name():
    """Return ``{name: handler}`` for the 8 task-control tools.

    The Claude Agent SDK's ``@tool`` decorator produces an ``SdkMcpTool``
    dataclass with ``.name``, ``.description``, ``.input_schema`` and
    ``.handler``. Tests invoke ``.handler(args)`` directly.
    """
    tools = create_task_control_tools()
    assert tools, "claude_agent_sdk not available"
    return {t.name: t.handler for t in tools}


def _make_request_stub(monkeypatch, response, captured=None):
    """Patch ``hc.request`` (the symbol the tools import) with a stub.

    ``response`` can be a callable ``(method, path, **kwargs) -> Any``
    or a static return value.
    """

    async def stub(method, path, **kwargs):
        if captured is not None:
            captured.append({"method": method, "path": path, "kwargs": kwargs})
        if callable(response):
            return response(method, path, **kwargs)
        return response

    # Both the import site and the module level need to see the stub.
    monkeypatch.setattr("agents.tools_pkg.tools.task_control.request", stub)


def _content_text(result: dict[str, Any]) -> str:
    """Extract the text block from an MCP tool result."""
    assert "content" in result
    assert isinstance(result["content"], list)
    assert result["content"][0]["type"] == "text"
    text = result["content"][0]["text"]
    assert isinstance(text, str)
    return text


# ── Catalog presence ────────────────────────────────────────────────


def test_answer_question_passes_on_a_persons_answer() -> None:
    text = next(
        t.description
        for t in create_task_control_tools()
        if t.name == "answer_question"
    )
    assert "Pass on what a person said; do not answer it yourself." in text


def test_all_eight_tools_registered():
    tools = create_task_control_tools()
    names = {t.name for t in tools}
    expected = {
        "task_list",
        "task_running",
        "task_get",
        "task_status",
        "task_get_logs",
        "task_start",
        "task_stop",
        "task_approve_plan",
    }
    assert expected.issubset(names), f"missing: {expected - names}"


@pytest.mark.parametrize(
    "case",
    [
        ("questions_pending", "GET", 200, "result"),
        ("questions_pending", "GET", 403, "refusal_ownerless_or_legacy_key"),
        ("answer_question", "POST", 200, "result"),
        ("answer_question", "POST", 403, "refusal_ownerless_or_legacy_key"),
        ("answer_question", "POST", 403, "refusal_approval"),
        ("answer_question", "POST", 404, "question_not_found"),
        ("answer_question", "POST", 409, "already_answered"),
        ("answer_question", "POST", 422, "invalid_answer"),
    ],
)
async def test_question_tools_use_scoped_proxy(
    tools_by_name: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]],
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[str, str, int, str],
) -> None:
    tool_name, method, status, contract_key = case
    fixture = json.loads(
        (Path(__file__).parent / "fixtures/questions_api.json").read_text()
    )
    contract = fixture["mcp"][tool_name]
    args = dict(contract["arguments"])
    if tool_name == "answer_question":
        args["task_id"] = f"project:{args['task_id']}"
    if status == 200:
        payload = (
            fixture["answer_factual"]["response"]["body"]
            if tool_name == "answer_question"
            else contract["result"]
        )
    elif status == 403:
        payload = dict(fixture["mcp"]["answer_question"][contract_key])
        if contract_key == "refusal_approval":
            payload["portal_url"] += "/" + "a" * 300
    else:
        payload = {"error": fixture["errors"][contract_key]["body"]["detail"]}
    captured = []

    def respond(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        body = dict(payload)
        if status >= 400:
            body["detail"] = body.pop("error")
        return httpx.Response(status, json=body)

    monkeypatch.setattr(hc, "_read_token", lambda: "acw_fake")
    async with httpx.AsyncClient(
        base_url="http://local.test", transport=httpx.MockTransport(respond)
    ) as client:

        async def get_client() -> httpx.AsyncClient:
            return client

        monkeypatch.setattr(hc._state, "get_client", get_client)
        result = await tools_by_name[tool_name](args)
    assert result.get("isError", False) is (status >= 400)
    assert json.loads(_content_text(result)) == payload
    [request] = captured
    assert request.method == method
    assert request.headers["Authorization"] == "Bearer acw_fake"
    if tool_name == "questions_pending":
        assert request.url.path == "/api/mcp-stdio/questions/pending"
    else:
        assert request.url.path == (
            f"/api/mcp-stdio/tasks/{args['task_id']}/questions/{args['qid']}/answer"
        )
        assert json.loads(request.content) == {"answer": args["answer"]}


async def test_non_question_tool_keeps_scope_error_message(
    tools_by_name: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = '{"detail":"missing mcp:read"}'
    monkeypatch.setattr(hc, "_read_token", lambda: "acw_fake")
    async with httpx.AsyncClient(
        base_url="http://local.test",
        transport=httpx.MockTransport(lambda _: httpx.Response(403, text=body)),
    ) as client:

        async def get_client() -> httpx.AsyncClient:
            return client

        monkeypatch.setattr(hc._state, "get_client", get_client)
        result = await tools_by_name["task_list"]({})
    assert result["isError"] is True
    assert _content_text(result) == (
        f"Error: AIFactory MCP key lacks the required scope: {body} — "
        "mint a new key with the right scope in Settings → API Keys."
    )


# ── Read tools ──────────────────────────────────────────────────────


async def test_task_list_calls_correct_endpoint(tools_by_name, monkeypatch):
    captured: list = []
    _make_request_stub(
        monkeypatch,
        [{"id": "t1", "title": "task one", "status": "running", "project_id": "p1"}],
        captured,
    )
    result = await tools_by_name["task_list"]({"status": "running", "limit": 10})

    assert captured[0]["method"] == "GET"
    assert captured[0]["path"] == "/api/tasks"
    assert captured[0]["kwargs"]["params"] == {"status": "running", "limit": 10}

    payload = json.loads(_content_text(result))
    assert payload["count"] == 1
    assert payload["tasks"][0]["id"] == "t1"


async def test_task_list_handles_wrapped_response(tools_by_name, monkeypatch):
    """Server may return ``{tasks: [...]}`` instead of a bare list."""
    _make_request_stub(monkeypatch, {"tasks": [{"id": "t9", "title": "x"}]})
    result = await tools_by_name["task_list"]({})
    payload = json.loads(_content_text(result))
    assert payload["count"] == 1
    assert payload["tasks"][0]["id"] == "t9"


async def test_task_running(tools_by_name, monkeypatch):
    captured: list = []
    _make_request_stub(
        monkeypatch,
        [{"id": "t2", "title": "running task", "phase": "coding"}],
        captured,
    )
    result = await tools_by_name["task_running"]({})
    assert captured[0]["path"] == "/api/tasks/running"
    payload = json.loads(_content_text(result))
    assert payload["count"] == 1
    assert payload["running"][0]["phase"] == "coding"


async def test_task_running_keeps_string_ids(tools_by_name, monkeypatch):
    """#2144: /api/tasks/running returns bare ids; they were all dropped."""
    _make_request_stub(monkeypatch, {"tasks": ["proj:001-demo"], "count": 1})
    payload = json.loads(_content_text(await tools_by_name["task_running"]({})))
    assert payload["count"] == 1
    assert payload["running"][0]["id"] == "proj:001-demo"
    assert payload["running"][0]["project_id"] == "proj"


async def test_agent_status_shows_phase_progress_and_queue(tools_by_name, monkeypatch):
    """#2144: phase/progress from /status win over the board status."""
    _make_request_stub(
        monkeypatch,
        lambda _m, path, **_k: (
            {
                "is_running": True,
                "phase": "coding",
                "overall_progress": 40,
                "current_subtask": "Add pagination",
                "queued": False,
            }
            if path.endswith("/status")
            else {"status": "backlog"}
        ),
    )
    out = json.loads(
        _content_text(await tools_by_name["agent_status"]({"task_id": "p:s"}))
    )
    assert out["phase"] == "coding"
    assert out["overall_progress"] == 40
    assert out["current_subtask_title"] == "Add pagination"
    assert out["queued"] is False


async def test_task_get_truncates_heavy_fields(tools_by_name, monkeypatch):
    huge_plan = "x" * 5000
    _make_request_stub(
        monkeypatch,
        {
            "id": "t1",
            "implementation_plan_json": huge_plan,
            "requirements_json": huge_plan,
            "status": "running",
        },
    )
    result = await tools_by_name["task_get"]({"task_id": "t1"})
    payload = json.loads(_content_text(result))
    assert "[truncated]" in payload["implementation_plan_json"]
    assert "[truncated]" in payload["requirements_json"]
    # Non-heavy field passes through
    assert payload["id"] == "t1"
    assert payload["status"] == "running"


async def test_task_status_endpoint(tools_by_name, monkeypatch):
    captured: list = []
    _make_request_stub(
        monkeypatch,
        {"phase": "planning", "overall_progress": 25, "model_in_use": "sonnet"},
        captured,
    )
    result = await tools_by_name["task_status"]({"task_id": "t3"})
    assert captured[0]["path"] == "/api/tasks/t3/status"
    payload = json.loads(_content_text(result))
    assert payload["phase"] == "planning"


async def test_task_get_logs_caps_at_500(tools_by_name, monkeypatch):
    captured: list = []
    _make_request_stub(monkeypatch, {"logs": []}, captured)
    await tools_by_name["task_get_logs"]({"task_id": "t4", "tail": 10000})
    assert captured[0]["kwargs"]["params"] == {"tail": 500}


async def test_task_get_logs_default(tools_by_name, monkeypatch):
    captured: list = []
    _make_request_stub(monkeypatch, {"logs": []}, captured)
    await tools_by_name["task_get_logs"]({"task_id": "t4"})
    assert captured[0]["kwargs"]["params"] == {"tail": 100}


# ── Write tools ─────────────────────────────────────────────────────


async def test_task_start(tools_by_name, monkeypatch):
    captured: list = []
    _make_request_stub(monkeypatch, {"ok": True}, captured)
    result = await tools_by_name["task_start"]({"task_id": "t5"})
    assert captured[0]["method"] == "POST"
    assert captured[0]["path"] == "/api/tasks/t5/start"
    payload = json.loads(_content_text(result))
    assert payload["started"] is True
    assert payload["task_id"] == "t5"


async def test_task_stop(tools_by_name, monkeypatch):
    captured: list = []
    _make_request_stub(monkeypatch, {"ok": True}, captured)
    result = await tools_by_name["task_stop"]({"task_id": "t6"})
    assert captured[0]["method"] == "POST"
    assert captured[0]["path"] == "/api/tasks/t6/stop"
    payload = json.loads(_content_text(result))
    assert payload["stopped"] is True


async def test_task_approve_plan(tools_by_name, monkeypatch):
    captured: list = []
    _make_request_stub(monkeypatch, {"ok": True}, captured)
    result = await tools_by_name["task_approve_plan"]({"task_id": "t7"})
    assert captured[0]["path"] == "/api/tasks/t7/approve-plan"
    payload = json.loads(_content_text(result))
    assert payload["approved"] is True


# ── Error propagation ──────────────────────────────────────────────


async def test_http_error_becomes_isError_content(tools_by_name, monkeypatch):
    """MCPHTTPError must NOT raise — it should land as a content block."""

    async def raise_it(method, path, **kwargs):
        raise hc.MCPHTTPError("web-server not reachable at http://x — start it")

    monkeypatch.setattr("agents.tools_pkg.tools.task_control.request", raise_it)
    result = await tools_by_name["task_list"]({})
    assert result.get("isError") is True
    assert "not reachable" in _content_text(result)


async def test_write_error_does_not_silently_swallow(tools_by_name, monkeypatch):
    """Errors on writes must surface as visible failures."""

    async def raise_it(method, path, **kwargs):
        raise hc.MCPHTTPError("token rejected at ~/.aifactory/.token")

    monkeypatch.setattr("agents.tools_pkg.tools.task_control.request", raise_it)
    result = await tools_by_name["task_start"]({"task_id": "t8"})
    assert result.get("isError") is True
    assert "token rejected" in _content_text(result)


# ════════════════════════════════════════════════════════════════════
# M2 — destructive tools (confirm-gated) + extra read tools
# ════════════════════════════════════════════════════════════════════


def test_all_fifteen_tools_registered_after_m2():
    tools = create_task_control_tools()
    names = {t.name for t in tools}
    expected = {
        # M1
        "task_list",
        "task_running",
        "task_get",
        "task_status",
        "task_get_logs",
        "task_start",
        "task_stop",
        "task_approve_plan",
        # M2
        "task_create_and_run",
        "task_recover",
        "task_create_pr",
        "task_merge_pr",
        "task_get_diff",
        "project_list",
        "agent_status",
    }
    assert expected.issubset(names), f"missing: {expected - names}"


# ── Confirm-gate behavior ────────────────────────────────────────────


@pytest.mark.parametrize(
    "tool_name, args",
    [
        (
            "task_create_and_run",
            {"project_id": "p1", "title": "x", "description": "y"},
        ),
        ("task_recover", {"task_id": "t1"}),
        ("task_create_pr", {"task_id": "t1"}),
        ("task_merge_pr", {"task_id": "t1"}),
    ],
)
async def test_destructive_tool_refuses_without_confirm(
    tools_by_name, monkeypatch, tool_name, args
):
    """All 4 destructive M2 tools must refuse without confirm=true.

    Confirm-gate is structural — no REST call happens at all (so the
    monkeypatched request would NOT be invoked). We assert that AND the
    response shape so future regressions on either side fail loudly.
    """
    called = []

    async def stub(method, path, **kwargs):
        called.append((method, path))
        return {}

    monkeypatch.setattr("agents.tools_pkg.tools.task_control.request", stub)

    result = await tools_by_name[tool_name](args)
    payload = json.loads(_content_text(result))
    assert payload["requires_confirmation"] is True
    assert "to_proceed" in payload
    assert called == [], (
        f"{tool_name} hit the REST endpoint without confirm=true — confirm-gate broken"
    )


async def test_create_and_run_with_confirm_calls_endpoint(tools_by_name, monkeypatch):
    captured: list = []
    _make_request_stub(monkeypatch, {"task_id": "new123"}, captured)
    result = await tools_by_name["task_create_and_run"](
        {
            "project_id": "p1",
            "title": "Add login",
            "description": "Build a login form",
            "confirm": True,
        }
    )
    assert captured[0]["method"] == "POST"
    assert captured[0]["path"] == "/api/tasks/create-and-run"
    payload = json.loads(_content_text(result))
    assert payload["created_and_started"] is True


async def test_create_and_run_sends_identity_as_query_params(
    tools_by_name, monkeypatch
):
    """#1522: the endpoint declares these as Query(...), so a body-only call
    fails with 422 "Field required" on all three — every call, silently.

    The pre-existing tests passed throughout the outage because they asserted
    only the method, the path and the body.
    """
    captured: list = []
    _make_request_stub(monkeypatch, {"task_id": "x"}, captured)
    await tools_by_name["task_create_and_run"](
        {"project_id": "p1", "title": "t", "description": "d", "confirm": True}
    )
    kwargs = captured[0]["kwargs"]
    assert kwargs["params"] == {
        "project_id": "p1",
        "title": "t",
        "description": "d",
    }
    # They must NOT also ride in the body: CreateAndRunRequest does not
    # declare them, and duplicating them is how the shapes drifted apart.
    assert "project_id" not in kwargs.get("json", {})


def test_create_and_run_query_params_match_the_endpoint():
    """Contract: what the client puts in the query string is exactly what the
    route declares as Query(...). Asserting the client against itself is what
    let #1522 ship."""
    import inspect
    import sys
    from pathlib import Path

    # The web-server package is not on the path for this module (same shape as
    # tests/test_mcp_stdio_list_projects.py).
    sys.path.insert(0, str(Path(__file__).parent.parent / "apps" / "web-server"))

    from fastapi import params as fastapi_params
    from server.mcp_stdio.router import proxy_create_and_run_task

    declared = {
        name
        for name, prm in inspect.signature(proxy_create_and_run_task).parameters.items()
        if isinstance(prm.default, fastapi_params.Query)
    }
    assert declared == {"project_id", "title", "description"}, declared


async def test_create_and_run_forwards_provenance(tools_by_name, monkeypatch):
    """PFactory provenance (#332) is forwarded to the create-and-run endpoint."""
    captured: list = []
    _make_request_stub(monkeypatch, {"task_id": "new123"}, captured)
    await tools_by_name["task_create_and_run"](
        {
            "project_id": "p1",
            "title": "Add login",
            "description": "Build a login form",
            "provenance": {
                "session_id": "sess-1",
                "issue_number": 42,
                "source": "pfactory",
            },
            "confirm": True,
        }
    )
    body = captured[0]["kwargs"]["json"]
    assert body["provenance"] == {
        "session_id": "sess-1",
        "issue_number": 42,
        "source": "pfactory",
    }


async def test_create_and_run_without_provenance_omits_it(tools_by_name, monkeypatch):
    captured: list = []
    _make_request_stub(monkeypatch, {"task_id": "x"}, captured)
    await tools_by_name["task_create_and_run"](
        {"project_id": "p1", "title": "t", "description": "d", "confirm": True}
    )
    assert "provenance" not in captured[0]["kwargs"]["json"]


async def test_recover_with_confirm(tools_by_name, monkeypatch):
    captured: list = []
    _make_request_stub(monkeypatch, {"ok": True}, captured)
    result = await tools_by_name["task_recover"](
        {"task_id": "t1", "auto_restart": True, "confirm": True}
    )
    assert captured[0]["path"] == "/api/tasks/t1/recover"
    assert captured[0]["kwargs"]["json"] == {"auto_restart": True}
    payload = json.loads(_content_text(result))
    assert payload["recovered"] is True


async def test_create_pr_with_confirm(tools_by_name, monkeypatch):
    captured: list = []
    _make_request_stub(
        monkeypatch,
        {"pr_url": "https://github.com/x/y/pull/1", "pr_number": 1},
        captured,
    )
    result = await tools_by_name["task_create_pr"](
        {"task_id": "t1", "title": "Add X", "confirm": True}
    )
    assert captured[0]["path"] == "/api/tasks/t1/worktree/create-pr"
    payload = json.loads(_content_text(result))
    assert payload["created"] is True


async def test_merge_pr_with_confirm(tools_by_name, monkeypatch):
    captured: list = []
    _make_request_stub(monkeypatch, {"merged": True, "sha": "abc"}, captured)
    result = await tools_by_name["task_merge_pr"](
        {"task_id": "t1", "merge_method": "squash", "confirm": True}
    )
    assert captured[0]["path"] == "/api/tasks/t1/worktree/merge"
    assert captured[0]["kwargs"]["json"] == {"merge_method": "squash"}
    payload = json.loads(_content_text(result))
    assert payload["merged"] is True


# ── M2 read tools ─────────────────────────────────────────────────


async def test_task_get_diff_truncates_at_max_lines(tools_by_name, monkeypatch):
    big_diff = "\n".join(f"+ line {i}" for i in range(5000))
    _make_request_stub(monkeypatch, {"diff": big_diff})
    result = await tools_by_name["task_get_diff"]({"task_id": "t1", "max_lines": 100})
    payload = json.loads(_content_text(result))
    assert payload["truncated"] is True
    assert payload["lines"] == 101  # 100 lines + truncation marker
    assert "[truncated after 100 lines]" in payload["diff"]


async def test_task_get_diff_under_limit_not_truncated(tools_by_name, monkeypatch):
    small_diff = "\n".join(f"+ line {i}" for i in range(10))
    _make_request_stub(monkeypatch, {"diff": small_diff})
    result = await tools_by_name["task_get_diff"]({"task_id": "t1"})
    payload = json.loads(_content_text(result))
    assert payload["truncated"] is False
    assert payload["lines"] == 10


async def test_task_get_diff_handles_raw_string_response(tools_by_name, monkeypatch):
    """Server might return the diff as raw text, not wrapped — handle both."""
    _make_request_stub(monkeypatch, "diff --git a/x b/x\n+ change")
    result = await tools_by_name["task_get_diff"]({"task_id": "t1"})
    payload = json.loads(_content_text(result))
    assert "change" in payload["diff"]


async def test_project_list(tools_by_name, monkeypatch):
    _make_request_stub(
        monkeypatch,
        [
            {"id": "p1", "name": "alpha", "path": "/x", "git_provider": "github"},
            {"id": "p2", "name": "beta", "path": "/y", "gitProvider": "gitlab"},
        ],
    )
    result = await tools_by_name["project_list"]({})
    payload = json.loads(_content_text(result))
    assert payload["count"] == 2
    # Both camelCase (gitProvider) and snake_case (git_provider) normalize
    assert payload["projects"][0]["git_provider"] == "github"
    assert payload["projects"][1]["git_provider"] == "gitlab"


async def test_agent_status_combines_two_endpoints(tools_by_name, monkeypatch):
    """agent_status makes 2 REST calls and merges them into one payload."""
    calls: list = []

    async def stub(method, path, **kwargs):
        calls.append(path)
        if path.endswith("/status"):
            return {
                "phase": "coding",
                "overall_progress": 42,
                "model_in_use": "sonnet-4-6",
                "current_subtask_id": "st-3",
                "current_subtask": "Wire login endpoint",
            }
        # Full task
        return {
            "id": "t1",
            "phaseModels": {"coding": "sonnet-4-6", "planning": "opus-4-7"},
        }

    monkeypatch.setattr("agents.tools_pkg.tools.task_control.request", stub)

    result = await tools_by_name["agent_status"]({"task_id": "t1"})
    payload = json.loads(_content_text(result))
    # Both endpoints hit
    assert "/api/tasks/t1/status" in calls
    assert "/api/tasks/t1" in calls
    # Merged into a single coherent shape
    assert payload["phase"] == "coding"
    assert payload["model"] == "sonnet-4-6"
    assert payload["overall_progress"] == 42
    assert payload["current_subtask_title"] == "Wire login endpoint"


# ── task_apply_correction (TFactory→AIFactory hand-back, #317) ──────────


async def test_apply_correction_confirm_gate_makes_no_call(tools_by_name, monkeypatch):
    """Without confirm, the tool returns a confirm-gate and hits no endpoint."""
    calls: list = []
    monkeypatch.setattr(
        "agents.tools_pkg.tools.task_control.request",
        lambda *a, **k: calls.append(a) or {},
    )
    result = await tools_by_name["task_apply_correction"](
        {"project_id": "demo", "spec_id": "001-login", "fix_request_md": "fix it"}
    )
    payload = json.loads(_content_text(result))
    assert payload.get("confirm_required") or "confirm" in json.dumps(payload).lower()
    assert calls == []  # gated — no REST call


async def test_apply_correction_posts_to_route(tools_by_name, monkeypatch):
    """With confirm, it POSTs the fix-request to the apply-correction route."""
    captured: list = []

    async def stub(method, path, **kwargs):
        captured.append({"method": method, "path": path, "kwargs": kwargs})
        return {"success": True, "started": True, "status": "qa_fixing"}

    monkeypatch.setattr("agents.tools_pkg.tools.task_control.request", stub)

    result = await tools_by_name["task_apply_correction"](
        {
            "project_id": "demo",
            "spec_id": "001-login",
            "fix_request_md": "Login returns 500; fix it.",
            "source": "triage",
            "confirm": True,
        }
    )
    payload = json.loads(_content_text(result))
    assert payload["correction_applied"] is True
    assert captured[0]["method"] == "POST"
    assert captured[0]["path"] == "/api/tasks/demo:001-login/apply-correction"
    body = captured[0]["kwargs"]["json"]
    assert body["fix_request_md"] == "Login returns 500; fix it."
    assert body["source"] == "triage"
    assert body["confirm"] is True


async def test_apply_correction_forwards_triage_only_when_given(
    tools_by_name, monkeypatch
):
    captured: list = []
    _make_request_stub(monkeypatch, {"success": True}, captured)
    args = {
        "project_id": "demo",
        "spec_id": "001-login",
        "fix_request_md": "Fix login",
        "confirm": True,
    }
    triage = {
        "contract_version": "handback-triage-1",
        "source": "triage",
        "failing_tests": [{"test_id": "login", "reason": "HTTP 500"}],
        "manifest_hash": "abc",
        "correlation_key": "run-1",
    }

    await tools_by_name["task_apply_correction"]({**args, "triage": triage})
    await tools_by_name["task_apply_correction"](args)

    assert captured[0]["kwargs"]["json"]["triage"] == triage
    assert "triage" not in captured[1]["kwargs"]["json"]


async def test_apply_correction_422_without_triage_explains_requirement(
    tools_by_name, monkeypatch
):
    async def stub(method, path, **kwargs):
        raise hc.MCPHTTPError(
            "AIFactory web-server returned HTTP 422: triage report missing"
        )

    monkeypatch.setattr("agents.tools_pkg.tools.task_control.request", stub)
    result = await tools_by_name["task_apply_correction"](
        {
            "project_id": "demo",
            "spec_id": "001-login",
            "fix_request_md": "Fix login",
            "confirm": True,
        }
    )

    assert result["isError"] is True
    text = _content_text(result)
    assert "pass triage" in text
    assert "APP_REQUIRE_CORRECTION_TRIAGE" in text
    assert "triage report missing" in text


async def test_apply_correction_refused_handback_reports_not_applied(
    tools_by_name, monkeypatch
):
    """A refused handback returns correction_applied False with details."""
    _make_request_stub(
        monkeypatch,
        {
            "success": False,
            "rejected": True,
            "started": False,
            "stale": True,
            "error": "stale handback",
        },
    )
    result = await tools_by_name["task_apply_correction"](
        {
            "project_id": "demo",
            "spec_id": "001-login",
            "fix_request_md": "Fix login",
            "confirm": True,
        }
    )
    payload = json.loads(_content_text(result))
    assert payload["correction_applied"] is False
    assert payload["details"]["rejected"] is True


async def test_apply_correction_duplicate_handback_reports_applied(
    tools_by_name, monkeypatch
):
    """A duplicate handback returns correction_applied True."""
    _make_request_stub(
        monkeypatch,
        {"success": True, "started": False, "duplicate": True},
    )
    result = await tools_by_name["task_apply_correction"](
        {
            "project_id": "demo",
            "spec_id": "001-login",
            "fix_request_md": "Fix login",
            "confirm": True,
        }
    )
    payload = json.loads(_content_text(result))
    assert payload["correction_applied"] is True
