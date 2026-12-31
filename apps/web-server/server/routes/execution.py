"""
Task execution routes.

Handles starting, stopping, and monitoring task execution.
"""

import asyncio
import json
import logging
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from http import HTTPStatus
from pathlib import Path
from typing import Any

from factory_common.logsafe import sanitize_log
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from server.background import spawn
from server.config import get_settings
from server.database.engine import get_db
from server.error_ref import client_error
from server.project_registry import load_projects, resolve_project_id
from server.services.agent_job_backend import (
    correction_kubejob_enabled,
    dispatch_correction_fixer,
)
from server.services.audit_service import (
    ACTION_TASK_APPLY_CORRECTION,
    ACTION_TASK_CREATE,
    ACTION_TASK_DISPATCH,
    ACTION_TASK_HANDOFF,
    ACTION_TASK_RECOVER,
    ACTION_TASK_START,
    ACTION_TASK_STOP,
    audit_task_action,
    audit_task_route,
)
from server.services.build_backend import (
    BuildBackendUnavailableError,
    inpod_agent_refusal,
)
from server.services.copilot_dispatch_service import refuse_while_copilot_works
from server.services.github_app import project_github_token
from server.services.handback_receipt_store import record as record_handback_receipt
from server.services.http_verdict import honest_status
from server.services.originator import principal_attribution
from server.services.question_answers import answered_ids, stop_waiting
from server.services.question_guards import (
    approval_rejected,
    close_approval_rejection,
    require_approval_clear,
    require_recover_clear,
    require_unpaused,
)
from server.services.task_branch import record_branch
from server.services.tfactory_route import (
    LABELS_UNREADABLE,
    SpecRoutingError,
    tfactory_route,
)
from server.services.trusted_contract import handoff_contract, resolve_contract
from server.services.trusted_contract_store import (
    TrustedContractStore,
    lookup,
    spec_key_for_dir,
)
from server.specpath import safe_spec_component
from server.tenancy import spec_tenant

from ..services import task_control
from ..services.agent_service import get_agent_service
from ..tenancy import resolve_tenant, stamp_spec_tenant
from ..websockets.events import emit_task_status
from .from_issue import (
    _check_declared_repo,
    _intake_auto_handoff_enabled,
    _set_task_metadata_flag,
)
from .github import _bound_github_repo, _github_repo_identity
from .project_authz import (
    ProjectAccess,
    ProjectAccessChecker,
    _auth_disabled,
    accessible_project_ids,
    guarded_by,
    require_project_access,
    require_task_access,
)
from .task_service import (
    drop_finished_run,
    hold_worktree,
    keeps_queued_place,
    map_backend_status_to_frontend,
    refuse_while_fixing,
)
from .tasks import (
    _resolve_task,
    get_next_spec_id,
    sync_worktree_to_main_spec,
)

# Add the backend dir to sys.path so backend seams (e.g. qa.correction) resolve.
# Mirrors the module-level pattern used by routes/mcp.py et al (the web-server
# PYTHONPATH may not include backend).
_BACKEND_DIR = Path(__file__).resolve().parents[3] / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from core.commit_trailers import (  # noqa: E402 — needs sys.path above (#2109)
    stamp_plan_slug,
)
from qa.correction import (  # noqa: E402 — needs sys.path above
    _default_fixer,
    apply_correction,
    has_task_worktree,
    on_fixer_task,
)
from review.state import ReviewState  # noqa: E402 — needs sys.path above (#1922)
from trusted_plan import (  # noqa: E402 — needs sys.path above (#390)
    DRIFT_ABSENT,
    DRIFT_UNKNOWN,
    BaselineDrift,
    _safe_branch,
    baseline_drift_rejects,
    check_baseline_drift,
    ingest_trusted_plan,
    verify_trusted_plan,
)

logger = logging.getLogger(__name__)

router = APIRouter()


# --------------------------------------------------------------------------
# Models
# --------------------------------------------------------------------------


class StartTaskRequest(BaseModel):
    """Request to start task execution."""

    auto_continue: bool = Field(True, description="Auto-continue to next phase")
    complexity: str | None = Field(
        None, description="Complexity override for spec creation"
    )
    # Task execution options (matches frontend TaskStartOptions)
    parallel: bool | None = Field(None, description="Enable parallel execution")
    workers: int | None = Field(None, description="Number of parallel workers")
    model: str | None = Field(None, description="Model override for execution")
    auto_handover_tfactory: bool = Field(
        False,
        description="Hand the finished build to TFactory for testing on completion (#496)",
    )
    baseBranch: str | None = Field(
        None, description="Base branch for worktree creation"
    )
    mode: str | None = Field(
        "full",
        description="Execution mode: 'quick' for simplified prompts, 'full' for comprehensive",
    )


class ApplyCorrectionRequest(BaseModel):
    """A correction hand-back from an external test tool (e.g. TFactory, #317).

    Fields below ``confirm`` are the #467 typed-handback contract. ``triage`` is
    required while APP_REQUIRE_CORRECTION_TRIAGE is on (the default since #1872).
    A markdown-only POST is accepted only when that setting is off.
    """

    fix_request_md: str = Field(..., description="QA_FIX_REQUEST.md body to apply")
    source: str | None = Field(
        None, description="Origin, e.g. 'triage' or 'visual_inspection'"
    )
    confirm: bool = Field(
        False, description="Required true to write + run the QA Fixer"
    )
    # Typed handback triage validation (#467); required by default since #1872.
    triage: dict | None = Field(
        None,
        description="Structured triage report (TFactory#283). When present it is "
        "schema-validated before the QA Fixer runs; malformed reports are rejected.",
    )
    manifest_hash: str | None = Field(
        None, description="TFactory assertion-manifest hash, recorded for audit"
    )
    correlation_key: str | None = Field(
        None, description="RFC-0001 correlation key for keyed observability"
    )
    # Echoed by TFactory for the auto-loop callback (accepted, not yet acted on).
    tfactory_task_id: str | None = Field(None, description="TFactory workspace id")
    tested_sha: str | None = Field(None, description="Commit SHA tested by TFactory")
    tfactory_callback_url: str | None = Field(
        None,
        description="Deprecated/ignored in favor of TFACTORY_BASE_URL (#2172)",
    )


class TaskProvenance(BaseModel):
    """Upstream provenance for a handed-off task (e.g. from PFactory, #332).

    Persisted onto the spec so the correlation chain (PFactory plan/session →
    GitHub issue → AIFactory spec) is traversable downstream.
    """

    session_id: str | None = Field(None, description="Upstream session/plan id")
    issue_number: int | None = Field(
        None, description="Originating GitHub issue number"
    )
    repo: str | None = Field(None, description="Originating repo, e.g. 'owner/name'")
    source: str | None = Field(None, description="Origin system, e.g. 'pfactory'")
    base_ref: str | None = Field(
        None, description="Target integration branch, e.g. 'main' or 'dev'"
    )
    source_branch: str | None = Field(
        None, description="Adopted PFactory branch, e.g. 'factory/<n>-<slug>'"
    )
    approved_head_sha: str | None = Field(
        None, description="40-hex commit SHA on source_branch where /approve plan bound"
    )
    pr_number: int | None = Field(
        None, description="Adopted draft PR/MR number opened by PFactory"
    )
    # Trusted Plan Handoff (#390): a verifiable approval over a handed-off
    # implementation_plan.json. When present and verified, the build skips the
    # spec pipeline. A plain label is spoofable; the signature is tamper-evident.
    trusted_plan: bool = Field(
        False, description="Whether this task carries a verified trusted plan"
    )
    approved_by: str | None = Field(
        None, description="Signing authority, e.g. 'cfactory' or 'pfactory'"
    )
    approval_timestamp: str | None = Field(
        None, description="ISO-8601 time the plan was approved/signed"
    )
    plan_contract_version: str | None = Field(
        None, description="Trusted-plan contract version the signer used"
    )
    signature: str | None = Field(
        None, description="HMAC signature over the canonical plan JSON"
    )


class CreateAndRunRequest(StartTaskRequest):
    """Body for create-and-run; adds optional upstream provenance (#332)."""

    provenance: TaskProvenance | None = Field(
        None, description="Upstream provenance (session_id, issue#) to persist"
    )


class FromPlanRequest(StartTaskRequest):
    """Trusted Plan Handoff (#390): build directly from a signed, vetted plan.

    The plan must embed an ``approval`` envelope (see ``trusted_plan.sign_plan``)
    that verifies against an authority key in the environment. On success the
    spec pipeline is skipped and the build starts immediately.
    """

    plan: dict = Field(
        ..., description="Signed implementation_plan.json (incl. 'approval')"
    )
    provenance: TaskProvenance | None = Field(
        None, description="Upstream provenance to persist alongside the approval"
    )
    base_ref: str | None = Field(
        None,
        description="Optional base branch; must match plan provenance when present",
    )
    source_branch: str | None = Field(
        None,
        description="Optional adopted branch; must match plan provenance when present",
    )
    approved_head_sha: str | None = Field(
        None,
        description="Optional 40-hex approved SHA; must match plan provenance when present",
    )
    pr_number: int | None = Field(
        None,
        description="Optional adopted PR number; must match plan provenance when present",
    )


class RecoverTaskRequest(BaseModel):
    """Request to recover a stuck task."""

    targetStatus: str | None = Field(
        "backlog", description="Target status after recovery"
    )
    autoRestart: bool = Field(False, description="Auto-restart the task after recovery")
    force: bool = Field(
        False,
        description=(
            "Recover even while a build for this task is still running. "
            "Recovery resets the task's record but does NOT stop the Job, so "
            "forcing it can leave a live build writing against a reset task "
            "(#1619)."
        ),
    )


class CopilotDispatchRequest(BaseModel):
    """Request to delegate a task to the GitHub Copilot cloud agent."""

    repo_full_name: str = Field(
        ..., description="GitHub repository in 'owner/repo' format"
    )
    issue_number: int = Field(
        ..., description="GitHub issue number to assign to Copilot"
    )
    fallback_to_local: bool = Field(
        True,
        description="If True, fall back to the local AIFactory pipeline on dispatch failure",
    )


class TaskExecutionStatus(BaseModel):
    """Task execution status response."""

    task_id: str
    is_running: bool
    phase: str | None = None
    message: str | None = None
    queued: bool = False
    overall_progress: int | None = None
    current_subtask: str | None = None


class RunningTasksResponse(BaseModel):
    """Response listing all running tasks."""

    tasks: list[str]
    count: int


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------


_DB_DEP = Depends(get_db)


@router.get("/running", response_model=RunningTasksResponse)
@guarded_by(accessible_project_ids)
async def get_running_tasks(
    request: Request = None,  # type: ignore[assignment]
    db: AsyncSession = _DB_DEP,
):
    """Get list of all currently running tasks."""
    agent_service = get_agent_service()
    running = agent_service.get_running_task_ids()
    if request is not None and isinstance(db, AsyncSession):
        allowed = await accessible_project_ids(request, db)
        running = [t for t in running if t.partition(":")[0] in allowed]
    return RunningTasksResponse(tasks=running, count=len(running))


@router.get("/{task_id}/status", response_model=TaskExecutionStatus)
async def get_task_status(
    task_id: str,
    _access: dict = Depends(require_task_access("viewer")),
):
    """Get execution status for a specific task.

    #2144: phase and progress come from the same source as the portal
    (``task_to_dict().executionProgress``); ``queued`` is the admission queue,
    in memory or durable, so a parked task is not mistaken for backlog.
    """
    agent_service = get_agent_service()
    is_running = await agent_service.is_running_anywhere(task_id)
    queued = agent_service.is_queued(task_id) or await _durably_queued(
        agent_service, task_id
    )

    progress: dict[str, Any] = {}
    try:
        from server.routes.tasks import get_task  # noqa: PLC0415

        detail = await get_task(task_id, _access=_access)
        progress = (detail.get("executionProgress") if detail else None) or {}
    except HTTPException:
        pass  # no spec dir yet: report liveness only

    # A queued retry can still carry a previous run's task_logs.json phase.
    phase = "queued" if queued else progress.get("phase")
    if phase is None and is_running:
        phase = "starting"
    return TaskExecutionStatus(
        task_id=task_id,
        is_running=is_running,
        phase=phase,
        message=None if queued else progress.get("message"),
        queued=queued,
        overall_progress=None if queued else progress.get("overallProgress"),
        current_subtask=None if queued else progress.get("currentSubtask"),
    )


def _queued_response(task_id: str) -> dict[str, Any]:
    return {
        "success": True,
        "task_id": task_id,
        "status": "queued",
        "message": "Task queued — at concurrency cap, will start when a slot frees",
    }


async def _durably_queued(agent_service: Any, task_id: str) -> bool:
    """True when the durable job-state row says ``queued`` (best-effort)."""
    if not getattr(agent_service, "_store_enabled", False):
        return False
    try:
        state = await agent_service._store().get_state(task_id)
    except Exception:  # noqa: BLE001 - status read must not fail on the store
        return False
    return (state or {}).get("lifecycle_state") == "queued"


@router.get("/{task_id}/running")
async def is_task_running(
    task_id: str,
    _access: dict = Depends(require_task_access("viewer")),
):
    """Check if a specific task is currently running."""
    agent_service = get_agent_service()
    is_running = await agent_service.is_running_anywhere(task_id)

    return {
        "task_id": task_id,
        "is_running": is_running,
    }


async def _record_handoff(
    spec_dir: Path,
    result: dict[str, Any],
    carried: Any,
    access: Any,
    task_id: str,
) -> None:
    """Keep a hand-over's outcome, and audit it when it was sent."""
    from pfactory.tfactory_client import write_handoff_record  # noqa: PLC0415

    # The spec may already be sent: a failed write must not fail the request.
    try:
        write_handoff_record(spec_dir, result, carried)
    except OSError as e:
        logger.warning(
            "[Handoff] Failed to persist tfactory_handoff.json for %s: %s",
            sanitize_log(task_id),
            sanitize_log(e),
        )
    if result.get("sent"):  # send_handoff reports failure, it doesn't raise
        await audit_task_action(access, ACTION_TASK_HANDOFF, task_id)


def _not_sent_message(transport: dict[str, Any]) -> str:
    """Why Start did not hand over, in words for the person who pressed it."""
    reason = transport.get("reason")
    code = transport.get("status")
    if reason == "not_configured":
        why = "TFactory is not configured (TFACTORY_BASE_URL is unset)."
    elif reason == "auth_preflight_failed":
        why = str(transport.get("detail") or "the sign-in check failed.")
    elif transport.get("unreached"):
        why = "TFactory could not be reached."
    elif reason == "http_error" and code == HTTPStatus.CONFLICT:
        why = (
            "TFactory did not take it (HTTP 409). If an earlier send is still "
            "arriving, try again shortly."
        )
    elif reason == "http_error" and (code or 500) < HTTPStatus.INTERNAL_SERVER_ERROR:
        why = f"TFactory refused it (HTTP {code})."
    else:  # a timeout or a 5xx: TFactory may be working on it
        return (
            "No confirmation from TFactory, so it may or may not have the spec. "
            "Start again to check: it does not take the same spec twice."
        )
    return f"Not sent to TFactory: {why}"


async def _move_card(  # noqa: PLR0913 - the fields of write_control, plus its guard
    spec_dir: Path,
    task_id: str,
    status: str,
    reason: str | None = None,
    *,
    detail: str | None = None,
    only_from: str | None = None,
) -> bool:
    """Write and announce the card's status after Start. True when it was moved.

    A task paused for an answer is left to the answer delivery (#2479): it
    clears the pause once the answers are across.
    """
    try:
        control = task_control.read_control(spec_dir)
        if control.get("reviewReason") == "needs_input":
            return False
        if only_from and control.get("status") != only_from:
            return False
        task_control.write_control(
            spec_dir, status=status, review_reason=reason, review_detail=detail
        )
    except (OSError, task_control.ControlUnreadableError) as e:
        logger.warning(
            "[StartTask] Failed to move %s to %s: %s",
            sanitize_log(task_id),
            status,
            sanitize_log(e),
        )
        return False
    await emit_task_status(task_id, status, reason)
    return True


@router.post("/{task_id}/start")
@honest_status
@audit_task_route(ACTION_TASK_START)
async def start_task(  # noqa: PLR0911 - refusals precede the writes they guard
    task_id: str,
    request: StartTaskRequest,
    raw_request: Request,
    _access: dict = Depends(require_task_access("member")),
):
    """Start execution of a task.

    The task must already exist (have a spec directory).
    This will run the planner, coder, and QA agents.

    A spec that belongs to TFactory is handed over instead. When TFactory has
    it, the task moves to Human Review. When it was not sent, the answer is 409
    with the reason in ``message`` and the task is left as it was.

    Answers 409 for 59 minutes after the task was sent or delegated to Copilot
    (GitLab: Duo).

    Answers 409 when the provider did not accept the delegation; nothing is
    recorded as handed over.
    """

    logger = logging.getLogger(__name__)
    logger.info(
        f"[StartTask] ===== START ENDPOINT CALLED ===== task_id: {sanitize_log(task_id)}"
    )

    # Parse task ID
    if ":" not in task_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid task ID format. Expected 'project_id:spec_id'",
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
            detail="Task/spec not found",
        )

    require_approval_clear(spec_dir)

    # #2533: Copilot may still be working; a local build would open a second PR.
    refuse_while_copilot_works(spec_dir)

    # A queued task keeps its place; nothing below may write over it (#2442).
    if await keeps_queued_place(task_id, "in_progress", get_agent_service()):
        return _queued_response(task_id)
    # #2489: before any write, hand-off or spec creation.
    await refuse_while_fixing(task_id, get_agent_service())

    # PFactory taxonomy routing (epic #327 / #331): a governed child labelled
    # `handoff:tfactory` (or `type:testing`) is test-generation work — route it
    # to TFactory instead of running the AIFactory coder. We record the handoff
    # as a marker on the spec and return early; the coder is never spawned.
    if str(_BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(_BACKEND_DIR))
    route = None
    try:
        route = tfactory_route(spec_dir)
        if route is not None:
            from pfactory.metadata import load_pfactory_metadata
            from pfactory.tfactory_client import (
                build_handoff_payload,
                handoff_refusal,
                send_handoff,
            )
    except ImportError as e:
        logger.warning(
            "[StartTask] PFactory routing check failed for %s: %s",
            sanitize_log(task_id),
            sanitize_log(e),
        )
        # Going on would reach the coder: spec creation runs it by itself (#2474).
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The code that hands a task to TFactory cannot be loaded; "
            "nothing was started.",
        ) from None
    except (OSError, ValueError) as e:
        # Unread labels may say TFactory: refuse rather than guess (#1081, #2470).
        logger.warning(
            "[StartTask] Cannot read requirements.json for %s: %s",
            sanitize_log(task_id),
            sanitize_log(e),
        )
        raise SpecRoutingError(LABELS_UNREADABLE) from None

    # Outside the try: no error here may fall through to the coder (#2470).
    if route is not None:
        _req, _classification = route
        # Outbound transport (#337): POST the spec + pfactory:meta to
        # TFactory. Graceful — when TFACTORY_BASE_URL is unset this is a
        # no-op ("not_configured") and we still record the local marker.
        _meta = load_pfactory_metadata(spec_dir, _req)
        # RFC-0002 / #1750: the declared test profile comes only from the
        # trusted verdict (signed record, or legacy files); hold sends {}.
        _state, _contract = resolve_contract(spec_dir, await lookup(spec_dir))
        _tf = _contract.get("tfactory") if isinstance(_contract, dict) else None
        _tf = _tf if isinstance(_tf, dict) else {}
        if _state == "hold":
            logger.warning(
                "[StartTask] %s trusted contract on hold; declared "
                "TFactory profile withheld",
                sanitize_log(task_id),
            )
        _carried = answered_ids(spec_dir)
        _payload = build_handoff_payload(
            spec_id,
            _req,
            _classification,
            _meta,
            tfactory=_tf,
            spec_dir=spec_dir,  # #476: carry the mutation ledger as evidence
        )
        # Nothing is recorded: a retried answer stays undelivered (#2482).
        if refusal := handoff_refusal(_payload):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=refusal)
        transport = await send_handoff(_payload)

        # The background answer retry has no access: the answerer is the actor.
        actor = _access
        if actor is None:
            actor = getattr(raw_request.state, "user", None)
        await _record_handoff(spec_dir, transport, _carried, actor, task_id)
        marker = spec_dir / "TFACTORY_HANDOFF.md"
        try:
            marker.write_text(
                "# Routed to TFactory\n\n"
                "This spec is test-generation work (`handoff:tfactory` / "
                "`type:testing`) and was routed to TFactory rather than the "
                "AIFactory coder.\n\n"
                f"- handoff: {_classification.handoff}\n"
                f"- types: {', '.join(_classification.types) or '(none)'}\n"
                f"- transport: sent={transport.get('sent')} "
                f"reason={transport.get('reason')}\n"
            )
        except OSError as e:
            logger.warning(
                "[StartTask] Failed to write TFACTORY_HANDOFF.md for %s: %s",
                sanitize_log(task_id),
                sanitize_log(e),
            )
        logger.info(
            f"[StartTask] {sanitize_log(task_id)} routed to TFactory "
            f"(coder not started); transport sent={sanitize_log(transport.get('sent'))} "
            f"reason={sanitize_log(transport.get('reason'))}"
        )
        response = {
            "success": True,
            "task_id": task_id,
            "routed_to": "tfactory",
            "transport": transport,
        }
        sent = bool(transport.get("sent"))
        # "spec already exists": an earlier send arrived and its answer was lost.
        if not sent and not transport.get("spec_taken"):
            # A card already In progress has nothing running: give it back.
            stranded = not await get_agent_service().is_running_anywhere(task_id)
            if stranded and await _move_card(
                spec_dir, task_id, "backlog", only_from="in_progress"
            ):
                response["status"] = "backlog"
            # `message` first: the MCP remote tool shows only the body's start.
            return {
                "success": False,
                "message": _not_sent_message(transport),
                **{k: v for k, v in response.items() if k != "success"},
            }
        message = (
            "Routed to TFactory for test generation; the AIFactory coder was "
            "not started."
            if sent
            else "TFactory already has a spec with this id; it was not sent again."
        )
        detail = None if sent else message
        if await _move_card(
            spec_dir, task_id, "human_review", "handed_to_tfactory", detail=detail
        ):
            response |= {
                "status": "human_review",
                "reviewReason": "handed_to_tfactory",
            }
            if detail:
                response["reviewDetail"] = detail
        response["message"] = message
        return response

    # Fix 3: Check if a VALID implementation_plan.json exists - if not, run spec creation first
    # This handles the case where projects.py created the spec directory but spec_runner.py hasn't run yet
    # A valid plan MUST have "phases" array - minimal plans with just {"status": "..."} are invalid

    logger = logging.getLogger(__name__)
    # #2589: a ticked task that cannot be handed over is refused before any write.
    from server.services.delegation_runner import delegation_issue  # noqa: PLC0415

    delegation_issue(project_id, projects[project_id], spec_dir)

    implementation_plan = spec_dir / "implementation_plan.json"
    logger.info(
        f"[StartTask] Checking for implementation_plan.json at {sanitize_log(implementation_plan)}"
    )
    logger.info(
        f"[StartTask] implementation_plan.json exists: {implementation_plan.exists()}"
    )

    # Check if plan is valid (has phases/subtasks structure)
    plan_is_valid = False
    if implementation_plan.exists():
        try:
            plan_data = json.loads(implementation_plan.read_text())
            # Valid plan must have "phases" key (even if empty array)
            plan_is_valid = "phases" in plan_data and isinstance(
                plan_data.get("phases"), (list, dict)
            )
            logger.info(
                f"[StartTask] Plan validity check: has_phases={plan_is_valid}, keys={list(plan_data.keys())}"
            )

            # Guard against re-starting a completed task
            if plan_data.get("status") == "done":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cannot start a completed task. Reset the task status first.",
                )
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(f"[StartTask] Failed to parse implementation_plan.json: {e}")
            plan_is_valid = False

    if not implementation_plan.exists() or not plan_is_valid:
        # Need to run spec creation first - read title/description from requirements.json
        from datetime import UTC, datetime

        logger.info(
            "[StartTask] No valid implementation plan found, will run spec creation for %s",
            sanitize_log(task_id),
        )
        requirements_file = spec_dir / "requirements.json"
        if not requirements_file.exists():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Task has no implementation plan and no requirements.json for spec creation",
            )

        try:
            requirements = json.loads(requirements_file.read_text())
            title = requirements.get("title", spec_id)
            description = requirements.get("description", "")
        except json.JSONDecodeError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid requirements.json format",
            )

        # Read complexity from request, or fall back to task metadata
        complexity = request.complexity
        if not complexity:
            metadata = requirements.get("metadata", {})
            meta_complexity = metadata.get("complexity")
            if meta_complexity in ("simple", "standard", "complex"):
                complexity = meta_complexity

        # === FAST PATH: Simple tasks skip spec creation entirely ===
        if complexity == "simple":
            await refuse_while_fixing(task_id, get_agent_service(), late=True)
            refuse_while_copilot_works(spec_dir)  # #2533: again, before the writes
            logger.info(
                "[StartTask] Simple task fast path: generating spec + plan programmatically for %s",
                sanitize_log(task_id),
            )

            # 1. Generate minimal spec.md
            spec_file = spec_dir / "spec.md"
            if not spec_file.exists():
                spec_content = f"# {title}\n\n{description}\n"
                spec_file.write_text(spec_content)

            # 2. Generate implementation_plan.json with 1 subtask
            plan_data = {
                "feature": title,
                "workflow_type": "feature",
                "status": "in_progress",
                "current_phase": "coding",
                "phases": [
                    {
                        "phase": 1,
                        "name": "Implementation",
                        "subtasks": [
                            {
                                "id": "1.1",
                                "description": f"{title}: {description}"
                                if description
                                else title,
                                "status": "pending",
                            }
                        ],
                    }
                ],
                "last_updated": datetime.now(UTC).isoformat(),
            }
            implementation_plan.write_text(json.dumps(plan_data, indent=2))

            # 3. Pre-approve (skip review gate). Hashed, bound to this plan (#1922).
            ReviewState.load(spec_dir).approve(spec_dir, approved_by="auto-simple")

            # 4. Set task_metadata for quick mode + reduced thinking
            task_metadata_file = spec_dir / "task_metadata.json"
            task_metadata = {}
            if task_metadata_file.exists():
                try:
                    task_metadata = json.loads(task_metadata_file.read_text())
                except (json.JSONDecodeError, OSError) as e:
                    logger.warning(
                        "[StartTask] Failed to read existing task_metadata.json, "
                        "starting from empty: %s",
                        sanitize_log(e),
                    )
            task_metadata["complexity"] = "simple"
            task_metadata["mode"] = "quick"
            task_metadata["isAutoProfile"] = True
            task_metadata["phaseThinking"] = {
                "spec": "low",
                "planning": "low",
                "coding": "medium",
                "qa": "low",
            }
            task_metadata_file.write_text(json.dumps(task_metadata, indent=2))

            # Mark plan as valid so we fall through to the execution path below
            plan_is_valid = True
            logger.info(
                "[StartTask] Fast path: spec + plan generated, proceeding to execution"
            )

        else:
            # === STANDARD PATH: Run full spec creation ===
            agent_service = get_agent_service()

            try:
                async with hold_worktree(task_id, agent_service, late=True) as claim:
                    # #2533: again, under the claim: spec creation runs the build itself.
                    refuse_while_copilot_works(spec_dir)
                    await agent_service.start_spec_creation(
                        claim=claim,
                        task_id=task_id,
                        project_path=project_path,
                        title=title,
                        description=description,
                        complexity=complexity,
                        auto_continue=request.auto_continue,
                    )

                # Persist status to implementation_plan.json for page refresh survival
                # Create minimal plan file if it doesn't exist
                try:
                    if implementation_plan.exists():
                        plan = json.loads(implementation_plan.read_text())
                    else:
                        plan = {}
                    plan["status"] = "in_progress"
                    plan["phase"] = "spec_creation"
                    implementation_plan.write_text(json.dumps(plan, indent=2))
                    logger.info(
                        "[StartTask] Persisted status=in_progress (spec creation) to %s",
                        sanitize_log(implementation_plan),
                    )
                except (json.JSONDecodeError, OSError) as e:
                    logger.warning(
                        "[StartTask] Failed to persist spec creation status: %s",
                        sanitize_log(e),
                    )

                # Emit status to show spec creation in progress
                await emit_task_status(task_id, "in_progress")
                return {
                    "success": True,
                    "task_id": task_id,
                    "message": "Spec creation started (no implementation plan found)",
                }
            except (BuildBackendUnavailableError, HTTPException):
                raise
            except Exception as e:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=client_error(logger, "Failed to start spec creation", e),
                )

    # Sync runtime options to task_metadata.json for backend to read
    # This ensures model/thinking/baseBranch overrides are available to run.py

    task_metadata_file = spec_dir / "task_metadata.json"
    task_metadata = {}
    if task_metadata_file.exists():
        try:
            task_metadata = json.loads(task_metadata_file.read_text())
        except json.JSONDecodeError as e:
            logger.warning(
                "[StartTask] Failed to read existing task_metadata.json, "
                "starting from empty: %s",
                sanitize_log(e),
            )

    # Apply runtime overrides
    if request.model:
        task_metadata["model"] = request.model
    if request.baseBranch:
        task_metadata["baseBranch"] = request.baseBranch
    # Persist parallel/workers so the spec→plan→build auto-continue honors them
    # (#392) — the handoff reads these from task_metadata via _read_parallel_opts.
    if request.parallel is not None:
        task_metadata["parallel"] = request.parallel
    if request.workers is not None:
        task_metadata["workers"] = request.workers
    # Opt-in: auto-handover the finished build to TFactory for testing (#496).
    if getattr(request, "auto_handover_tfactory", False):
        task_metadata["auto_handover_tfactory"] = True

    # Write updated task_metadata.json if we have any settings
    if task_metadata:
        task_metadata_file.write_text(json.dumps(task_metadata, indent=2))

    # Determine mode: use request mode if provided, otherwise fall back to task_metadata
    effective_mode = request.mode
    if not effective_mode or effective_mode == "full":
        # Check if mode was set during task creation
        effective_mode = task_metadata.get("mode", "full")

    # Auto-derive quick mode from simple complexity
    if effective_mode == "full":
        task_complexity = task_metadata.get("complexity")
        if task_complexity == "simple":
            effective_mode = "quick"
            logger.info("[StartTask] Auto-derived quick mode from simple complexity")

    # Resolve parallel execution options (#376). Prefer the explicit request
    # value, then fall back to task_metadata (set at task creation). These were
    # previously accepted by StartTaskRequest but never threaded to the executor.
    effective_parallel = request.parallel
    if effective_parallel is None:
        effective_parallel = task_metadata.get("parallel", False)
    effective_workers = request.workers
    if effective_workers is None:
        effective_workers = task_metadata.get("workers")
    if effective_parallel:
        logger.info(
            "[StartTask] Parallel execution requested (workers=%s)",
            sanitize_log(effective_workers or "default"),
        )

    agent_service = get_agent_service()

    # --force only on a real approval (#1922): a hash-valid ReviewState, or the
    # web-server's own planApproved record. The raw `approved` key is not enough:
    # a hash-less or stale approval would skip run.py's pre-flight and, with the
    # plan present, no planner runs, so nothing else would gate coding.
    force_execution = (
        ReviewState.load(spec_dir).is_approval_valid(spec_dir)
        or task_control.read_control(spec_dir).get("planApproved") is True
    )
    if force_execution:
        logger.info(
            "[StartTask] Plan was manually approved for %s, using --force",
            sanitize_log(task_id),
        )

    if force_execution:
        await agent_service.stop_stale_spec_creation(task_id)
    if await agent_service.is_running_anywhere(task_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Task is already running",
        )

    # If review is required but not yet approved, set human_review status
    # and return early WITHOUT starting the subprocess (which would just exit)
    if not force_execution:
        task_metadata_file = spec_dir / "task_metadata.json"
        require_review = False
        if task_metadata_file.exists():
            try:
                tm = json.loads(task_metadata_file.read_text())
                require_review = tm.get("requireReviewBeforeCoding", False)
            except (json.JSONDecodeError, OSError) as e:
                # FAIL CLOSED. `require_review` defaults to False and the block
                # below only marks the plan `human_review` when it is True, so
                # swallowing this let a task that ASKED for review go straight
                # to coding -- in the repo that actually writes the code.
                #
                # The old message said "defaulting requireReviewBeforeCoding=
                # False", which made the fail-open read as a considered choice
                # rather than a hole. It is not a choice: this except does not
                # mean "no review requested", it means "I could not find out
                # whether review was requested", and only one of those is safe
                # to treat as False (AIFactory#1384, TFactory#1139).
                require_review = True
                logger.warning(
                    "[StartTask] Could not read task_metadata.json for %s (%s); "
                    "holding the task for human review rather than coding "
                    "without it",
                    sanitize_log(task_id),
                    sanitize_log(e),
                )

        if require_review:
            try:
                if implementation_plan.exists():
                    plan = json.loads(implementation_plan.read_text())
                    plan["status"] = "human_review"
                    plan["reviewReason"] = "plan_review"
                    implementation_plan.write_text(json.dumps(plan, indent=2))
                    logger.info(
                        "[StartTask] Plan requires approval for %s, set human_review",
                        sanitize_log(task_id),
                    )
                # Issue #259: control-plane state is authoritative in the
                # agent-immutable store.
                task_control.write_control(
                    spec_dir,
                    status="human_review",
                    review_reason="plan_review",
                    updated_by="web_server",
                )
            except (json.JSONDecodeError, OSError) as e:
                logger.warning(
                    "[StartTask] Failed to persist human_review status: %s",
                    sanitize_log(e),
                )

            await emit_task_status(task_id, "human_review", "plan_review")

            return {
                "success": True,
                "task_id": task_id,
                "message": "Task requires plan approval before coding can begin",
                "status": "human_review",
                "reviewReason": "plan_review",
            }

    # Extract user_id from auth context for email notifications
    _user = getattr(raw_request.state, "user", None)
    _user_id = _user["id"] if isinstance(_user, dict) and _user.get("id") else ""

    # Delegation branch (gap #1 from #144) — when the task asks for
    # Copilot delegation AND the project's git provider is GitHub AND we
    # know which issue this task came from, hand off to the shared
    # delegation runner instead of running the local coder/QA pipeline.
    issue_number = delegation_issue(project_id, projects[project_id], spec_dir)

    if issue_number is not None:
        from server.services.auto_fix_service import _provider_for  # noqa: PLC0415
        from server.services.delegation_runner import (  # noqa: PLC0415
            PlannerFailedError,
            run_delegation,
        )

        try:
            provider = _provider_for(project_id)
            result = await run_delegation(
                project_id=project_id,
                project_path=project_path,
                spec_id=spec_id,
                issue_number=issue_number,
                provider=provider,
            )
        except (BuildBackendUnavailableError, HTTPException):
            raise
        except PlannerFailedError as e:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Not delegated: {e.reason}",
            ) from e
        except Exception as e:
            logger.exception(
                f"[StartTask] Delegation failed for {sanitize_log(task_id)}"
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=client_error(logger, "Delegation failed", e),
            )
        return {
            "success": True,
            "task_id": task_id,
            "status": result["status"],
            "delegatedAt": result["delegatedAt"],
            "commentPosted": result["commentPosted"],
            "commentSkippedAsDuplicate": result["commentSkippedAsDuplicate"],
            "copilotAssigned": result["copilotAssigned"],
        }

    try:
        proc = await agent_service.start_task_execution(
            task_id=task_id,
            project_path=project_path,
            spec_id=spec_id,
            auto_continue=request.auto_continue,
            base_branch=request.baseBranch,
            mode=effective_mode,
            force=force_execution,
            user_id=_user_id,
            parallel=effective_parallel,
            workers=effective_workers,
        )
    except (BuildBackendUnavailableError, HTTPException):
        raise
    except Exception as e:
        # A Start that lost the race to another one (#2484).
        if isinstance(e, ValueError):
            if await keeps_queued_place(task_id, "in_progress", agent_service):
                return _queued_response(task_id)
            if await agent_service.is_running_anywhere(task_id):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Task is already running",
                ) from e
            await refuse_while_fixing(task_id, agent_service, late=True)
            refuse_while_copilot_works(spec_dir)  # it held the folder just now
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=client_error(logger, "Failed to start task", e),
        )

    # RFC-0016 #668: a None return means the build was admitted to the
    # concurrency queue (at the global cap) rather than started immediately.
    # It is NOT a failure — the queued status is already persisted/emitted by
    # the service, and the exit monitor auto-starts it FIFO when a slot frees.
    if proc is None:
        return _queued_response(task_id)

    # Persist status to implementation_plan.json for page refresh survival
    # This ensures the task shows as "in_progress" even after browser refresh
    try:
        if implementation_plan.exists():
            plan = json.loads(implementation_plan.read_text())
            plan["status"] = "in_progress"
            implementation_plan.write_text(json.dumps(plan, indent=2))
            logger.info(
                f"[StartTask] Persisted status=in_progress to {sanitize_log(implementation_plan)}"
            )
    except (json.JSONDecodeError, OSError) as e:
        logger.warning(f"[StartTask] Failed to persist status: {e}")

    # Emit status change for real-time frontend update
    await emit_task_status(task_id, "in_progress")

    return {
        "success": True,
        "task_id": task_id,
        "message": "Task execution started",
    }


@router.post("/{task_id}/handoff-tfactory")
async def handoff_to_tfactory(
    task_id: str,
    _access: dict = Depends(require_task_access("member")),
) -> dict:
    """Push the finished build branch + hand the spec off to TFactory for
    SOURCE-AWARE verification (PARR seam).

    Reuses the same machinery as the auto-handoff on completion
    (``build_ingest_payload`` pushes the build branch to origin and assembles the
    ``git_url`` / ``source_branch`` / ``contract`` payload; ``send_handoff`` POSTs
    it to TFactory's ``/api/specs/ingest``), but is callable ON DEMAND — e.g. for
    a build parked at ``human_review`` (auto-merge off), which never fires the
    COMPLETED-only auto-handoff. Without this, the only way to verify such a build
    was a text-only spec-ingest with no SUT to run tests against (hollow verify).

    Returns the send result plus the TFactory spec/project id + the pushed branch
    so the caller can poll TFactory for the verdict.

    Answers 409, and hands nothing over, when the branch on origin holds commits
    this task does not have, or an adopted pull request's branch was changed or
    deleted. The push uses an explicit ``--force-with-lease``. Answers 502, and
    hands nothing over, when the push fails or origin cannot be read.
    """
    if ":" not in task_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid task ID format. Expected 'project_id:spec_id'",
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
            status_code=status.HTTP_404_NOT_FOUND, detail="Task/spec not found"
        )
    await refuse_while_fixing(task_id, get_agent_service())

    from pfactory.tfactory_client import (
        PushFailed,
        RemoteBranchMoved,
        build_ingest_payload,
        send_handoff,
    )

    carried = answered_ids(spec_dir)
    # Off the event loop: it pushes the build branch (LFS upload up to 600 s).
    try:
        payload = await asyncio.to_thread(
            build_ingest_payload,
            spec_dir,
            spec_id,
            contract=handoff_contract(spec_dir, await lookup(spec_dir)),
            task_id=f"{project_id}:{spec_id}",
        )
    except RemoteBranchMoved as moved:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=moved.detail
        ) from None
    except PushFailed as failed:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=failed.detail
        ) from None
    result = await send_handoff(payload)
    await _record_handoff(spec_dir, result, carried, _access, task_id)
    return {
        **result,
        "tfactory_spec_id": payload.get("spec_id"),
        "tfactory_project_id": payload.get("project_id"),
        "source_branch": payload.get("source_branch"),
        "git_url": payload.get("git_url"),
    }


@router.post("/{task_id}/stop")
async def stop_task(
    task_id: str,
    _access: dict = Depends(require_task_access("member")),
):
    """Stop a running task, or take a queued one out of the queue."""
    agent_service = get_agent_service()

    # Queued first: a task only moves from queued to running (#2434).
    if not (
        await agent_service.is_queued_anywhere(task_id)
        or await agent_service.is_running_anywhere(task_id)
    ):
        # Waiting for an answer: end the wait, or the timeout restarts it (#2631).
        _, _, _, spec_dir = _resolve_task(task_id)
        if not await asyncio.to_thread(stop_waiting, spec_dir):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Task is not running",
            )
    elif not await agent_service.stop_task(task_id):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to stop task",
        )

    # Emit status change for real-time frontend update
    await emit_task_status(task_id, "backlog")

    await audit_task_action(_access, ACTION_TASK_STOP, task_id)
    return {
        "success": True,
        "task_id": task_id,
        "message": "Task stopped",
    }


async def _refuse_recovery_while_running(
    task_id: str, agent_service: Any, *, force: bool
) -> None:
    """409 when a build for ``task_id`` is still running and ``force`` is unset.

    #1619: recovery resets the task record and never deletes the k8s Job, so
    recovering a live build leaves the Job writing against a reset task and,
    with autoRestart, can put a second Job on it. Reads the same
    ``is_running_anywhere`` the cockpit's card reads, so the refusal and the badge
    cannot disagree.

    A separate function rather than an inline branch: ``recover_task`` is
    already at the strict-ruff branch ceiling, and a guard that gets
    inlined-and-forgotten is how the badge and the refusal drift apart.
    """
    if force or not await agent_service.is_running_anywhere(task_id):
        return
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=(
            f"Task {task_id} is still running — recovery would reset its "
            "record while the build keeps writing. Wait for it to finish, "
            "or pass force=true if you are certain it is dead."
        ),
    )


def _plan_or_empty(plan_file: Path, task_id: str) -> dict[str, Any]:
    """The plan Recover rebuilds from: ``{}`` when it is absent or unreadable."""
    if not plan_file.exists():
        return {}
    try:
        plan = json.loads(plan_file.read_text())
    except (OSError, ValueError, RecursionError) as e:
        logger.warning(
            "[RecoverTask] Failed to read implementation_plan.json for %s, "
            "starting from empty: %s",
            sanitize_log(task_id),
            sanitize_log(e),
        )
        return {}
    return plan if isinstance(plan, dict) else {}


@router.post("/{task_id}/recover")
async def recover_task(  # noqa: PLR0912 - refusals precede the writes they guard
    task_id: str,
    request: RecoverTaskRequest = RecoverTaskRequest(),
    _access: dict = Depends(require_task_access("member")),
):
    """Recover a stuck task by resetting its status.

    Use this when a task shows as running but the process has died.
    Optionally auto-restart the task after recovery.
    """

    # Parse task ID
    if ":" not in task_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid task ID format. Expected 'project_id:spec_id'",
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
            detail="Task/spec not found",
        )

    require_recover_clear(spec_dir)
    # A delegated task is never built here (#2399); Start delegates it again.
    from server.services.delegation_runner import delegation_issue  # noqa: PLC0415

    auto_restart = (
        request.autoRestart
        and delegation_issue(project_id, projects[project_id], spec_dir) is None
    )
    # #2533: refuse a restart before any write, not after the reset.
    if auto_restart:
        refuse_while_copilot_works(spec_dir)

    # Clean up from running_tasks if present
    agent_service = get_agent_service()

    # #1619: recovery resets the task's record and does NOT delete the k8s Job,
    # so recovering a build that is still running leaves a live Job writing
    # against a reset task — and, with autoRestart, can put a second Job on the
    # same task. The cockpit offered exactly this over healthy builds while
    # is_running() could not see them. Expressed against the same predicate the
    # card reads, so the refusal and the badge can never disagree.
    # Queue first, running check second: a drain may start it in between (#2442).
    target = request.targetStatus or "backlog"
    if await keeps_queued_place(task_id, target, agent_service):
        return {
            "success": True,
            "data": {
                "task_id": task_id,
                "message": "Task is queued and keeps its place",
                "newStatus": "queued",
                "autoRestarted": False,
                "autoRestartError": None,
                "recovered": True,
            },
        }

    await _refuse_recovery_while_running(task_id, agent_service, force=request.force)
    await refuse_while_fixing(task_id, agent_service)
    # targetStatus is free text; "planning" or "cancelled" show as Backlog too.
    await drop_finished_run(
        task_id, map_backend_status_to_frontend(target), agent_service
    )
    # Between two processes there is no entry, but there is a run to stop (#2523).
    if task_id in agent_service.running_tasks or agent_service.between_runs(task_id):
        try:
            # The one stop path: bounded, and its monitor starts nothing (#2494).
            await agent_service.stop_task(task_id)
        except Exception as e:
            logger.warning(
                "[RecoverTask] Failed to terminate stale process for %s: %s",
                sanitize_log(task_id),
                sanitize_log(e),
            )
        # Only delete if still present (might have been cleaned up by monitor)
        if task_id in agent_service.running_tasks:
            del agent_service.running_tasks[task_id]
        await agent_service.end_spec_claim(task_id)  # #2495: before a restart

    # Sync from worktree to main spec first to preserve progress
    sync_worktree_to_main_spec(project_path, spec_id, replace_damaged=True)

    # Reset status in implementation_plan.json
    plan_file = spec_dir / "implementation_plan.json"
    plan = _plan_or_empty(plan_file, task_id)

    # Reset status from request body or default to backlog
    reset_status = request.targetStatus or "backlog"
    auto_restarted = False
    auto_restart_error = None
    reset_to = reset_status
    review_reason: list[str] = []  # a parked restart a drain already failed

    # Reset any reviewReason when moving out of human review states
    clears_review = reset_status in ("backlog", "in_progress", "ai_review", "done")
    if clears_review:
        plan.pop("reviewReason", None)

    plan["status"] = reset_status
    plan_file.write_text(json.dumps(plan, indent=2))

    # Issue #259: control-plane state is authoritative in the agent-immutable store.
    task_control.write_control(
        spec_dir,
        status=reset_status,
        clear_review_reason=clears_review,
        updated_by="web_user",
    )

    # Auto-restart if requested
    if auto_restart:
        try:
            restarted = await agent_service.start_task_execution(
                task_id=task_id,
                project_path=project_path,
                spec_id=spec_id,
                auto_continue=True,
            )
            auto_restarted = True
            reset_status = "in_progress"

            if restarted is None:
                # Parked: the queue wrote "queued". Do not write over it (#2442).
                reset_status = "queued"
                # A drain may have settled it already; do not say Queued (#2476).
                control = task_control.read_control(spec_dir)
                # Unchanged since Recover wrote it above: parked, or a Kubernetes Job.
                if (stored := control.get("status")) not in (None, reset_to):
                    reset_status = stored
                    if reason := control.get("reviewReason"):
                        review_reason = [reason]
            else:
                # Persist updated status so UI doesn't immediately revert to backlog on refresh
                plan["status"] = reset_status
                plan.pop("reviewReason", None)
                plan_file.write_text(json.dumps(plan, indent=2))
                task_control.write_control(
                    spec_dir,
                    status=reset_status,
                    clear_review_reason=True,
                    updated_by="web_server",
                )
        except task_control.ControlUnreadableError:
            raise
        except SpecRoutingError as e:
            auto_restart_error = e.detail  # fixed text: say why (#2474)
        except Exception as e:
            # If auto-restart fails, still return success for recovery

            logging.getLogger(__name__).warning(
                "Auto-restart failed for %s: %s", sanitize_log(task_id), sanitize_log(e)
            )
            auto_restart_error = client_error(logger, "Auto-restart failed", e)

    # Emit status change via WebSocket (single final status to avoid UI flicker)
    await emit_task_status(task_id, reset_status, *review_reason)

    # Return wrapped response to match frontend expectations
    await audit_task_action(_access, ACTION_TASK_RECOVER, task_id)
    return {
        "success": True,
        "data": {
            "task_id": task_id,
            "message": "Task recovered"
            + (" and restarted" if auto_restarted else f" and reset to {reset_status}"),
            "newStatus": reset_status,
            "reviewReason": review_reason[0] if review_reason else None,
            "autoRestarted": auto_restarted,
            "autoRestartError": auto_restart_error,
            "recovered": True,
        },
    }


def _create_and_run_metadata(
    request: CreateAndRunRequest, title: str, description: str
) -> dict[str, Any]:
    """Build create-and-run's task_metadata.json (#392, #394); keeps the route under PLR0915."""
    task_metadata: dict[str, Any] = {}
    if request.parallel is not None:
        task_metadata["parallel"] = request.parallel
    if request.workers is not None:
        task_metadata["workers"] = request.workers
    # Opt-in: auto-handover the finished build to TFactory for testing (#496).
    if getattr(request, "auto_handover_tfactory", False):
        task_metadata["auto_handover_tfactory"] = True
    if request.mode and request.mode != "full":  # "full" is the default — don't persist
        task_metadata["mode"] = request.mode
    if request.model:
        task_metadata["model"] = request.model
    if request.complexity:
        task_metadata["complexity"] = request.complexity

    # Hybrid skill auto-selection (#394) — propose step. With no manual skills,
    # rank relevant skills from the task description and persist them as
    # suggestedSkills; the build uses them when no selectedSkills are set (see
    # AgentService._write_skill_context). No LLM cost — deterministic matcher.
    if not task_metadata.get("selectedSkills"):
        try:
            from server.services.skills_service import get_skills_service

            suggested = get_skills_service().suggest_selected_skills(
                f"{title}\n{description}", max_results=5
            )
            if suggested:
                task_metadata["suggestedSkills"] = suggested
        except Exception:  # noqa: BLE001 - skill proposal is best-effort
            pass
    return task_metadata


@router.post("/create-and-run")
@guarded_by(ProjectAccessChecker)
async def create_and_run_task(
    project_id: str,
    title: str,
    description: str,
    request: CreateAndRunRequest,
    raw_request: Request = None,  # noqa: RUF013 — FastAPI injects; None lets direct callers omit
    _access: ProjectAccess = Depends(require_project_access("member")),
):
    """Create a new task and immediately start execution.

    This is a convenience endpoint that combines task creation
    with spec creation and execution.
    """
    projects = load_projects()

    if project_id not in projects:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )

    project_path = Path(projects[project_id]["path"])
    agent_service = get_agent_service()

    # Create the spec up front with a deterministic, board-trackable id (NNN-slug)
    # and seed requirements.json — mirroring the create-task path. Previously this
    # used a temporary "pending-<uuid>" id; the spec orchestrator renames any
    # "pending" directory once requirements are gathered
    # (rename_spec_dir_from_requirements), which orphaned the tracked task as
    # "stuck" and produced a doubled-slug skeleton. A non-pending id is never
    # renamed, so the board task id and the spec dir stay in sync. (#232)
    specs_dir = project_path / ".aifactory" / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)
    spec_id = get_next_spec_id(project_path, title)
    spec_dir = specs_dir / spec_id
    spec_dir.mkdir(exist_ok=True)
    requirements: dict = {
        "title": title,
        "description": description,
        "created_at": datetime.now(UTC).isoformat(),
    }
    requirements.update(principal_attribution(_access))
    # Persist upstream provenance (#332) so the PFactory→issue→spec chain is
    # traversable. Optional — omitted entirely when no fields are provided.
    if request.provenance is not None:
        prov = request.provenance.model_dump(exclude_none=True, exclude_defaults=True)
        if prov:
            requirements["provenance"] = prov
    (spec_dir / "requirements.json").write_text(json.dumps(requirements, indent=2))

    # Persist execution options so the spec→plan→build auto-continue honors them
    # (#392). The build handoff reads parallel/workers from task_metadata.json
    # via AgentService._read_parallel_opts; without this, create-and-run builds
    # run serial (workers.max=1) even when parallel:true/workers:N was requested,
    # making the #376 wave executor unreachable from the primary web flow.
    task_metadata = _create_and_run_metadata(request, title, description)
    if task_metadata:
        (spec_dir / "task_metadata.json").write_text(
            json.dumps(task_metadata, indent=2)
        )

    # Multi-tenancy (#925): record the creating tenant (no-op unless enabled).
    stamp_spec_tenant(spec_dir, resolve_tenant(raw_request))

    task_id = f"{project_id}:{spec_id}"

    try:
        await agent_service.start_spec_creation(
            task_id=task_id,
            project_path=project_path,
            title=title,
            description=description,
            complexity=request.complexity,
            auto_continue=request.auto_continue,
        )
    except BuildBackendUnavailableError:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=client_error(logger, "Failed to start task creation", e),
        )

    await audit_task_action(
        _access,
        ACTION_TASK_CREATE,
        task_id,
        raw_request,
        details={"project_id": project_id, "title": title, "via": "create-and-run"},
    )
    return {
        "success": True,
        "task_id": task_id,
        "message": "Task creation started. Connect to WebSocket for progress updates.",
    }


def _gate_baseline_drift(plan: dict[str, Any], project_path: Path) -> BaselineDrift:
    """Reject a plan approved against a stale baseline; warn otherwise (#1109).

    A free function rather than inline in ``create_from_trusted_plan`` so the
    route keeps its branch budget — the handler is already at the strict-ruff
    PLR0912 ceiling, and a supply-chain gate is not the thing to cram in.
    """
    drift = check_baseline_drift(plan, project_path)
    if baseline_drift_rejects(drift):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "message": "Plan rejected — approved against a stale baseline",
                "reasons": [drift.reason()],
                "baseline_drift": drift.to_provenance(),
            },
        )
    if drift.diverged or drift.status == DRIFT_UNKNOWN:
        logging.getLogger(__name__).warning(
            "[trusted-plan] baseline %s: %s", drift.status, drift.reason()
        )
    return drift


def _stamp_baseline_drift(requirements: dict[str, Any], drift: BaselineDrift) -> None:
    """Record the baseline verdict on the spec's provenance (#1109).

    Written even when it did not reject: a build that ran against a drifted (or
    unverifiable) baseline has to say so on its own record — "we proceeded" is a
    decision, and an auditor should not have to reconstruct it from a log line.
    A contract with no baseline (greenfield / v1) records nothing.
    """
    if drift.status == DRIFT_ABSENT:
        return
    existing = requirements.get("provenance")
    prov: dict[str, object] = existing if isinstance(existing, dict) else {}
    prov["baseline_drift"] = drift.to_provenance()
    requirements["provenance"] = prov


_STAGE_LABELS = (
    "factory:intent",
    "factory:spec",
    "factory:plan",
    "factory:queued",
)


def _extract_plan_handoff(
    request: FromPlanRequest, project_id: str, project_path: Path
) -> dict[str, Any]:
    """Validate handoff fields and extract branch identity from signed provenance."""
    raw_prov = (
        request.plan.get("provenance") if isinstance(request.plan, dict) else None
    )
    signed = raw_prov if isinstance(raw_prov, dict) else {}
    req_prov = (
        request.provenance.model_dump(exclude_none=True, exclude_defaults=True)
        if request.provenance is not None
        else {}
    )
    for key in ("source_branch", "approved_head_sha", "pr_number"):
        if signed.get(key) is None and (
            getattr(request, key) is not None or req_prov.get(key) is not None
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="handoff fields must be inside the signed plan provenance",
            )
    if signed.get("source_branch") and not signed.get("base_ref"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="adopted base_ref must be inside the signed plan provenance",
        )
    mismatches: list[str] = []
    for key, req_val in (
        ("base_ref", request.base_ref or request.baseBranch),
        ("source_branch", request.source_branch),
        ("approved_head_sha", request.approved_head_sha),
        ("pr_number", request.pr_number),
    ):
        signed_val = signed.get(key)
        if signed_val is not None:
            for candidate in (req_val, req_prov.get(key)):
                if candidate is not None and candidate != signed_val:
                    mismatches.append(
                        f"request {key} ({candidate!r}) does not match "
                        f"signed provenance.{key} ({signed_val!r})"
                    )
        elif req_val is not None and req_prov.get(key) not in (None, req_val):
            mismatches.append(
                f"request.{key} ({req_val!r}) does not match "
                f"request.provenance.{key} ({req_prov.get(key)!r})"
            )
    if (
        signed.get("repo")
        and req_prov.get("repo")
        and req_prov["repo"] != signed["repo"]
    ):
        mismatches.append(
            f"request provenance.repo ({req_prov['repo']!r}) does not match "
            f"signed provenance.repo ({signed['repo']!r})"
        )
    if mismatches:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "message": "Plan rejected — request handoff fields disagree with signed provenance",
                "reasons": mismatches,
            },
        )
    raw_repo = str(signed.get("repo") or req_prov.get("repo") or "").strip()
    provider_hint = str(signed.get("provider") or "").strip().lower()
    if raw_repo and ":" not in raw_repo and provider_hint and provider_hint != "github":
        raw_repo = f"{provider_hint}:{raw_repo}"
    checked_repo = (
        _check_declared_repo(project_id, project_path, raw_repo) if raw_repo else ""
    )
    base_ref = (
        signed.get("base_ref")
        or request.base_ref
        or req_prov.get("base_ref")
        or request.baseBranch
    )
    if (base_ref is not None and not _safe_branch(base_ref)) or (
        signed.get("source_branch")
        and (not _safe_branch(base_ref) or base_ref == signed["source_branch"])
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="base_ref must be a safe branch different from source_branch",
        )
    return {
        "repo": checked_repo,
        "base_ref": base_ref,
        "source_branch": signed.get("source_branch"),
        "approved_head_sha": signed.get("approved_head_sha"),
        "pr_number": signed.get("pr_number"),
    }


async def _adopt_plan_handoff(
    project_id: str,
    project_path: Path,
    spec_id: str,
    spec_dir: Path,
    handoff: dict[str, Any],
) -> None:
    """Record adopted branch and best-effort transition issue label to factory:building."""
    if not handoff.get("source_branch"):
        return
    record_branch(project_path, spec_id, handoff["source_branch"])
    try:
        reqs = json.loads((spec_dir / "requirements.json").read_text())
        prov = reqs.get("provenance") if isinstance(reqs, dict) else {}
        issue_num = prov.get("issue_number") if isinstance(prov, dict) else None
        if not isinstance(issue_num, int):
            return
        from server.routes.github import _get_project_provider  # noqa: PLC0415

        provider = _get_project_provider(project_id, repo_ref=handoff["repo"] or None)
        await provider.remove_labels(issue_num, list(_STAGE_LABELS))
        await provider.apply_labels(issue_num, ["factory:building"])
    except Exception as exc:  # noqa: BLE001 — cosmetic label transition is best-effort
        logger.debug(
            "[from-plan] label transition to factory:building skipped: %s",
            sanitize_log(exc),
        )


async def _authorize_resolved_project(
    raw_request: Request | None,
    project_id: str,
    db: AsyncSession,
    projects: dict[str, Any],
) -> dict[str, Any] | ProjectAccess:
    if raw_request is None or not isinstance(db, AsyncSession):
        raise HTTPException(status_code=401, detail="Authentication required")
    if _auth_disabled() and project_id in projects:
        user = getattr(raw_request.state, "user", None)
        return (
            user
            if isinstance(user, dict)
            else {"id": "default", "role": "admin", "is_service": True}
        )
    return await require_project_access("member")._authorize(
        project_id, raw_request, db
    )


def _submitted_spec(
    project_path: Path, plan: dict[str, Any], tenant: str
) -> str | None:
    """Find an installed signed contract for this plan's submission_id, if any.

    shortcut: check-then-create is not atomic across concurrent POSTs; PFactory
    holds its emit lease per session, so only sequential retries reach here.
    Add a per-(project, submission_id) lock if another sender appears.
    """
    provenance = plan.get("provenance")
    submission_id = (
        provenance.get("submission_id") if isinstance(provenance, dict) else None
    )
    specs_dir = project_path / ".aifactory" / "specs"
    if submission_id is None or not specs_dir.is_dir():
        return None
    for spec_dir in specs_dir.iterdir():
        if (
            spec_dir.is_symlink()
            or not spec_dir.is_dir()
            or spec_tenant(spec_dir) != tenant
        ):
            continue
        contract_file = spec_dir / "context" / "task_contract.json"
        try:
            contract = json.loads(contract_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        provenance = contract.get("provenance") if isinstance(contract, dict) else None
        if (
            isinstance(provenance, dict)
            and provenance.get("submission_id") == submission_id
            and verify_trusted_plan(contract).ok
        ):
            return spec_dir.name
    return None


@router.post("/from-plan")
@guarded_by(ProjectAccessChecker)
async def create_from_trusted_plan(  # noqa: PLR0912, PLR0913 - ordered trust gates before allocation; FastAPI route params
    project_id: str,
    title: str,
    description: str,
    request: FromPlanRequest,
    raw_request: Request = None,  # type: ignore[assignment]
    db: AsyncSession = _DB_DEP,
):
    """Trusted Plan Handoff (#390): verify a signed plan and build directly.

    Verifies the plan's signature + completeness checklist. If trusted-complete,
    installs ``implementation_plan.json``, marks the spec approved, and starts
    the build — bypassing the full spec pipeline (discovery → … → plan). A
    tampered, unsigned, or incomplete plan is rejected with 422.
    """
    projects = load_projects()
    # #321: PFactory's plan handoff addresses the project by the repo it planned
    # against (owner/repo), not AIFactory's internal UUID. Resolve slug/name -> id
    # so the handoff reaches the registered project instead of 404ing.
    resolved = resolve_project_id(project_id)
    if resolved is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Project not found"
        )
    project_id = resolved
    _access = await _authorize_resolved_project(raw_request, project_id, db, projects)

    project_path = Path(projects[project_id]["path"])
    agent_service = get_agent_service()

    # Gate FIRST, allocate second (#1108). verify_trusted_plan is pure — the same
    # signature + completeness gates ingest_trusted_plan runs internally, with no
    # filesystem dependency — so a rejected plan must not reach the allocator.
    # Before this, every 422 left an orphan spec dir holding only
    # requirements.json and advanced .counter, so any caller with `member` access
    # could inflate the counter and litter the workspace by POSTing tampered
    # plans in a loop. The orphans were also indistinguishable from a spec whose
    # build failed early — noise exactly where an auditor looks after a rejection.
    verdict = verify_trusted_plan(request.plan)
    if not verdict.ok:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "message": "Plan rejected — not trusted-complete",
                "reasons": verdict.reasons,
            },
        )

    handoff = _extract_plan_handoff(request, project_id, project_path)

    existing = _submitted_spec(project_path, request.plan, resolve_tenant(raw_request))
    if existing is not None:
        return {
            "success": True,
            "task_id": f"{project_id}:{existing}",
            "approved_by": verdict.approved_by,
            "approval_timestamp": verdict.approval_timestamp,
            "message": "Trusted plan already submitted.",
        }

    # Baseline freshness (#1109). The signature answers "did anyone edit the
    # instructions"; this answers "are the instructions still about this
    # codebase". Both copies of the approved commit are inside the signed bytes,
    # and nothing read them back — so a plan approved against commit A was built
    # against commit B in silence. Gated here, before allocation, for the same
    # reason as the verdict above (#1108): a rejected plan must not leave an
    # orphan spec dir or advance the counter.
    drift = _gate_baseline_drift(request.plan, project_path)

    specs_dir = project_path / ".aifactory" / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)
    spec_id = get_next_spec_id(project_path, title)
    spec_dir = specs_dir / spec_id
    spec_dir.mkdir(exist_ok=True)

    requirements: dict = {
        "title": title,
        "description": description,
        "created_at": datetime.now(UTC).isoformat(),
    }
    if request.provenance is not None:
        prov = request.provenance.model_dump(exclude_none=True, exclude_defaults=True)
        if prov:
            requirements["provenance"] = prov
    # RFC-0001 correlation: stamp the GitHub issue (from the contract's numeric
    # correlation_key) into the FIRST requirements.json write — before the task is
    # ever listed — so the cockpit's AIFactory adapter reads githubIssueNumber from
    # the very first poll. Otherwise an early poll sees None and CFactory mints an
    # orphaned `af-<spec>` duplicate card that never threads. (ingest's
    # _record_approval_provenance preserves this issue_number.)
    corr = (
        request.plan.get("correlation_key") if isinstance(request.plan, dict) else None
    )
    if corr is not None and str(corr).isdigit():
        prov = requirements.get("provenance")
        prov = prov if isinstance(prov, dict) else {}
        prov.setdefault("issue_number", int(corr))
        requirements["provenance"] = prov
    # #1109: record the baseline verdict even when it did not reject. A build
    # that ran against a drifted (or unverifiable) baseline has to say so on its
    # own provenance — "we proceeded" is a decision, and an auditor reading this
    # spec afterwards should not have to reconstruct it from a log line.
    _stamp_baseline_drift(requirements, drift)
    (spec_dir / "requirements.json").write_text(json.dumps(requirements, indent=2))

    # Install the plan. ingest re-runs the same gate — kept as the authoritative
    # check so the install can never outrun verification even if the pre-check
    # above is moved or removed. Nothing is
    # built unless the plan is trusted-complete. Ingest also applies the v2
    # execution profile (model/parallel/workers/complexity/skills) to
    # task_metadata.json (RFC-0002).
    result = ingest_trusted_plan(spec_dir, request.plan)
    if not result.ok:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "message": "Plan rejected — not trusted-complete",
                "reasons": result.reasons,
            },
        )

    # #1667: keep the signed contract where the coding agent cannot edit it; the
    # merge gate decides from this row. No record, no build.
    try:
        await TrustedContractStore().put(
            spec_key_for_dir(spec_dir), spec_id, request.plan
        )
    except Exception as exc:
        logger.error(
            "[InstallPlan] trusted contract record not written; build not started"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Trusted contract record could not be stored",
        ) from exc

    # RFC-0001 correlation: ingest stamped {approved_by, trusted_plan} provenance;
    # also record the GitHub issue number from the contract's correlation_key so
    # the task list exposes Task.github_issue and the cockpit threads plan→code→test.
    corr = (
        request.plan.get("correlation_key") if isinstance(request.plan, dict) else None
    )
    if corr is not None and str(corr).isdigit():
        req_file = spec_dir / "requirements.json"
        try:
            reqs = json.loads(req_file.read_text())
            prov = reqs.get("provenance")
            prov = prov if isinstance(prov, dict) else {}
            prov.setdefault("issue_number", int(corr))
            reqs["provenance"] = prov
            req_file.write_text(json.dumps(reqs, indent=2))
        except (OSError, json.JSONDecodeError, ValueError) as e:
            logger.warning(
                "[InstallPlan] Failed to re-stamp issue_number provenance "
                "on requirements.json for %s: %s",
                sanitize_log(spec_id),
                sanitize_log(e),
            )

    # #2109: the plan's key becomes the Plan-Slug commit trailer (any key form).
    stamp_plan_slug(spec_dir, corr)

    # Multi-tenancy (#925): record the creating tenant (no-op unless enabled).
    # After ingest_trusted_plan, which merges the execution profile into
    # task_metadata.json — the stamp merges rather than clobbers.
    stamp_spec_tenant(spec_dir, resolve_tenant(raw_request))

    # RFC-0008: opt PLAN-driven builds into the TFactory auto-handoff too, exactly
    # like the from-issue intake path (from_issue.py) already does — a
    # PFactory→AIFactory handoff planned a TEST/handover:tfactory issue, so its
    # finished build must be INDEPENDENTLY verified. Without this the plan path
    # stopped at CODE: the build opened a PR and sat in ai_review, never handing
    # to TFactory. Same env opt-out (AIFACTORY_INTAKE_AUTO_HANDOFF) and same no-op
    # semantics when TFACTORY_BASE_URL is unset.
    if _intake_auto_handoff_enabled():
        _set_task_metadata_flag(spec_dir, "auto_handover_tfactory", True)

    # Honor the contract's execution profile when the HTTP request doesn't
    # override it: a v2 contract carries parallel/workers in its `execution`
    # block, so a caller can hand off a fully-specified plan with an empty body.
    _execution = request.plan.get("execution") or {}
    eff_parallel = (
        request.parallel if request.parallel is not None else _execution.get("parallel")
    )
    eff_workers = (
        request.workers if request.workers is not None else _execution.get("workers")
    )

    task_id = f"{project_id}:{spec_id}"
    await _adopt_plan_handoff(project_id, project_path, spec_id, spec_dir, handoff)
    try:
        await agent_service.start_task_execution(
            task_id=task_id,
            project_path=project_path,
            spec_id=spec_id,
            auto_continue=request.auto_continue,
            base_branch=handoff["base_ref"],
            mode=request.mode or "full",
            parallel=eff_parallel,
            workers=eff_workers,
        )
        await emit_task_status(task_id, "in_progress")
    except (BuildBackendUnavailableError, HTTPException):
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=client_error(logger, "Failed to start build from trusted plan", e),
        )

    await audit_task_action(
        _access,
        ACTION_TASK_CREATE,
        task_id,
        raw_request,
        details={"project_id": project_id, "title": title, "via": "from-plan"},
    )
    return {
        "success": True,
        "task_id": task_id,
        "approved_by": result.approved_by,
        "approval_timestamp": result.approval_timestamp,
        "message": "Trusted plan verified — build started, spec pipeline skipped.",
    }


def _correction_busy() -> HTTPException:
    # TFactory retries a 409 only when it says "waits in the build queue".
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="The task is running, its spec is being written, or it waits in the "
        "build queue; nothing was changed. Stop it, or send the correction "
        "after its build.",
    )


def _require_correction_target(spec_dir: Path, local: bool) -> None:
    """Refuse a correction before anything is written (#2503, #2535)."""
    # Without it the fixer would edit the main checkout's branch. A hand-back
    # run as a Job works in its own clone (``local`` is False).
    if local and not has_task_worktree(spec_dir):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This task has no local worktree, so the correction "
            "cannot be applied here. Make the change on the task's branch.",
        )


@router.post("/{task_id}/apply-correction")
async def apply_task_correction(
    task_id: str,
    request: ApplyCorrectionRequest,
    _access: dict = Depends(require_task_access("member")),
):
    """Apply a correction hand-back (e.g. from TFactory) to an existing spec.

    Writes ``QA_FIX_REQUEST.md`` onto the original spec and runs the QA Fixer.
    Confirm-first: ``confirm=false`` previews; ``confirm=true`` writes + runs.
    Part of the bidirectional AIFactory ↔ TFactory loop (#317).
    With APP_REQUIRE_CORRECTION_TRIAGE on, a request without ``triage`` is a 422,
    except the portal's Request Changes (``source="human_review"``, no
    ``tfactory_task_id``).
    A confirmed correction is a 409 while the task runs, waits in the build
    queue or has a fixer working, and when the task has no local worktree for the
    fixer (a hand-back run as a Job needs none). It is also a 409 while the task
    is paused, except to retry a rejected approval; a hand-back that was already
    accepted still answers ``duplicate``.
    """
    *_, spec_dir = _resolve_task(task_id)
    if request.confirm:
        require_approval_clear(spec_dir, retry_rejected=True)

    # #2503: a person's Request Changes note has no triage report; TFactory's does.
    human = request.source == "human_review" and not request.tfactory_task_id
    if (
        get_settings().REQUIRE_CORRECTION_TRIAGE
        and request.triage is None
        and not human
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A triage report is required (APP_REQUIRE_CORRECTION_TRIAGE); "
            "send the structured 'triage' block with the hand-back.",
        )
    # #2095: the QA fixer is an agent session; refuse before writing anything.
    # #2116: AIFACTORY_CORRECTION_BACKEND=kubejob runs it as a Job instead.
    use_job = False
    if request.confirm:
        # #2472, #2488: a queued or running build and the fixer would share one
        # worktree. Queued first: a task only moves from queued to running.
        service = get_agent_service()
        if await keeps_queued_place(
            task_id, "in_progress", service
        ) or await service.is_running_anywhere(task_id):
            raise _correction_busy()
        # An invalid flag or a failed dispatch raises BuildBackendUnavailableError,
        # which the app maps to 503; it never falls back to the in-pod fixer.
        use_job = correction_kubejob_enabled()
        if not use_job and (problem := inpod_agent_refusal()):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=problem)
        _require_correction_target(spec_dir, not (use_job and request.tfactory_task_id))

    fixer: Callable[[Path], Awaitable[dict[str, Any]]] | None = (
        dispatch_correction_fixer if use_job else None
    )
    retry = False
    if request.confirm and approval_rejected(spec_dir):
        retry = True  # #2178: a rejected-approval retry skips the stale check
        retry_fixer = fixer or _default_fixer

        async def retry_after_rejection(directory: Path) -> dict[str, Any]:
            close_approval_rejection(directory)
            return await retry_fixer(directory)

        fixer = retry_after_rejection

    claim = None
    if request.confirm:
        # #2489: one fixer per task, held until it ends; a build is refused too.
        claim = await get_agent_service().claim_fixer(task_id)
        if claim is None:
            raise _correction_busy()

    token = on_fixer_task.set(claim.follow) if claim is not None else None
    try:
        result = await apply_correction(
            spec_dir,
            request.fix_request_md,
            confirm=request.confirm,
            fixer_fn=fixer,
            triage=request.triage,
            manifest_hash=request.manifest_hash,
            correlation_key=request.correlation_key,
            tfactory_task_id=request.tfactory_task_id,
            tested_sha=request.tested_sha,
            retry=retry,
            # #2579: a paused task starts no fixer. A rejected approval is let
            # through: apply-correction is how it is retried.
            check_pause=partial(require_unpaused, spec_dir, retry_rejected=True),
            # #2535: every correction but a hand-back is landed like a note.
            human_note=not request.tfactory_task_id,
        )
    finally:
        if claim is not None:
            on_fixer_task.reset(token)
            # Refused, duplicate or failed: no fixer task took the claim over.
            if not claim.followed:
                await claim.release()
    # A confirm=False preview and a rejected triage write nothing: not an action.
    if result.get("success") and result.get("confirm") and result.get("started"):
        # The QA Fixer can delete the spec-dir receipt; this copy holds the merge.
        await record_handback_receipt(spec_dir)
        await audit_task_action(
            _access,
            ACTION_TASK_APPLY_CORRECTION,
            task_id,
            details={"source": request.source},
        )
    return {**result, "task_id": task_id, "source": request.source}


@router.post("/{task_id}/dispatch-to-copilot")
async def dispatch_task_to_copilot(
    task_id: str,
    request: CopilotDispatchRequest,
    _access: dict = Depends(require_task_access("member")),
):
    """Delegate a task to the GitHub Copilot cloud agent (#458).

    Assigns the linked GitHub issue to ``copilot-swe-agent[bot]`` and
    launches a background watcher that polls for the resulting PR (up to
    59 minutes — GitHub's hard session limit).

    Requires ``AIFACTORY_COPILOT_DISPATCH_ENABLED=true``.  If disabled or
    the gh CLI call fails and ``fallback_to_local=true``, the task's status
    is left unchanged so the caller can start the normal pipeline instead.

    Answers 409 while a build of the task is queued or running, or a fixer
    works on it; stop the task first. For 59 minutes after a hand-over or a
    delegation, this and Start on the task answer 409.

    On success the task status is set to ``copilot_running`` and the
    ``copilot_dispatch`` block is written into ``task_metadata.json``.
    """
    import asyncio

    from server.services.copilot_dispatch_service import (  # noqa: PLC0415 - as below
        AssignmentIgnoredError,
    )
    from server.services.task_log_writer import TaskLogWriter  # noqa: PLC0415 - lazy
    from server.services.task_phase import TaskPhase  # noqa: PLC0415 - lazy

    from ..services.copilot_dispatch_service import (
        CopilotDispatchService,
        is_dispatch_enabled,
        watch_for_copilot_pr,
    )

    logger = logging.getLogger(__name__)

    if not is_dispatch_enabled():
        if request.fallback_to_local:
            logger.info(
                "[copilot-dispatch] disabled — fallback signal for task %s",
                sanitize_log(task_id),
            )
            return {
                "task_id": task_id,
                "dispatched": False,
                "reason": "AIFACTORY_COPILOT_DISPATCH_ENABLED is not set",
                "fallback": True,
            }
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Copilot dispatch is not enabled on this instance",
        )

    project_id, _, project_path, spec_dir = _resolve_task(task_id)
    bound_repo = await asyncio.to_thread(
        _bound_github_repo, load_projects().get(project_id, {})
    )
    require_approval_clear(spec_dir)
    require_unpaused(spec_dir)
    if not bound_repo or _github_repo_identity(request.repo_full_name) != bound_repo:
        raise HTTPException(status_code=404, detail="Project not found")
    task_metadata_path = spec_dir / "task_metadata.json"

    from server.services.delegation_runner import drop_delegation  # noqa: PLC0415

    # #2533: no hand-over next to a queued or running build or a fixer. The claim
    # also keeps one from starting until the dispatch is recorded.
    async with hold_worktree(task_id, get_agent_service()):
        refuse_while_copilot_works(spec_dir)  # #2545: no second paid agent
        drop_delegation(task_id)  # handed over by hand: nothing else is posted (#2422)
        service = CopilotDispatchService()
        try:
            with project_github_token(project_path):
                dispatch_meta = await asyncio.to_thread(
                    service.dispatch, bound_repo, request.issue_number
                )
        except RuntimeError as exc:
            logger.warning(
                "[copilot-dispatch] dispatch failed task=%s: %s",
                sanitize_log(task_id),
                sanitize_log(exc),
            )
            # Our own fixed text, safe to show; anything else stays in the log.
            reason = (
                str(exc)
                if isinstance(exc, AssignmentIgnoredError)
                else client_error(logger, "dispatch task to copilot failed", exc)
            )
            if isinstance(exc, AssignmentIgnoredError):
                TaskLogWriter(spec_dir, project_id).add_entry(
                    spec_dir.name, TaskPhase.PLANNING, "info", reason
                )
            if request.fallback_to_local:
                return {
                    "task_id": task_id,
                    "dispatched": False,
                    "reason": reason,
                    "fallback": True,
                }
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY, detail=reason
            ) from exc

        # Persist dispatch metadata.
        _patch_task_metadata(task_metadata_path, {"copilot_dispatch": dispatch_meta})

    # Emit status transition.
    await emit_task_status(task_id, "copilot_running")

    # Launch background PR watcher (fire-and-forget — 59-minute deadline).
    def _on_pr_opened(pr_number: int, pr_url: str | None) -> None:
        import asyncio as _asyncio

        loop = _asyncio.get_event_loop()
        if loop.is_running():
            # RUF006 is suppressed on the next statement (#1484): one UI status
            # transition. The watcher that does the actual work IS anchored (see the
            # spawn() below); losing this emit costs a badge refresh, not the dispatch.
            loop.create_task(  # noqa: RUF006
                emit_task_status(task_id, "copilot_pr_opened")
            )

    with project_github_token(project_path):
        spawn(
            watch_for_copilot_pr(
                task_id=task_id,
                repo_full_name=bound_repo,
                issue_number=request.issue_number,
                task_metadata_path=task_metadata_path,
                on_pr_opened=_on_pr_opened,
            )
        )

    await audit_task_action(
        _access,
        ACTION_TASK_DISPATCH,
        task_id,
        details={"repo": bound_repo, "issue_number": request.issue_number},
    )
    return {
        "task_id": task_id,
        "dispatched": True,
        "agent_handle": dispatch_meta["agent_handle"],
        "dispatched_at": dispatch_meta["dispatched_at"],
        "issue_number": request.issue_number,
        "repo": bound_repo,
    }


def _patch_task_metadata(path: Path, updates: dict) -> None:
    """Merge ``updates`` into ``task_metadata.json``, creating it if absent."""
    existing: dict = {}
    if path.exists():
        try:
            existing = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(
                "Failed to read existing %s, starting from empty: %s",
                sanitize_log(path),
                sanitize_log(e),
            )
    existing.update(updates)
    path.write_text(json.dumps(existing, indent=2))
