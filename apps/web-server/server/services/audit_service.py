"""
Audit logging service for security-relevant actions.

Provides functions to create immutable audit log entries in the database.
All logging functions are designed to be non-blocking and failure-safe --
a failed audit log write will never crash the calling operation.

Usage::

    from ..services.audit_service import log_audit_event, ACTION_USER_LOGIN

    # Within a route handler that already has a db session:
    await log_audit_event(
        db=db,
        user_id=user.id,
        org_id=org.id,
        action=ACTION_USER_LOGIN,
        resource_type="user",
        resource_id=user.id,
        ip=request.client.host,
    )

    # From background code without a request-scoped session:
    await log_audit_event_bg(
        user_id=user.id,
        org_id=org.id,
        action=ACTION_USER_LOGIN,
        resource_type="user",
        resource_id=user.id,
    )
"""

import inspect
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from functools import wraps
from typing import Any

from factory_common.logsafe import sanitize_log
from sqlalchemy import func, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import AuditLog, engine

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Action constants
# ---------------------------------------------------------------------------

ACTION_USER_REGISTER = "user.register"
ACTION_USER_LOGIN = "user.login"

ACTION_ORG_CREATE = "org.create"
ACTION_ORG_UPDATE = "org.update"
ACTION_ORG_DELETE = "org.delete"

ACTION_MEMBER_INVITE = "member.invite"
ACTION_MEMBER_REMOVE = "member.remove"
ACTION_MEMBER_ROLE_CHANGE = "member.role_change"
ACTION_SSO_BIND = "user.sso_bind"

ACTION_PROJECT_CREATE = "project.create"
ACTION_PROJECT_DELETE = "project.delete"

ACTION_TASK_CREATE = "task.create"
ACTION_TASK_START = "task.start"
ACTION_TASK_MERGE = "task.merge"
# REST task actions (#1466). Before these, the only task-action audit sink was
# the MCP proxy, so the same action through ``/api/tasks/*`` left no row.
ACTION_TASK_STOP = "task.stop"
ACTION_TASK_RECOVER = "task.recover"
ACTION_TASK_UPDATE = "task.update"
ACTION_TASK_DELETE = "task.delete"
ACTION_TASK_APPROVE_PLAN = "task.approve_plan"
ACTION_TASK_CREATE_PR = "task.create_pr"
ACTION_TASK_APPLY_CORRECTION = "task.apply_correction"
ACTION_TASK_HANDOFF = "task.handoff"
ACTION_TASK_DISPATCH = "task.dispatch"

ACTION_API_KEY_CREATE = "api_key.create"
ACTION_API_KEY_REVOKE = "api_key.revoke"

# Repositories of a project, service keys and the registry read (#2194).
ACTION_PROJECT_REPO_ADD = "project_repo.add"
ACTION_PROJECT_REPO_UPDATE = "project_repo.update"
ACTION_PROJECT_REPO_PRIMARY = "project_repo.primary"
ACTION_PROJECT_REPO_REMOVE = "project_repo.remove"
ACTION_PROJECT_REPO_CONFLICT = "project_repo.conflict"
ACTION_SERVICE_KEY_CREATE = "service_key.create"
ACTION_SERVICE_KEY_REVOKE = "service_key.revoke"
ACTION_REGISTRY_READ = "registry.read"
ACTION_GRANTS_READ = "grants.read"

# Security-relevant negative events (Factory#313 — audit COMPLETENESS gap).
# The hash chain was strong but auth/authz rejections were never recorded, so a
# credential-stuffing or privilege-probing attempt left no chained trail. These
# are emitted at the central chokepoints: the 401 in ``auth.py`` (invalid /
# expired token) and the 403 in ``routes/project_authz.py`` (project-authz
# denial / insufficient-role gate).
ACTION_AUTH_FAILURE = "auth.failure"
ACTION_AUTHZ_DENIED = "authz.denied"
ACTION_GATE_REJECTED = "gate.rejected"

# MCP control-plane actions (Epic #50 acceptance criterion #2).
# Every write tool exposed via the ``/api/mcp-stdio/*`` proxy logs
# its action under the ``mcp.*`` namespace. The mcp prefix keeps these
# distinguishable from equivalent UI-driven actions (e.g. ``task.start``
# from a JWT user vs ``mcp.task.start`` from an ``acw_`` key), which
# matters for compliance review.
ACTION_MCP_PROJECT_CREATE = "mcp.project.create"
ACTION_MCP_TASK_CREATE_AND_RUN = "mcp.task.create_and_run"
ACTION_MCP_TASK_START = "mcp.task.start"
ACTION_MCP_TASK_STOP = "mcp.task.stop"
ACTION_MCP_TASK_RECOVER = "mcp.task.recover"
ACTION_MCP_TASK_APPROVE_PLAN = "mcp.task.approve_plan"
ACTION_MCP_TASK_REJECT_PLAN = "mcp.task.reject_plan"
ACTION_MCP_TASK_ARCHIVE = "mcp.task.archive"
ACTION_MCP_TASK_APPLY_CORRECTION = "mcp.task.apply_correction"
ACTION_MCP_TASK_ANSWER_QUESTION = "mcp.task.answer_question"
ACTION_MCP_TASK_CREATE_PR = "mcp.task.create_pr"
ACTION_MCP_TASK_MERGE = "mcp.task.merge"


# ---------------------------------------------------------------------------
# Hash-chain helpers (shared by the request-scoped and background paths)
# ---------------------------------------------------------------------------


# Serialises chain-head read + insert across writers and replicas (#1919).
_AUDIT_CHAIN_LOCK_KEY = 0x0A1FAC701919


def _is_postgres(session: AsyncSession) -> bool:
    return session.get_bind().dialect.name == "postgresql"


def _chain_row_time(session: AsyncSession) -> dict[str, Any]:
    """``created_at`` for a chained row, read after the chain lock is held.

    The column defaults to ``now()``, the transaction START: a writer that waited
    on the lock would sort before rows inserted while it waited, and the next
    head read would fork the chain. No-op on SQLite (single writer).
    """
    return {"created_at": func.clock_timestamp()} if _is_postgres(session) else {}


async def _bound_lock_wait(session: AsyncSession) -> None:
    """Own-session writers wait at most 5s for the chain lock.

    If the same request already holds it through :func:`log_audit_event` (held
    to that request's transaction end), the wait would never end; a timeout
    turns that into a logged, swallowed audit failure instead of a hang.
    """
    if _is_postgres(session):
        await session.execute(text("SET LOCAL lock_timeout = '5s'"))


async def _next_prev_hash(session: AsyncSession) -> str:
    """Return the ``prev_hash`` a new row should carry: the chained hash of the
    current chain head, or ``GENESIS`` for an empty log.

    On Postgres it first takes a transaction advisory lock, so concurrent
    writers (on any replica) read the head and insert one at a time; the lock
    is released when the writer's transaction ends. Insert with
    :func:`_chain_row_time`. SQLite has no advisory locks and one writer.
    """
    from sqlalchemy import select as _select

    from .audit_chain import GENESIS, compute_hash, row_as_mapping

    if _is_postgres(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:k)"), {"k": _AUDIT_CHAIN_LOCK_KEY}
        )
    last = await session.execute(
        _select(AuditLog).order_by(AuditLog.created_at.desc()).limit(1)
    )
    last_row = last.scalar_one_or_none()
    if last_row is None:
        return GENESIS
    return compute_hash(last_row.prev_hash, row_as_mapping(last_row))


def _default_retention_until() -> datetime:
    """Default retention: 13 months (SOC2 12mo + buffer)."""
    return datetime.now(UTC).replace(tzinfo=None) + timedelta(days=395)


# ---------------------------------------------------------------------------
# Core audit logging function
# ---------------------------------------------------------------------------


async def log_audit_event(
    db: AsyncSession,
    *,
    user_id: str | None = None,
    org_id: str | None = None,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    details: dict | None = None,
    ip: str | None = None,
) -> None:
    """Create an audit log entry using the provided database session.

    This function is wrapped in a try/except so that audit logging
    failures never propagate to the calling code.  A warning is logged
    instead.

    The insert runs inside its own SAVEPOINT so that promise actually
    holds. Without one, a failed flush (a violated FK on ``org_id``/
    ``user_id``, an over-length column) leaves the caller's
    ``AsyncSession`` in a needs-rollback state; the route's next
    ``await db.commit()`` then raises ``PendingRollbackError`` and the
    BUSINESS request 500s -- the audit failure propagated after all,
    just later and wearing the caller's name. Rolling the savepoint back
    restores the session to exactly the state the caller had before, so
    their transaction stays committable.

    A savepoint rather than a separate session (the
    :func:`log_audit_event_bg` route) on purpose: callers pass their own
    session precisely so the audit row lands in the SAME transaction as
    the action it records. A separate session would commit an audit row
    for a business change that then rolled back.

    Parameters
    ----------
    db:
        An active ``AsyncSession`` (typically the request-scoped session).
    user_id:
        The ID of the user who performed the action, or ``None`` for
        system-initiated events.
    org_id:
        The ID of the organization the action belongs to, or ``None``
        for org-independent events (e.g., user registration).
    action:
        A dot-separated action identifier (e.g., ``"user.login"``).
        Use the ``ACTION_*`` constants defined in this module.
    resource_type:
        The type of resource affected (e.g., ``"user"``, ``"org"``,
        ``"project"``).
    resource_id:
        The ID of the specific resource affected, if applicable.
    details:
        Optional dictionary of extra context to store as JSON.
    ip:
        The IP address of the client, if available.
    """
    try:
        # Own savepoint: a failed audit insert must not leave the caller's
        # session in a needs-rollback state (see the docstring). Everything
        # that touches the DB goes inside -- the chain-head SELECT too, since
        # a failed statement poisons the transaction just as an insert does.
        async with db.begin_nested():
            # Epic #26 P5.2 — hash chain on write. This row's prev_hash =
            # compute_hash(current chain head). See ``_next_prev_hash``.
            prev_hash_value = await _next_prev_hash(db)

            entry = AuditLog(
                user_id=user_id,
                org_id=org_id,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                details_json=json.dumps(details) if details is not None else None,
                ip=ip,
                retention_until=_default_retention_until(),
                prev_hash=prev_hash_value,
                **_chain_row_time(db),
            )
            db.add(entry)
            await db.flush()
    except Exception:
        logger.warning(
            "Failed to write audit log entry: action=%s resource_type=%s resource_id=%s",
            sanitize_log(action),
            sanitize_log(resource_type),
            sanitize_log(resource_id),
            exc_info=True,
        )


# ---------------------------------------------------------------------------
# Background audit logging (creates its own session)
# ---------------------------------------------------------------------------


async def log_audit_event_bg(
    *,
    user_id: str | None = None,
    org_id: str | None = None,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    details: dict | None = None,
    ip: str | None = None,
) -> None:
    """Create an audit log entry using a self-managed database session.

    This is useful when you need to log an audit event outside of a
    request-scoped session (e.g., from a background task, a WebSocket
    handler, or any code that does not have access to the FastAPI
    ``Depends(get_db)`` dependency).

    The session is created, committed, and closed within this function.
    Like :func:`log_audit_event`, failures are caught and logged as
    warnings so they never crash the caller.

    The row is hash-chained exactly like :func:`log_audit_event`
    (Factory#313 — previously this background path wrote UNCHAINED rows
    with a NULL ``prev_hash``, so security-relevant events emitted from
    background/WebSocket/MCP code and the auth middleware fell outside the
    tamper-evident chain). ``prev_hash`` is now computed from the chain
    head inside the self-managed session.

    Parameters are identical to :func:`log_audit_event` except there is
    no ``db`` parameter.
    """
    try:
        async with engine.async_session_factory() as session:
            await _bound_lock_wait(session)
            prev_hash_value = await _next_prev_hash(session)
            entry = AuditLog(
                user_id=user_id,
                org_id=org_id,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                details_json=json.dumps(details) if details is not None else None,
                ip=ip,
                retention_until=_default_retention_until(),
                prev_hash=prev_hash_value,
                **_chain_row_time(session),
            )
            session.add(entry)
            await session.commit()
    except Exception:
        logger.warning(
            "Failed to write background audit log entry: action=%s resource_type=%s resource_id=%s",
            sanitize_log(action),
            sanitize_log(resource_type),
            sanitize_log(resource_id),
            exc_info=True,
        )


async def audit_task_action(
    access: object,
    action: str,
    task_id: str | None,
    request: object | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Write one ``task.*`` row for a REST task action (#1466).

    ``access`` is the project access or principal a route's dependency
    resolved. When the MCP proxy calls a route function DIRECTLY, that
    parameter is left at its ``Depends(...)`` default -- not an access -- and the
    proxy writes its own ``mcp.task.*`` row, so skipping here keeps it to
    exactly one row per action. Never raises (``log_audit_event_bg`` swallows).
    """
    principal = getattr(access, "principal", access)
    if not isinstance(principal, dict):
        return
    client = getattr(request, "client", None)
    await log_audit_event_bg(
        user_id=principal.get("id"),
        org_id=principal.get("org_id"),
        action=action,
        resource_type="task",
        resource_id=task_id,
        details=details,
        ip=client.host if client else None,
    )


def audit_task_route(
    action: str,
) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
    """Audit an ``async`` task route that reports success in its own body (#1466).

    For routes with many return sites (start, create-pr, merge) a call before
    each ``return`` is noise, and splitting the body into a helper hides its
    ``{"success": False}`` returns from the #1126 guard that checks every
    refusing route carries ``@honest_status``. So the body stays as written and
    this decorator writes the row. Stack it UNDER ``@honest_status`` so it sees
    the handler's own dict before a refusal becomes a 409.

    A row is written only for a dict with truthy ``success``. Arguments are
    bound to the route's signature, so the MCP proxy's direct positional calls
    leave ``_access`` at its ``Depends`` default and are skipped by
    :func:`audit_task_action` -- the proxy writes its own ``mcp.task.*`` row.
    ``functools.wraps`` keeps ``__wrapped__``, so FastAPI still sees the real
    parameters and dependencies.
    """

    def decorate(
        handler: Callable[..., Awaitable[Any]],
    ) -> Callable[..., Awaitable[Any]]:
        sig = inspect.signature(handler)

        @wraps(handler)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            result = await handler(*args, **kwargs)
            if isinstance(result, dict) and result.get("success"):
                bound = sig.bind_partial(*args, **kwargs)
                bound.apply_defaults()
                a = bound.arguments
                await audit_task_action(
                    a.get("_access"), action, a.get("task_id"), a.get("raw_request")
                )
            return result

        return wrapper

    return decorate
