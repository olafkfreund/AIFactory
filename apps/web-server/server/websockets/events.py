"""
Global Events WebSocket with per-client tenant, organization and user routing.

Supports project-org and user-targeted delivery. When a JWT-authenticated
user connects, project events reach only members of the relevant organization.
Legacy bearer tokens bypass organization routing when full access is enabled.

Epic #35 #40 PR-1: the three public functions (``broadcast_event``,
``send_to_user``, ``send_to_org``) are now thin shims over
``event_bus.publish_event``. Setting ``REDIS_URL`` enables cross-replica
delivery; leaving it unset keeps delivery in-process.
"""

import asyncio
import json
import logging
import time
from typing import Any

from factory_common.logsafe import sanitize_log
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from server.auth import (
    WebSocketAuthError,
    _ws_acw_principal,
    _ws_extract_token,
    authenticate_websocket,
)
from server.project_registry import load_projects
from server.routes.project_authz import guarded_by, project_guard
from server.tenancy import multi_tenant_enabled

from . import event_bus
from .event_bus import (
    ConnectedClient,
    OrgScope,
    UserScope,
    active_connections,
    register_client,
    unregister_client,
    update_client_orgs,
)

logger = logging.getLogger(__name__)
SERVICE_ONLY_ORG = ""
_ORG_CACHE_SECONDS = 30.0
_KEY_RECHECK_SECONDS = 300
_org_cache: dict[str, tuple[float, str | None, bool, str | None]] = {}

router = APIRouter()


# Re-export so any external code that imported these from events.py
# (legacy module path) keeps working unchanged.
__all__ = [
    "ConnectedClient",
    "active_connections",
    "broadcast_event",
    "emit_changelog_progress",
    "emit_insights_chunk",
    "emit_insights_status",
    "emit_profile_switch",
    "emit_subtask_update",
    "emit_task_error",
    "emit_task_log",
    "emit_task_logs_stream",
    "emit_task_progress",
    "emit_task_status",
    "emit_task_update",
    "router",
    "send_to_org",
    "send_to_user",
    "update_client_orgs",
]


# ---------------------------------------------------------------------------
# Public event-emit functions — thin shims over the event bus.
#
# The 65+ call sites across the codebase use these. Their signatures
# stay frozen; only the internals route through the bus so a single
# code change unlocks cross-replica delivery for everyone.
# ---------------------------------------------------------------------------


async def broadcast_event(event_type: str, payload: dict):
    """Route an event by its project organization."""
    outgoing = payload.copy()
    org = _event_org(outgoing)
    await event_bus.publish_event(
        OrgScope(org_id=org or SERVICE_ONLY_ORG), event_type, outgoing
    )


def _event_org(payload: dict[str, Any]) -> str | None:
    stamp_tenant = multi_tenant_enabled()
    payload.pop(event_bus.PROJECT_TENANT_FIELD, None)
    try:
        routing_payload = (
            payload
            if stamp_tenant
            else {
                "projectId": payload.get("projectId"),
                "taskId": payload.get("taskId"),
            }
        )
        pid = event_bus.event_project_id(routing_payload)
        if pid is None:
            return None
        now = time.monotonic()
        cached = _org_cache.get(pid)
        # A project's org and tenant may be up to 30 s stale here; delivery
        # re-checks the receiver's project role, and a tenant rarely changes.
        if cached is None or now - cached[0] >= _ORG_CACHE_SECONDS:
            project = load_projects().get(pid)
            cached = (
                now,
                (project or {}).get("org_id") or None,
                project is not None,
                (project or {}).get("tenant_id"),
            )
            _org_cache[pid] = cached
        _, org, found, tenant = cached
        if stamp_tenant and found:
            payload[event_bus.PROJECT_TENANT_FIELD] = tenant
        return org
    except Exception:  # noqa: BLE001 - unreadable registry must fail closed
        return None


async def send_to_user(user_id: str, event_type: str, payload: dict):
    """Send an event to a specific user (all their connections)."""
    if multi_tenant_enabled():
        payload = payload.copy()
        _event_org(payload)
    await event_bus.publish_event(UserScope(user_id=user_id), event_type, payload)


async def emit_org_less(
    principal: object, event_type: str, payload: dict[str, Any]
) -> None:
    """Send an event that has no org to the human who started it, else to service clients."""
    if (
        isinstance(principal, dict)
        and principal.get("id")
        and not principal.get("is_service")
    ):
        await send_to_user(str(principal["id"]), event_type, payload)
    else:
        await send_to_org(SERVICE_ONLY_ORG, event_type, payload)


async def send_to_org(org_id: str, event_type: str, payload: dict):
    """Send an event only to members of a specific organization.

    Falls back to broadcast for legacy (non-JWT) connections so they
    aren't excluded.
    """
    if multi_tenant_enabled():
        payload = payload.copy()
        _event_org(payload)
    await event_bus.publish_event(OrgScope(org_id=org_id), event_type, payload)


# ---------------------------------------------------------------------------
# WebSocket endpoint
# ---------------------------------------------------------------------------


async def _load_org_ids(
    client: ConnectedClient, user_info: dict[str, Any] | None
) -> bool:
    """Load the user's org memberships for routing; a failed lookup leaves none.

    Returns False only when the lookup raised (#312); success, an empty
    membership and the no-user case return True.
    """
    if not (user_info and user_info.get("id")):
        return True
    try:
        from sqlalchemy import select

        from ..database import OrgMember
        from ..database.engine import async_session_factory

        async with async_session_factory() as session:
            result = await session.execute(
                select(OrgMember.org_id).where(OrgMember.user_id == user_info["id"])
            )
            org_ids = {row[0] for row in result.all()}
            if user_info.get("org_id"):
                org_ids &= {user_info["org_id"]}
            client.org_ids = org_ids
    except Exception as exc:  # noqa: BLE001 - fail closed, then tell the caller
        client.org_ids = set()
        logger.warning(
            "Could not load org memberships for WS client: %s", type(exc).__name__
        )
        return False
    return True


@project_guard
async def _org_lookup_ok(
    websocket: WebSocket, client: ConnectedClient, user_info: dict[str, Any] | None
) -> bool:
    """Load orgs; on failure close a key (machine) socket with 1011 so it reconnects.

    Human sockets stay open: the browser reconnect drops its handlers (#312).
    """
    if await _load_org_ids(client, user_info):
        return True
    if (user_info or {}).get("api_key_id"):
        await websocket.close(code=1011)
        return False
    return True


@router.websocket("/ws/events")
@guarded_by(_org_lookup_ok)
async def events_websocket(websocket: WebSocket):  # noqa: PLR0912 - already branchy; #312 adds guards
    """WebSocket endpoint for global events."""
    await websocket.accept()

    # Authenticate — get user info if JWT, None for legacy token
    try:
        user_info = await authenticate_websocket(websocket)
    except WebSocketAuthError:
        return

    client = register_client(websocket, user_info)
    # Only a key principal carries api_key_id; a legacy or DISABLE_AUTH socket
    # whose token merely starts with acw_ is not re-checked.
    key_token = (
        _ws_extract_token(websocket) if (user_info or {}).get("api_key_id") else None
    )
    if not key_token or not key_token.startswith("acw_"):
        key_token = None
    last_key_check = time.monotonic()

    try:
        if not await _org_lookup_ok(websocket, client, user_info):
            return
        # Keep connection alive and listen for pings
        while True:
            if (
                client.user_id
                and time.monotonic() - last_key_check >= _KEY_RECHECK_SECONDS
            ):
                if key_token:
                    principal = await _ws_acw_principal(key_token)
                    if principal is None or not principal.get("id"):
                        await websocket.close(code=4401)
                        break
                    user_info = principal
                    client.principal = principal
                    org_id = principal.get("org_id")
                    client.key_org_id = str(org_id) if org_id else None
                    client.user_id = str(principal["id"])
                last_key_check = time.monotonic()
                if not await _org_lookup_ok(websocket, client, user_info):
                    break
            try:
                data = await asyncio.wait_for(websocket.receive_text(), timeout=30)

                # Handle ping/pong
                if data == "ping":
                    await websocket.send_text("pong")

            except TimeoutError:
                try:
                    await websocket.send_text(json.dumps({"type": "ping"}))
                except Exception:
                    break

    except WebSocketDisconnect:
        logger.debug("Events WebSocket client disconnected")
    except Exception:  # noqa: BLE001 - log the unexpected drop, then clean up in finally
        logger.warning("Events WebSocket closed unexpectedly", exc_info=True)
    finally:
        unregister_client(websocket)


# ---------------------------------------------------------------------------
# Helper functions for different event types
# ---------------------------------------------------------------------------


async def emit_task_progress(task_id: str, progress: dict):
    logging.getLogger(__name__).info(
        f"[WebSocket] Emitting task:progress - taskId: {task_id}, percentage: {progress.get('percentage', 'N/A')}%"
    )
    await broadcast_event("task:progress", {"taskId": task_id, **progress})


async def emit_task_error(task_id: str, error: str):
    logging.getLogger(__name__).info(
        f"[WebSocket] Emitting task:error - taskId: {sanitize_log(task_id)}, "
        f"error: {sanitize_log(error[:100])}..."
    )
    await broadcast_event("task:error", {"taskId": task_id, "error": error})


async def emit_task_status(task_id: str, status: str, review_reason: str | None = None):
    payload = {"taskId": task_id, "status": status}
    if review_reason:
        payload["reviewReason"] = review_reason
        logging.getLogger(__name__).info(
            f"[WebSocket] Emitting task:status - taskId: {sanitize_log(task_id)}, "
            f"status: {sanitize_log(status)}, "
            f"reviewReason: {sanitize_log(review_reason)}"
        )
    else:
        logging.getLogger(__name__).info(
            f"[WebSocket] Emitting task:status - taskId: {sanitize_log(task_id)}, "
            f"status: {sanitize_log(status)}"
        )
    await broadcast_event("task:status", payload)


async def emit_task_log(task_id: str, log: str):
    # Only log the first 50 chars to avoid flooding logs with full log content
    log_preview = sanitize_log(log[:50])
    logging.getLogger(__name__).debug(
        f"[WebSocket] Emitting task:log - taskId: {sanitize_log(task_id)}, "
        f"log: {log_preview}..."
    )
    await broadcast_event("task:log", {"taskId": task_id, "log": log})


async def emit_task_update(task_id: str, task_data: dict):
    """Emit task data update for frontend to refresh task card."""

    exec_progress = task_data.get("executionProgress", {})
    phase = exec_progress.get("phase", "N/A") if exec_progress else "N/A"
    progress = exec_progress.get("phaseProgress", "N/A") if exec_progress else "N/A"
    logging.getLogger(__name__).info(
        f"[WebSocket] Emitting task:update - taskId: {sanitize_log(task_id)}, "
        f"phase: {sanitize_log(phase)}, progress: {sanitize_log(progress)}%"
    )
    await broadcast_event("task:update", {"taskId": task_id, **task_data})


async def emit_changelog_progress(project_id: str, progress: dict):
    await broadcast_event("changelog:progress", {"projectId": project_id, **progress})


async def emit_insights_chunk(project_id: str, chunk: str):
    await broadcast_event("insights:chunk", {"projectId": project_id, "chunk": chunk})


async def emit_insights_status(project_id: str, status: str):
    await broadcast_event(
        "insights:status", {"projectId": project_id, "status": status}
    )


async def emit_profile_switch(task_id: str, switch_data: dict):
    """Emit profile switch event for reactive failover."""

    from_profile = switch_data.get("fromProfile", "N/A")
    to_profile = switch_data.get("toProfile", "N/A")
    logging.getLogger(__name__).info(
        f"[WebSocket] Emitting task:profile-switch - taskId: {task_id}, from: {from_profile}, to: {to_profile}"
    )
    await broadcast_event("task:profile-switch", {"taskId": task_id, **switch_data})


async def emit_task_logs_stream(
    spec_id: str, chunk: dict[str, Any], project_id: str | None = None
) -> None:
    """Emit a task log chunk for real-time streaming to open task detail modals.

    This event streams individual log entries as they're added to task_logs.json,
    enabling live updates in the frontend without file polling.

    Args:
        spec_id: The spec/task identifier (e.g., "007-task-update-progress-logs")
        chunk: The log chunk dict matching TaskLogStreamChunk interface:
            - type: 'text' | 'tool_start' | 'tool_end' | 'phase_start' | 'phase_end' | 'error'
            - content: (optional) Log message content
            - phase: (optional) Current phase (planning, coding, validation)
            - timestamp: (optional) ISO timestamp
            - tool: (optional) { name: string, input?: string, success?: boolean }
            - subtask_id: (optional) Current subtask identifier
    """

    chunk_type = sanitize_log(chunk.get("type", "unknown"))
    content_preview = sanitize_log((chunk.get("content") or "")[:50])
    logging.getLogger(__name__).debug(
        f"[WebSocket] Emitting task-logs:stream - specId: {sanitize_log(spec_id)}, "
        f"type: {chunk_type}, content: {content_preview}..."
    )
    payload = {"specId": spec_id, "chunk": chunk}
    if project_id:
        payload["projectId"] = project_id
    await broadcast_event("task-logs:stream", payload)


async def emit_subtask_update(
    task_id: str, subtask_id: str, status: str, previous_status: str | None = None
):
    """Emit a subtask status change event for granular real-time updates.

    This event is emitted when an individual subtask's status changes, allowing
    the frontend to update subtask checkmarks in real-time without waiting for
    the full task update cycle.

    Args:
        task_id: The task/spec identifier
        subtask_id: The subtask identifier (e.g., "1.1", "2.3")
        status: The new status ("pending", "in_progress", "completed", "failed")
        previous_status: The previous status (optional, for logging/debugging)
    """

    logger = logging.getLogger(__name__)
    if previous_status:
        logger.info(
            "[WebSocket] Emitting task:subtask-update - taskId: %s, "
            "subtaskId: %s, status: %s -> %s",
            sanitize_log(task_id),
            sanitize_log(subtask_id),
            sanitize_log(previous_status),
            sanitize_log(status),
        )
    else:
        logger.info(
            f"[WebSocket] Emitting task:subtask-update - taskId: {sanitize_log(task_id)}, "
            f"subtaskId: {sanitize_log(subtask_id)}, status: {sanitize_log(status)}"
        )
    await broadcast_event(
        "task:subtask-update",
        {
            "taskId": task_id,
            "subtaskId": subtask_id,
            "status": status,
            "previousStatus": previous_status,
        },
    )
