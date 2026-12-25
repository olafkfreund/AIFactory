"""Proxy router for the stdio-MCP control plane (Issue #154).

Re-exposes the 16 operations the stdio MCP client exercises today,
under ``/api/mcp-stdio/*`` — each route gated by ``acw_`` key + scope.

Every handler delegates to the same service the regular REST routes
use. The proxy adds nothing but auth + audit: no URL rewriting, no
payload transformation, no extra hop. If a delegated handler raises
``HTTPException``, it propagates as-is (and no audit row is written).

``acw_`` keys are user- and org-bound. Task write proxies apply the REST
route's ``member`` check against the key owner; the legacy token acts as
a service principal.

Why import-and-call instead of HTTP-forwarding to the existing routes:
- One process, no extra hop, no risk of an MCP request looping back
  through ``TokenAuthMiddleware`` which would reject the ``acw_`` key
  on the regular REST surface.
- Same code path, so behavior identity is mechanical.

Audit logging (Epic #50 acceptance criterion #2):
Each write route fires a background ``log_audit_event_bg`` call after
the delegated handler returns successfully. Actions land under the
``mcp.*`` namespace (``mcp.task.start``, ``mcp.project.create``, etc.)
so MCP-initiated mutations stay distinguishable from equivalent
UI-driven actions in the audit log.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, cast
from urllib.parse import quote

from agents.questions import ASKED_AT_FORMAT
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.exceptions import RequestValidationError
from fastapi.requests import Request as FastAPIRequest
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from server.database.engine import get_db
from server.error_ref import InputRejectedError, client_error
from server.project_registry import load_projects
from server.routes import investigations, questions
from server.routes.plan_approval import RejectPlanRequest, reject_plan
from server.routes.project_authz import (
    accessible_org_ids,
    accessible_project_ids,
    authorize_project_for_user,
    guarded_by,
    require_project_role,
    resolve_owner_org_id,
)
from server.routes.task_models import TaskStatus
from server.routes.task_service import get_spec_dirs
from server.routes.tasks_views import get_qa_report, stream_agent_console
from server.services import question_answers, task_control
from server.services.audit_service import (
    ACTION_MCP_TASK_ANSWER_QUESTION,
    ACTION_MCP_TASK_APPLY_CORRECTION,
    ACTION_MCP_TASK_ARCHIVE,
    ACTION_MCP_TASK_REJECT_PLAN,
)
from server.services.bus_notify import portal_base_url
from server.specpath import safe_spec_component
from server.tenancy import multi_tenant_enabled

from ..mcp_remote.auth import AuthenticatedKey
from ..services.audit_service import (
    ACTION_MCP_PROJECT_CREATE,
    ACTION_MCP_TASK_APPROVE_PLAN,
    ACTION_MCP_TASK_CREATE_AND_RUN,
    ACTION_MCP_TASK_CREATE_PR,
    ACTION_MCP_TASK_MERGE,
    ACTION_MCP_TASK_RECOVER,
    ACTION_MCP_TASK_START,
    ACTION_MCP_TASK_STOP,
    ACTION_TASK_HANDOFF,
    log_audit_event_bg,
)
from .auth import (
    MCP_READ_SCOPE,
    PROJECT_WRITE_SCOPE,
    TASK_MERGE_SCOPE,
    TASK_WRITE_SCOPE,
    _LegacyAdminKey,
    acw_principal,
    require_acw_access,
    require_acw_principal,
    require_acw_scope,
)

router = APIRouter(prefix="/api/mcp-stdio", tags=["MCP (stdio)"])
logger = logging.getLogger(__name__)
investigation_router = APIRouter(prefix="/api/mcp-stdio", tags=["MCP (stdio)"])
_INV_READ = Depends(require_acw_scope(MCP_READ_SCOPE))
_INV_WRITE = Depends(require_acw_scope(TASK_WRITE_SCOPE))
_TASK_WRITE_MEMBER = Depends(require_acw_access(TASK_WRITE_SCOPE, "member"))
_QUESTION_WRITE = Depends(require_acw_principal(TASK_WRITE_SCOPE))


async def _question_write_key(
    request: FastAPIRequest, key: AuthenticatedKey | _LegacyAdminKey = _QUESTION_WRITE
) -> AuthenticatedKey | _LegacyAdminKey:
    questions._personal_identity(request)
    return key


def _project_base_slug(project_id: str, project: dict[str, Any]) -> str:
    slug = project.get("slug")
    if isinstance(slug, str) and slug:
        return slug.lower()
    name = project.get("name") or Path(project.get("path") or "").name
    normalized = unicodedata.normalize("NFKD", str(name)).lower()
    return re.sub(r"[^a-z0-9]+", "-", normalized).strip("-") or project_id


def _question_portal_url(task_id: str, projects: dict[str, Any]) -> str:
    project_id = task_id.partition(":")[0]
    slug = _project_base_slug(project_id, projects.get(project_id, {}))
    if any(
        pid != project_id and slug in (pid.lower(), _project_base_slug(pid, project))
        for pid, project in projects.items()
    ):
        slug = project_id
    return (
        f"{portal_base_url()}/p/{quote(slug, safe='')}/tasks/{quote(task_id, safe='')}"
    )


def _pending_for_project(
    project_id: str,
    projects: dict[str, Any],
    now: datetime,
) -> list[dict[str, Any]]:
    project = projects[project_id]
    path = Path(project["path"]).resolve()
    pending = []
    for spec_dir in get_spec_dirs(path):
        if (
            spec_dir.resolve() != spec_dir
            or task_control.control_file_path(spec_dir).is_symlink()
        ):
            continue
        try:
            reason = question_answers.review_reason(spec_dir)
        except task_control.ControlUnreadableError:
            continue  # read_control logged it; other tasks still list
        if not reason:
            continue
        try:
            spec_id = safe_spec_component(spec_dir.name)
        except ValueError:
            continue
        task_id = f"{project_id}:{spec_id}"
        portal_url = _question_portal_url(task_id, projects)
        for record in question_answers.list_records(spec_dir):
            if record["status"] not in question_answers.ANSWERABLE:
                continue
            asked = datetime.strptime(record["asked_at"], ASKED_AT_FORMAT).replace(
                tzinfo=UTC
            )
            pending.append(
                {
                    "id": record["id"],
                    "task_id": task_id,
                    "project": project.get("name") or path.name,
                    "status": record["status"],
                    "question": record["question"],
                    "choices": record["choices"],
                    "needs_approval": record["needs_approval"],
                    "age_seconds": max(0, int((now - asked).total_seconds())),
                    "portal_url": portal_url,
                }
            )
    return pending


@investigation_router.post("/investigations")
@guarded_by(authorize_project_for_user)
async def proxy_create_investigation(
    request: FastAPIRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    key: AuthenticatedKey | _LegacyAdminKey = _INV_WRITE,
) -> dict[str, str]:
    request.state.user = acw_principal(key)
    try:
        body = investigations.CreateInput(**await _read_json_body(request))
    except ValidationError as exc:  # a bad body is a 422, not a 500
        raise RequestValidationError(exc.errors()) from exc
    result = await investigations.create(body, request, db)
    await _audit_mcp_write(
        key, "mcp.investigation.create", "investigation", result["id"], request
    )
    return result


@investigation_router.get("/investigations/{run_id}")
@guarded_by(authorize_project_for_user)
async def proxy_get_investigation(
    run_id: str,
    request: FastAPIRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    key: AuthenticatedKey | _LegacyAdminKey = _INV_READ,
) -> dict[str, Any]:
    request.state.user = acw_principal(key)
    return await investigations.get(run_id, request, db)


@investigation_router.get("/investigations/{run_id}/logs")
@guarded_by(authorize_project_for_user)
async def proxy_investigation_logs(  # noqa: PLR0913 - FastAPI path and query arguments
    run_id: str,
    request: FastAPIRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    after: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    key: AuthenticatedKey | _LegacyAdminKey = _INV_READ,
) -> dict[str, Any]:
    request.state.user = acw_principal(key)
    return await investigations.logs(run_id, request, db, after, limit)


@investigation_router.post("/investigations/{run_id}/lease")
@guarded_by(authorize_project_for_user)
async def proxy_investigation_lease(
    run_id: str,
    request: FastAPIRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    key: AuthenticatedKey | _LegacyAdminKey = _INV_WRITE,
) -> dict[str, bool]:
    request.state.user = acw_principal(key)
    result = await investigations.lease(run_id, request, db)
    await _audit_mcp_write(
        key, "mcp.investigation.lease", "investigation", run_id, request
    )
    return result


@investigation_router.post("/investigations/{run_id}/stop")
@guarded_by(authorize_project_for_user)
async def proxy_investigation_stop(
    run_id: str,
    request: FastAPIRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    key: AuthenticatedKey | _LegacyAdminKey = _INV_WRITE,
) -> dict[str, Any]:
    request.state.user = acw_principal(key)
    result = await investigations.stop(run_id, request, db)
    await _audit_mcp_write(
        key, "mcp.investigation.stop", "investigation", run_id, request
    )
    return result


# Module-level so the route default is not a call (B008).
_TASK_WRITE = Depends(require_acw_access(TASK_WRITE_SCOPE))


async def _read_json_body(request: FastAPIRequest) -> dict:
    """Read request body, return {} if empty."""
    raw = await request.body()
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {}


async def _audit_mcp_write(
    key: AuthenticatedKey | _LegacyAdminKey,
    action: str,
    resource_type: str,
    resource_id: str | None,
    request: FastAPIRequest,
    details: dict | None = None,
) -> None:
    """Fire-and-forget background audit log entry for an MCP write.

    Uses ``log_audit_event_bg`` (self-managed session) so the route
    handler doesn't need a ``Depends(get_db)`` and so a slow audit
    write doesn't block the response. Failures inside the bg call
    are swallowed by audit_service's try/except wrapper — never
    crashes the route.

    The ``key_id`` from the auth key goes into ``details`` so
    operators can correlate audit rows back to a specific minted
    key (useful when investigating a compromised key).
    """
    enriched_details = dict(details or {})
    enriched_details["mcp_key_id"] = (
        key.key_id if isinstance(key, AuthenticatedKey) else "legacy-admin"
    )
    client_ip = request.client.host if request.client else None
    await log_audit_event_bg(
        user_id=key.user_id,
        org_id=key.org_id if isinstance(key, AuthenticatedKey) else None,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        details=enriched_details,
        ip=client_ip,
    )


# =============================================================================
# Read operations — mcp:read
# =============================================================================


@router.get("/projects")
@guarded_by(accessible_project_ids)
async def proxy_list_projects(
    request: FastAPIRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[object, Depends(require_acw_principal(MCP_READ_SCOPE))],
):
    from ..routes.projects import project_to_response

    projects = load_projects()
    allowed = await accessible_project_ids(request, db)
    return [
        project_to_response(pid, pdata)
        for pid, pdata in projects.items()
        if pid in allowed
    ]


@router.get("/questions/pending")
@guarded_by(accessible_project_ids)
async def proxy_questions_pending(
    request: FastAPIRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[object, Depends(require_acw_principal(MCP_READ_SCOPE))],
) -> dict[str, Any]:
    questions._personal_identity(request)
    projects = load_projects()
    allowed = await accessible_project_ids(request, db)
    now = datetime.now(UTC)
    pending = []
    for project_id in sorted(allowed & projects.keys()):
        try:
            pending.extend(_pending_for_project(project_id, projects, now))
        except (OSError, KeyError, TypeError, ValueError, RuntimeError):
            continue
    return {"questions": pending}


@router.post("/tasks/{task_id}/questions/{qid}/answer", response_model=None)
async def proxy_answer_question(
    task_id: str,
    qid: str,
    request: FastAPIRequest,
    key: Annotated[AuthenticatedKey | _LegacyAdminKey, Depends(_question_write_key)],
    access: questions.Access,
) -> dict[str, Any] | JSONResponse:
    try:
        result = await questions.answer_question(
            task_id, qid, request, access, await _read_json_body(request)
        )
    except HTTPException as exc:
        if (
            exc.status_code != status.HTTP_403_FORBIDDEN
            or exc.detail != question_answers.APPROVAL_DETAIL
        ):
            raise
        return JSONResponse(
            status_code=403,
            content={
                "detail": exc.detail,
                "portal_url": _question_portal_url(task_id, load_projects()),
            },
        )
    await _audit_mcp_write(
        key, ACTION_MCP_TASK_ANSWER_QUESTION, "task", task_id, request
    )
    return result


@router.get("/tasks")
@guarded_by(accessible_project_ids, require_project_role)
async def proxy_list_tasks(
    request: FastAPIRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[object, Depends(require_acw_principal(MCP_READ_SCOPE))],
    project_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
):
    from ..routes.tasks import list_tasks

    if project_id:
        await require_project_role(request.state.user, project_id, "viewer", db)
    else:
        await accessible_project_ids(request, db)

    return await list_tasks(
        project_id=project_id,
        status=cast(TaskStatus | None, status),
        request=request,
        db=db,
    )


@router.get("/tasks/running")
@guarded_by(accessible_org_ids, accessible_project_ids)
async def proxy_get_running_tasks(
    request: FastAPIRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[object, Depends(require_acw_principal(MCP_READ_SCOPE))],
):
    from ..routes.execution import get_running_tasks

    result = await get_running_tasks()  # includes kubejob builds (#2144)
    if multi_tenant_enabled():
        allowed_projects = await accessible_project_ids(request, db)
        result.tasks = [
            task_id
            for task_id in result.tasks
            if task_id.partition(":")[0] in allowed_projects
        ]
        result.count = len(result.tasks)
        return result
    allowed = await accessible_org_ids(request, db)
    if allowed is not None:
        projects = load_projects()
        result.tasks = [
            task_id
            for task_id in result.tasks
            if projects.get(task_id.partition(":")[0], {}).get("org_id") in allowed
        ]
        result.count = len(result.tasks)
    return result


@router.get("/tasks/{task_id}")
async def proxy_get_task(
    task_id: str, _=Depends(require_acw_access(MCP_READ_SCOPE, "viewer"))
):
    from ..routes.tasks import get_task

    return await get_task(task_id)


@router.get("/tasks/{task_id}/status")
async def proxy_get_task_status(
    task_id: str, _=Depends(require_acw_access(MCP_READ_SCOPE, "viewer"))
):
    from ..routes.execution import get_task_status

    return await get_task_status(task_id)


@router.get("/tasks/{task_id}/logs")
async def proxy_get_task_logs(
    task_id: str,
    tail: int = Query(default=100),
    _=Depends(require_acw_access(MCP_READ_SCOPE, "viewer")),
):
    from ..routes.tasks import get_task_logs

    # `tail` bounds the Job-pod fallback (#2144); the file-based logs are always
    # returned whole. Clamp here: a direct call skips FastAPI's Query validation.
    return await get_task_logs(task_id, tail=max(1, min(tail, 500)))


@router.get("/tasks/{task_id}/worktree/diff")
async def proxy_get_worktree_diff(
    task_id: str, _=Depends(require_acw_access(MCP_READ_SCOPE, "viewer"))
):
    from ..routes.tasks import get_worktree_diff

    return await get_worktree_diff(task_id)


@router.get("/tasks/{task_id}/qa-report")
async def proxy_get_qa_report(
    task_id: str,
    _: Annotated[object, Depends(require_acw_access(MCP_READ_SCOPE, "viewer"))],
) -> Any:
    return await get_qa_report(task_id)


@router.get("/tasks/{task_id}/agent-console/sse")
async def proxy_agent_console(
    task_id: str,
    _: Annotated[object, Depends(require_acw_access(MCP_READ_SCOPE, "viewer"))],
) -> Any:
    return await stream_agent_console(task_id)


# =============================================================================
# Project mutation — project:write
# =============================================================================


@router.post("/projects", status_code=201)
@guarded_by(authorize_project_for_user, require_project_role)
async def proxy_add_project(
    request: FastAPIRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    key=Depends(require_acw_scope(PROJECT_WRITE_SCOPE)),
):
    from ..routes.projects import ProjectCreate, add_project

    body = await _read_json_body(request)
    request.state.user = acw_principal(key)
    await resolve_owner_org_id(request, db)
    result = await add_project(ProjectCreate(**body), request=request, db=db)
    # ``add_project`` returns the project dict with an ``id`` field.
    project_id = result.get("id") if isinstance(result, dict) else None
    await _audit_mcp_write(
        key,
        ACTION_MCP_PROJECT_CREATE,
        "project",
        project_id,
        request,
    )
    return result


# =============================================================================
# Task mutation — task:write
# =============================================================================


@router.post("/tasks/create-and-run")
@guarded_by(authorize_project_for_user)
async def proxy_create_and_run_task(
    request: FastAPIRequest,
    project_id: str = Query(...),
    title: str = Query(...),
    description: str = Query(...),
    key=Depends(require_acw_access(TASK_WRITE_SCOPE)),
):
    # create_and_run_task expects CreateAndRunRequest (a StartTaskRequest
    # subclass that adds `provenance`, #332) and reads request.provenance.
    # Passing a bare StartTaskRequest → AttributeError: no attribute
    # 'provenance' → HTTP 500 (broke the /handover write-path).
    from ..routes.execution import CreateAndRunRequest, create_and_run_task

    body = await _read_json_body(request)
    result = await create_and_run_task(
        project_id,
        title,
        description,
        CreateAndRunRequest(**body),
        _access=acw_principal(key),
    )
    task_id = result.get("task_id") if isinstance(result, dict) else None
    await _audit_mcp_write(
        key,
        ACTION_MCP_TASK_CREATE_AND_RUN,
        "task",
        task_id,
        request,
        details={"project_id": project_id, "title": title},
    )
    return result


@router.post("/tasks/{task_id}/start")
async def proxy_start_task(
    task_id: str,
    request: FastAPIRequest,
    key=Depends(require_acw_access(TASK_WRITE_SCOPE)),
):
    from ..routes.execution import StartTaskRequest, start_task

    body = await _read_json_body(request)
    result = await start_task(task_id, StartTaskRequest(**body), request)
    if isinstance(result, JSONResponse):  # refused (409): nothing started
        return result
    await _audit_mcp_write(
        key,
        ACTION_MCP_TASK_START,
        "task",
        task_id,
        request,
    )
    # The route writes no row for a proxy call, so the hand-over's is written here.
    if result.get("routed_to") == "tfactory" and result["transport"].get("sent"):
        await _audit_mcp_write(key, ACTION_TASK_HANDOFF, "task", task_id, request)
    return result


@router.post("/tasks/{task_id}/stop")
async def proxy_stop_task(
    task_id: str,
    request: FastAPIRequest,
    key=Depends(require_acw_access(TASK_WRITE_SCOPE)),
):
    from ..routes.execution import stop_task

    result = await stop_task(task_id)
    await _audit_mcp_write(
        key,
        ACTION_MCP_TASK_STOP,
        "task",
        task_id,
        request,
    )
    return result


@router.post("/tasks/{task_id}/recover")
async def proxy_recover_task(
    task_id: str,
    request: FastAPIRequest,
    key=Depends(require_acw_access(TASK_WRITE_SCOPE)),
):
    from ..routes.execution import RecoverTaskRequest, recover_task

    body = await _read_json_body(request)
    result = await recover_task(task_id, RecoverTaskRequest(**body))
    await _audit_mcp_write(
        key,
        ACTION_MCP_TASK_RECOVER,
        "task",
        task_id,
        request,
    )
    return result


@router.post("/tasks/{task_id}/approve-plan")
async def proxy_approve_plan(
    task_id: str,
    request: FastAPIRequest,
    key=Depends(require_acw_access(TASK_WRITE_SCOPE)),
):
    from ..routes.tasks import ApprovePlanRequest, approve_plan

    body = await _read_json_body(request)
    result = await approve_plan(task_id, ApprovePlanRequest(**body))
    await _audit_mcp_write(
        key,
        ACTION_MCP_TASK_APPROVE_PLAN,
        "task",
        task_id,
        request,
    )
    return result


@router.post("/tasks/{task_id}/reject-plan")
async def proxy_reject_plan(
    task_id: str,
    request: FastAPIRequest,
    key: AuthenticatedKey | _LegacyAdminKey = _TASK_WRITE_MEMBER,
) -> Any:
    try:
        body = RejectPlanRequest(**await _read_json_body(request))
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc
    result = await reject_plan(task_id, body)
    await _audit_mcp_write(key, ACTION_MCP_TASK_REJECT_PLAN, "task", task_id, request)
    return result


@router.post("/projects/{project_id}/tasks/archive")
async def proxy_archive_tasks(
    project_id: str,
    request: FastAPIRequest,
    key: AuthenticatedKey | _LegacyAdminKey = _TASK_WRITE_MEMBER,
) -> dict[str, Any]:
    from server.routes.projects import (  # noqa: PLC0415
        ArchiveTasksRequest,
        archive_tasks,
    )

    try:
        body = ArchiveTasksRequest(**await _read_json_body(request))
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc
    if not body.taskIds:
        raise HTTPException(status_code=422, detail="taskIds must not be empty")
    if any(task_id.partition(":")[0] != project_id for task_id in body.taskIds):
        raise HTTPException(
            status_code=404,
            detail=client_error(
                logger, "Task not found", InputRejectedError("Task not found")
            ),
        )
    result = await archive_tasks(project_id, body)
    await _audit_mcp_write(
        key,
        ACTION_MCP_TASK_ARCHIVE,
        "project",
        project_id,
        request,
        details={"task_ids": body.taskIds},
    )
    return cast("dict[str, Any]", result)


@router.post("/tasks/{task_id}/apply-correction")
async def proxy_apply_correction(
    task_id: str,
    request: FastAPIRequest,
    key: AuthenticatedKey | _LegacyAdminKey = _TASK_WRITE,
) -> dict[str, Any]:
    """Proxy for the MCP ``task_apply_correction`` tool (#1874).

    Delegates to the REST route so its triage gate and validation run unchanged.
    """
    # Lazy, like the sibling proxies: a top-level import is an import cycle.
    from server.routes.execution import (  # noqa: PLC0415
        ApplyCorrectionRequest,
        apply_task_correction,
    )

    try:
        body = ApplyCorrectionRequest(**await _read_json_body(request))
    except ValidationError as exc:  # a bad body is a 422, not a 500
        raise RequestValidationError(exc.errors()) from exc
    result: dict[str, Any] = await apply_task_correction(task_id, body)
    # Same rule as the REST route: a preview, a rejected triage or a duplicate
    # (#2342) is not an action.
    if result.get("success") and result.get("confirm") and result.get("started"):
        await _audit_mcp_write(
            key,
            ACTION_MCP_TASK_APPLY_CORRECTION,
            "task",
            task_id,
            request,
            details={"source": body.source},
        )
    return result


# =============================================================================
# PR / merge — task:merge (higher blast radius)
# =============================================================================


@router.post("/tasks/{task_id}/worktree/create-pr")
async def proxy_create_pr(
    task_id: str,
    request: FastAPIRequest,
    key=Depends(require_acw_access(TASK_MERGE_SCOPE, "admin")),
):
    from ..routes.tasks import CreatePRFromTaskOptions, create_pr_from_task

    body = await _read_json_body(request)
    result = await create_pr_from_task(
        task_id, CreatePRFromTaskOptions(**body) if body else None
    )
    await _audit_mcp_write(
        key,
        ACTION_MCP_TASK_CREATE_PR,
        "task",
        task_id,
        request,
    )
    return result


@router.post("/tasks/{task_id}/worktree/merge")
async def proxy_merge_worktree(
    task_id: str,
    request: FastAPIRequest,
    key=Depends(require_acw_access(TASK_MERGE_SCOPE, "admin")),
):
    from ..routes.tasks import WorktreeMergeOptions, merge_worktree

    body = await _read_json_body(request)
    result = await merge_worktree(
        task_id, WorktreeMergeOptions(**body) if body else None
    )
    await _audit_mcp_write(
        key,
        ACTION_MCP_TASK_MERGE,
        "task",
        task_id,
        request,
    )
    return result
