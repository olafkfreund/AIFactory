"""
Plan-approval routes (human-review checkpoint: approve / reject an implementation plan).

Extracted verbatim from ``routes/tasks.py`` (issue #556) as a behavior-preserving
sub-router. These endpoints are mounted onto the tasks router via
``include_router`` so the public paths and request/response shapes are unchanged:

    POST /{task_id}/approve-plan
    POST /{task_id}/reject-plan

The handlers depend only on already-extractable collaborators -- ``load_projects``
from ``routes/projects`` (imported lazily there to avoid a module-level cycle),
``require_task_access`` from ``routes/project_authz``, the ``task_control`` service,
and lazily-imported ``review`` / websocket / ``agent_service`` modules -- none of
which import this module, so lifting the cluster out cannot create a circular
import.
"""

import json
import logging
from pathlib import Path

from factory_common.logsafe import sanitize_log
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from server.error_ref import client_error
from server.project_registry import load_projects
from server.services.audit_service import ACTION_TASK_APPROVE_PLAN, audit_task_action
from server.services.build_backend import BuildBackendUnavailableError
from server.services.question_guards import require_approval_clear, scan_held
from server.services.tfactory_route import SpecRoutingError
from server.specpath import safe_spec_component

from ..services import task_control
from .project_authz import require_task_access
from .task_service import keeps_queued_place, refuse_while_fixing

router = APIRouter()


class ApprovePlanRequest(BaseModel):
    """Request to approve a plan."""

    auto_restart: bool = Field(True, description="Auto-restart task after approval")
    scan_digest: str | None = Field(
        None,
        description="``scanHold.digest`` of the content-scan warning the person "
        "read. Required while the scan holds the task. Approval is refused if the "
        "warning has changed since.",
    )


class RejectPlanRequest(BaseModel):
    """Request to reject a plan with feedback for the planner.

    Mirrors ApprovePlanRequest's shape but carries the operator's reason so the
    planner's next iteration sees it in the spec's review feedback log.
    """

    feedback: str | None = Field(
        None,
        description="Optional reason for rejection — gets recorded on the review state's feedback log.",
    )


def _require_plan_review(spec_dir: Path, scan_digest: str | None = None) -> str | None:
    """Refuse a task that cannot be approved; return the scan digest it checked."""
    require_approval_clear(spec_dir)
    # Read before the checks: a warning written later is not approved (#2471).
    current = task_control.approval_digest(spec_dir / "injection_scan.json")
    allowed = [None, "", "plan_review"]
    if scan_digest is not None:
        # A scan pause is approvable only by naming the warning on disk (#2447).
        if scan_digest != current or current == "missing":
            raise HTTPException(
                409, "the content scan result changed; reload the task and read it"
            )
        allowed.append("injection_scan")
    control = task_control.read_control(spec_dir)
    reason = control.get("reviewReason")
    # Also on a scan pause, so a caller with no digest learns what to do (#2471).
    if (
        scan_digest is None
        and reason in [*allowed, "injection_scan"]
        and scan_held(spec_dir, control, at_approval=True)
    ):
        raise HTTPException(
            409,
            "the content scan holds this task: a person must read the findings on "
            "the task page and approve there",
        )
    if reason not in allowed:
        raise HTTPException(409, "task is not awaiting plan review")
    return current


@router.post("/{task_id}/approve-plan")
async def approve_plan(
    task_id: str,
    request: ApprovePlanRequest = ApprovePlanRequest(),
    _access: dict = Depends(require_task_access("member")),
):
    """Approve a task's plan to allow coding to proceed.

    When a task is in plan_review status (waiting for human approval),
    this endpoint marks the plan as approved and optionally restarts the task.
    """
    if ":" not in task_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid task ID format",
        )

    project_id, spec_id = task_id.split(":", 1)

    # Barrier BEFORE spec_id reaches any path expression (#1056). Path joins
    # collapse traversal silently, so validating after the join is too late.
    try:
        spec_id = safe_spec_component(spec_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid task ID format",
        ) from None
    projects = load_projects()

    if project_id not in projects:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )

    project_path = Path(projects[project_id]["path"])
    spec_dir = project_path / ".aifactory" / "specs" / spec_id

    if not spec_dir.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Task not found",
        )

    seen = _require_plan_review(spec_dir, request.scan_digest)
    named = request.scan_digest is not None  # a person read this warning (#2536)

    # Import ReviewState from backend
    import sys

    backend_path = Path(__file__).parent.parent.parent.parent / "backend"
    if str(backend_path) not in sys.path:
        sys.path.insert(0, str(backend_path))

    from review import ReviewState

    from server.services.agent_service import get_agent_service  # noqa: PLC0415

    # A queued task keeps its place (#2442): record the approval, which its build
    # may still be waiting for; write no status, start and delegate nothing.
    if await keeps_queued_place(task_id, "in_progress", get_agent_service()):
        ReviewState.load(spec_dir).approve(
            spec_dir, approved_by="web_user", scan_seen=request.scan_digest
        )
        task_control.record_plan_approval(spec_dir, "web_user", scan=seen, named=named)
        await audit_task_action(_access, ACTION_TASK_APPROVE_PLAN, task_id)
        return {
            "success": True,
            "task_id": task_id,
            "status": "queued",
            "message": "Plan approved; the task is queued and starts when a slot frees",
            "autoRestarted": False,
            "delegated": False,
            "copilotAssigned": False,
        }

    # A delegated task goes to Copilot, as on /start (#2399). Everything that
    # can fail is checked here, before anything is written.
    issue_number = None
    provider = None
    if request.auto_restart:
        from server.services.auto_fix_service import _provider_for  # noqa: PLC0415
        from server.services.delegation_runner import delegation_issue  # noqa: PLC0415

        issue_number = delegation_issue(project_id, projects[project_id], spec_dir)
        if issue_number is not None:
            try:
                provider = _provider_for(project_id)
            except Exception as e:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=client_error(
                        logging.getLogger(__name__),
                        "Cannot delegate this task; the plan was not approved",
                        e,
                    ),
                ) from e

    if request.auto_restart:
        from ..services.agent_service import (  # noqa: TID252, PLC0415
            get_agent_service,
        )

        agent_service = get_agent_service()
        await agent_service.stop_stale_spec_creation(task_id)
        if await agent_service.is_running_anywhere(task_id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Task is already running (possibly on another replica)",
            )
        await refuse_while_fixing(task_id, agent_service)
        _require_plan_review(spec_dir, request.scan_digest)

    # Approve the plan
    review_state = ReviewState.load(spec_dir)
    review_state.approve(
        spec_dir, approved_by="web_user", scan_seen=request.scan_digest
    )
    # Control-plane record of the human approval; StartTask trusts this, not
    # the agent-writable review_state.json (#1922).
    task_control.record_plan_approval(spec_dir, "web_user", scan=seen, named=named)

    # Update implementation_plan.json status back to in_progress
    plan_file = spec_dir / "implementation_plan.json"
    if plan_file.exists():
        try:
            logger = logging.getLogger(__name__)
            logger.info(f"[ApprovePlan] Reading plan file: {sanitize_log(plan_file)}")
            plan = json.loads(plan_file.read_text())
            logger.info(
                f"[ApprovePlan] Current status: {plan.get('status')}, planStatus: {plan.get('planStatus')}, reviewReason: {plan.get('reviewReason')}"
            )

            # Update BOTH status and planStatus fields
            plan["status"] = "in_progress"
            plan["planStatus"] = "in_progress"
            plan.pop("reviewReason", None)

            plan_file.write_text(json.dumps(plan, indent=2))
            logger.info(
                "[ApprovePlan] Updated plan file - status: in_progress, planStatus: in_progress"
            )
        except (json.JSONDecodeError, OSError) as e:
            logging.getLogger(__name__).error(
                f"[ApprovePlan] Failed to update plan file: {e}"
            )
    else:
        logging.getLogger(__name__).warning(
            f"[ApprovePlan] Plan file does not exist: {sanitize_log(plan_file)}"
        )

    # Issue #259: approving moves the task out of human_review, in the
    # agent-immutable store. With or without a plan file (#2394): a kept
    # plan_review would read as still paused.
    task_control.write_control(
        spec_dir,
        status="in_progress",
        clear_review_reason=True,
        updated_by="web_user",
    )

    # Emit status change via WebSocket
    from ..websockets.events import emit_task_status

    await emit_task_status(task_id, "in_progress")

    auto_restarted = False
    refusal = ""
    delegated = False
    copilot_assigned = False

    # Auto-restart if requested
    if request.auto_restart:
        try:
            from ..services.agent_service import get_agent_service

            agent_service = get_agent_service()

            # Read mode from task_metadata.json
            task_metadata_file = spec_dir / "task_metadata.json"
            mode = "full"
            if task_metadata_file.exists():
                try:
                    metadata = json.loads(task_metadata_file.read_text())
                    mode = metadata.get("mode", "full")
                except (json.JSONDecodeError, OSError) as exc:
                    logging.getLogger(__name__).warning(
                        "[ApprovePlan] Could not read task_metadata.json for %s, "
                        "defaulting mode to 'full': %s",
                        sanitize_log(task_id),
                        exc,
                    )

            if issue_number is None:
                await agent_service.start_task_execution(
                    task_id=task_id,
                    project_path=project_path,
                    spec_id=spec_id,
                    auto_continue=True,
                    mode=mode,
                    force=True,  # Bypass approval check since plan was manually approved
                )
                auto_restarted = True
        except task_control.ControlUnreadableError:
            raise
        except SpecRoutingError as e:
            refusal = f". {e.detail}"  # fixed text: say why (#2474)
        except Exception as e:
            # If auto-restart fails, still return success for approval
            logging.getLogger(__name__).warning(
                f"Auto-restart failed for {sanitize_log(task_id)}: {sanitize_log(e)}"
            )

    # Nothing was started and nothing will be delegated: do not leave the task
    # reading as running (#2399).
    if issue_number is None and not auto_restarted:
        from server.services.agent_service import get_agent_service  # noqa: PLC0415
        from server.services.delegation_runner import park_and_announce  # noqa: PLC0415

        if not await get_agent_service().is_running_anywhere(task_id):
            await park_and_announce(task_id, spec_dir)

    await audit_task_action(_access, ACTION_TASK_APPROVE_PLAN, task_id)

    # Outside the swallow above: a failed delegation is an error, as on /start.
    # The approval stays recorded, so Start retries it.
    if issue_number is not None:
        from server.services.delegation_runner import (  # noqa: PLC0415
            PlannerFailedError,
            run_delegation,
        )

        try:
            outcome = await run_delegation(
                project_id=project_id,
                project_path=project_path,
                spec_id=spec_id,
                issue_number=issue_number,
                provider=provider,
            )
        except (BuildBackendUnavailableError, HTTPException):
            raise  # 503 / 409, as on /start
        except PlannerFailedError as e:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Plan approved, but not delegated: {e.reason}",
            ) from e
        except Exception as e:
            logger = logging.getLogger(__name__)
            logger.exception(
                f"[ApprovePlan] Delegation failed for {sanitize_log(task_id)}"
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=client_error(logger, "Plan approved, but delegation failed", e),
            ) from e
        # "planning"/"started": a run goes first and delegation follows its end.
        delegated = outcome["status"] == "delegated"
        auto_restarted = not delegated
        copilot_assigned = outcome["copilotAssigned"]

    message = "Plan approved" + (" and task restarted" if auto_restarted else refusal)
    if delegated:
        message += " and task delegated"
    elif issue_number is not None:
        message = "Plan approved; planning runs first, then the task is delegated"
        if outcome["status"] == "started":
            message = "Plan approved; a build is already running, not delegated yet"
    return {
        "success": True,
        "task_id": task_id,
        "message": message,
        "autoRestarted": auto_restarted,
        "delegated": delegated,
        "copilotAssigned": copilot_assigned,
    }


@router.post("/{task_id}/reject-plan")
async def reject_plan(
    task_id: str,
    request: RejectPlanRequest = RejectPlanRequest(),
    _access: dict = Depends(require_task_access("member")),
):
    """Reject a task's plan and send the planner back to iterate.

    Used by the human-review checkpoint when the implementation plan needs
    rework. The optional ``feedback`` field is appended to the spec's
    review-state feedback log so the planner's next pass picks it up.
    """
    if ":" not in task_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid task ID format"
        )

    project_id, spec_id = task_id.split(":", 1)

    # Barrier BEFORE spec_id reaches any path expression (#1056). Path joins
    # collapse traversal silently, so validating after the join is too late.
    try:
        spec_id = safe_spec_component(spec_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid task ID format",
        ) from None
    projects = load_projects()
    if project_id not in projects:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Project not found"
        )

    project_path = Path(projects[project_id]["path"])
    spec_dir = project_path / ".aifactory" / "specs" / spec_id
    if not spec_dir.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Task not found"
        )

    # Import ReviewState the same way approve_plan does (sys.path shim
    # because the web-server doesn't have ``backend`` on its PYTHONPATH
    # in every install layout).
    import sys

    backend_path = Path(__file__).parent.parent.parent.parent / "backend"
    if str(backend_path) not in sys.path:
        sys.path.insert(0, str(backend_path))

    from review.state import ReviewState

    task_control.read_control(spec_dir)  # refuse before anything is written
    await keeps_queued_place(task_id, "rejected")
    review_state = ReviewState.load(spec_dir)
    review_state.reject(spec_dir)
    task_control.clear_plan_approval(spec_dir)
    task_control.claim_delegation(spec_dir)  # rejected: nothing is posted (#2422)
    if request.feedback:
        review_state.add_feedback(request.feedback, spec_dir=spec_dir)

    # Mirror approve_plan's bookkeeping: flip the plan back to "needs work"
    # so the next planner pass sees a clean slate.
    plan_file = spec_dir / "implementation_plan.json"
    if plan_file.exists():
        try:
            plan = json.loads(plan_file.read_text())
            plan["status"] = "rejected"
            plan["planStatus"] = "rejected"
            if request.feedback:
                plan["reviewReason"] = request.feedback
            plan_file.write_text(json.dumps(plan, indent=2))
        except (OSError, json.JSONDecodeError) as exc:
            # Plan file unreadable — review state was already updated, so
            # the reject took effect even if the bookkeeping fails. Log
            # and continue.
            import logging

            logging.getLogger(__name__).warning(
                f"[RejectPlan] couldn't update implementation_plan.json: {exc}"
            )

    return {
        "success": True,
        "task_id": task_id,
        "feedback_recorded": bool(request.feedback),
    }
