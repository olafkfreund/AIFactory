"""FastAPI routes for the Remote HTTP+SSE MCP server.

Two routes:
  * ``GET  /api/mcp/sse``         — SSE event stream the MCP client subscribes to
  * ``POST /api/mcp/messages/``   — client-to-server JSON-RPC messages

Both routes bypass ``TokenAuthMiddleware``'s scheme — the global middleware
expects JWT or the legacy ``API_TOKEN``; MCP clients send their ``acw_``
key + scopes instead. The mount in ``main.py`` adds ``/api/mcp/`` to
``PUBLIC_PREFIXES`` so the middleware lets the request through and our
own ``mcp_remote.auth.authenticate`` does the work.

The MCP server delegates ``tools/list`` and ``tools/call`` to
``mcp_remote.tools``. Anything else (resources, prompts, sampling)
isn't supported in V1; the SDK returns the standard JSON-RPC
``method not found`` error.
"""

from __future__ import annotations

import contextvars
import logging
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import JSONResponse, Response
from mcp.server.lowlevel import Server
from mcp.server.sse import SseServerTransport
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    TextContent,
    Tool,
)
from starlette.types import Receive, Scope, Send

from server.error_ref import client_error
from server.tenancy import current_request_tenant

from .auth import AuthenticatedKey, MCPAuthError, authenticate
from .tools import dispatch_tool_call, get_tool_definitions

logger = logging.getLogger(__name__)


# ContextVar for the current request's authenticated key. The tool
# handler reads this — we can't pass it through the MCP SDK's call
# signature.
_current_key: contextvars.ContextVar[AuthenticatedKey | None] = contextvars.ContextVar(
    "mcp_remote_current_key", default=None
)


async def _list_tools(_ctx: Any, _params: Any) -> ListToolsResult:
    """Return the static tool catalog. No auth check — discovery is open."""
    return ListToolsResult(
        tools=[
            Tool(
                name=d["name"],
                description=d["description"],
                inputSchema=d["inputSchema"],
            )
            for d in get_tool_definitions()
        ]
    )


async def _call_tool(_ctx: Any, params: CallToolRequestParams) -> CallToolResult:
    """Dispatch a tool call — auth + scope check + result envelope."""
    key = _current_key.get()
    if key is None:
        # Shouldn't happen — the route handler sets it before delegating.
        # If it does, treat as unauthenticated so we never accidentally
        # serve a tool without a key.
        return CallToolResult(
            content=[TextContent(type="text", text="Error: missing auth context")],
            is_error=True,
        )
    result = await dispatch_tool_call(params.name, params.arguments, key)
    return CallToolResult(
        content=[
            TextContent(type="text", text=b.get("text", ""))
            for b in result.get("content", [])
        ],
        is_error=bool(result.get("isError")),
    )


_mcp_server: Server = Server(
    "aifactory-remote",
    version="1.0.0",
    on_list_tools=_list_tools,
    on_call_tool=_call_tool,
)


# SSE transport instance — endpoint is the path where the client posts
# messages back to. Matches the path the messages route handles.
# Note: ``/api/mcp/`` is already used by ``routes/git.py::mcp_router``
# for the MCP-Git-provider feature; we use ``/api/mcp-remote/`` to keep
# the two surfaces independent.
_sse_transport = SseServerTransport("/api/mcp-remote/messages/")

# The transport generates the session ID in its endpoint event. Bind it to
# the opening key and tenant before exposing it to the client.
_session_keys: dict[str, tuple[str, str | None]] = {}
_ENDPOINT_EVENT = re.compile(
    rb"event: endpoint\r?\ndata: [^\r\n]*[?&]session_id=([0-9a-f]{32})\r?\n"
)


# ---------------------------------------------------------------------------
# FastAPI router — mounted by main.py when ``is_enabled()`` is true
# ---------------------------------------------------------------------------

router = APIRouter(prefix="/api/mcp-remote", tags=["MCP-Remote"])


class _TransportResponse(Response):
    """The MCP transport has already sent the ASGI response."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        pass


@router.get("/sse")
async def sse_endpoint(request: Request) -> Response:
    """SSE connection endpoint — long-lived event stream for one MCP client.

    The client sends an ``Authorization: Bearer acw_<key>`` header. We
    validate it via our adapter (NOT the legacy middleware), set the
    ContextVar, then hand off to ``SseServerTransport.connect_sse``
    which holds the connection open and dispatches incoming messages.
    """
    try:
        key = await authenticate(request.headers.get("Authorization"))
    except MCPAuthError as exc:
        return JSONResponse(
            {"error": client_error(logger, "sse endpoint failed", exc)},
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    session_ids: list[str] = []
    first_body = [True]
    session_key = (key.key_id, current_request_tenant())

    async def send(message: Any) -> None:
        if first_body[0] and message.get("type") == "http.response.body":
            first_body[0] = False
            match = _ENDPOINT_EVENT.match(message.get("body", b""))
            if match:
                session_ids.append(match.group(1).decode())
                _session_keys[session_ids[0]] = session_key
        await request._send(message)

    token = _current_key.set(key)
    try:
        async with _sse_transport.connect_sse(request.scope, request.receive, send) as (
            read_stream,
            write_stream,
        ):
            await _mcp_server.run(
                read_stream, write_stream, _mcp_server.create_initialization_options()
            )
    finally:
        _current_key.reset(token)
        for session_id in session_ids:
            _session_keys.pop(session_id, None)
    return _TransportResponse()


@router.post("/messages/")
async def messages_endpoint(request: Request) -> Response:
    """Inbound JSON-RPC message endpoint for the SSE transport.

    SseServerTransport's ``handle_post_message`` does the body parsing
    and delivery into the active SSE session. We authenticate per-call
    here too because the SSE session's auth context is per-connection
    but message posts come on separate HTTP requests.
    """
    try:
        key = await authenticate(request.headers.get("Authorization"))
    except MCPAuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=client_error(logger, "messages endpoint failed", exc),
        ) from exc
    # Only the key and tenant that opened the SSE session may post to it.
    session_id = request.query_params.get("session_id", "")
    session_key, session_tenant = _session_keys.get(session_id, (None, None))
    if session_key != key.key_id or session_tenant != current_request_tenant():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "This MCP session belongs to another API key"
                if session_key != key.key_id
                else "This MCP session belongs to another tenant"
            ),
        )
    # mcp 2.x gives each message the POSTer's contextvars, so tools read the
    # session owner's key from here.
    token = _current_key.set(key)
    try:
        await _sse_transport.handle_post_message(
            request.scope, request.receive, request._send
        )
    finally:
        _current_key.reset(token)
    return _TransportResponse()
