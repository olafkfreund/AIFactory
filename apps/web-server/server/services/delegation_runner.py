"""Run the Copilot delegation flow for a prepared spec.

Shared by ``auto_fix_service.start_auto_fix`` and the wizard task-start
route (``routes/execution.py::start_task``). Both paths converge here so
there's exactly one place that knows how to:

1. Spawn the planner-only subprocess.
2. **Await** that subprocess to completion (gap #3 from issue #144 — the
   original V1-B inline path returned immediately after spawn, which meant
   the enrichment comment was rendered before ``implementation_plan.json``
   was written).
3. Render the AIFactory enrichment comment.
4. Skip if a previous run already posted an enrichment comment on the same
   issue (bonus dedupe from #144).
5. Post the comment + assign Copilot.
6. Persist the queue/task state + emit a ``task:status`` event.

Caller is responsible for having already verified that the project's
``gitProvider == "github"`` and that the task wants delegation. This
helper does not gate on either — it assumes the policy decision is done.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from pathlib import Path
from typing import Any

from core.proc_tree import kill_descendants
from factory_common.logsafe import sanitize_log
from fastapi import HTTPException

from server.services import question_answers, question_pause, task_control
from server.services.build_backend import (
    _SWEEP_GRACE_SECONDS as JOB_START_GRACE_SECONDS,
)
from server.services.copilot_dispatch_service import copilot_refusal, record_hand_over
from server.services.question_guards import paused_reason, scan_held
from server.services.task_log_writer import TaskLogWriter
from server.services.task_phase import TaskPhase
from server.services.tfactory_route import SpecRoutingError
from server.specpath import spec_dir_for

logger = logging.getLogger(__name__)


# Marker the formatter emits on every enrichment comment. We grep for it to
# detect a prior delegation run on the same issue so we don't double-post.
ENRICHMENT_MARKER = "## ✨ AIFactory enrichment"

# How long to wait for the planner subprocess to write
# implementation_plan.json before killing it and failing the delegation (#2555).
PLANNER_TIMEOUT_SECONDS = 300
# How long to wait for the process monitor to finish with the planner: it copies
# the plan back from the worktree after the process has exited.
MONITOR_TIMEOUT_SECONDS = 60

# The running post per task in this process: a second caller shares it (#2422).
_posting: dict[str, asyncio.Task[dict[str, Any]]] = {}


_planning: dict[str, asyncio.Task[str | None]] = {}  # planner runs in this process


class PlannerFailedError(Exception):
    """No plan came out of the planner: nothing is posted or assigned (#2555).

    ``reason`` is a fixed text of ours, safe to show in an answer.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _log_planner_failure(
    spec_dir: Path, project_id: str, reason: str, detail: str = ""
) -> None:
    """Say why it was not delegated, on the task and its Auto-Fix item."""
    logger.warning(
        "[delegation_runner] not delegated task=%s: %s",
        sanitize_log(spec_dir.name),
        sanitize_log(reason),
    )
    with contextlib.suppress(Exception):  # the log line above is the fallback
        writer = TaskLogWriter(spec_dir, project_id)
        note = f"Not delegated: {reason}. Nothing was posted or assigned."
        writer.add_entry(
            spec_dir.name,
            TaskPhase.PLANNING,
            "error",
            f"{note}\n{detail}".strip(),
        )
        writer.set_phase_status(spec_dir.name, TaskPhase.PLANNING, "failed")
    with contextlib.suppress(Exception):
        from .auto_fix_service import mark_failed  # noqa: PLC0415 - import cycle

        mark_failed(project_id, spec_dir.name, detail or reason)


async def _wait_for_planner(agent_service: Any, task_id: str, proc: Any) -> str | None:
    """Wait for the planner and the monitor. None, or why the run failed."""
    while True:
        timed_out = False
        try:
            await asyncio.wait_for(proc.wait(), timeout=PLANNER_TIMEOUT_SECONDS)
        except TimeoutError:
            timed_out = True
            # The monitor retries a failed run only on attempt 1. Our kill must
            # not start a paid run that nothing judges.
            agent_service._task_profiles.setdefault(task_id, {})["attempt"] = 2
            # The whole group and any setsid child: the model CLI spends too.
            kill_descendants(proc)
            agent_service._kill_group(proc)  # by group id: the leader may be gone
        # The monitor copies the plan back, then drops or replaces the entry.
        for _ in range(int(MONITOR_TIMEOUT_SECONDS / 0.1)):
            if agent_service.running_tasks.get(task_id) is not proc:
                break
            await asyncio.sleep(0.1)
        if timed_out:
            return f"the planner did not finish within {PLANNER_TIMEOUT_SECONDS} s"
        # The monitor may start a retry (profile failover, model fallback): that
        # run is the one to judge.
        retry = agent_service.running_tasks.get(task_id)
        if retry in (None, proc):
            break
        proc = retry
    # A stopped planner may exit 0 with a partial plan.
    if getattr(proc, "stopped_by_user", False) is True:
        return "the planner was stopped"
    if proc.returncode != 0:
        return f"the planner process exited with code {proc.returncode}"
    return None


def _require_not_paused(
    spec_dir: Path, error: type[HTTPException] = HTTPException, *, scan: bool = True
) -> None:
    """Refuse with 409 while the task waits for a person (#2394).

    ``scan=False`` ahead of a planning run, which scans the content again.
    """
    from .agent_service import run_stopped  # noqa: PLC0415 - import cycle

    if run_stopped():  # a Stop during a hand-off: post and assign nothing (#2523)
        raise error(409, "task was stopped")
    control = task_control.read_control(spec_dir)
    reason = paused_reason(control)
    # An answer restarts the task before it clears needs_input.
    if reason == "needs_input" and question_answers.answers_resuming(spec_dir):
        reason = None
    if not reason and scan and scan_held(spec_dir, control):
        reason = "injection_scan"
    if reason:
        raise error(409, f"task is paused: {reason}")
    # The planner writes its question before it exits; the monitor records the
    # pause later, so the control state alone is too early here.
    if question_pause.local_pause_claimed(spec_dir) and (
        question_pause.confirm_local(spec_dir) is not None
    ):
        raise error(409, "task is paused: needs_input")


def delegation_issue(
    project_id: str, project: dict[str, Any], spec_dir: Path
) -> int | None:
    """The issue number when this task is delegated, else None: build locally.

    The one rule for Start, Approve, Recover and spec creation. A declined or
    answered delegation is not handed over again (#2400). A ticked task that
    cannot be handed over raises: it is never built here instead (#2589).
    """
    from .auto_fix_service import (  # noqa: PLC0415 - import cycle
        _read_task_metadata,
        delegation_closed,
    )

    flags = _read_task_metadata(spec_dir)
    if not flags.get("enableDelegation") or delegation_closed(
        project_id, spec_dir.name
    ):
        return None
    settings = project.get("settings") or {}
    if (settings.get("gitProvider") or "github").lower() not in ("github", "gitlab"):
        raise DelegationImpossibleError(_NO_AGENT)
    issue = flags.get("githubIssueNumber")
    if isinstance(issue, str) and issue.isascii() and issue.isdigit():
        return int(issue)
    if isinstance(issue, int) and not isinstance(issue, bool):
        return issue
    raise DelegationImpossibleError(_NO_ISSUE)


async def park_impossible(
    task_id: str, spec_dir: Path, refused: DelegationImpossibleError
) -> None:
    """An automatic path cannot answer 409: say it on the task and park (#2589)."""
    project_id, _, spec_id = task_id.partition(":")
    writer = TaskLogWriter(spec_dir, project_id)
    writer.add_entry(spec_id, TaskPhase.PLANNING, "info", refused.detail)
    # The entry opens a phase, and the board shows an open phase as in progress.
    writer.set_phase_status(spec_id, TaskPhase.PLANNING, "completed")
    await park_and_announce(task_id, spec_dir)


async def park_refused(
    task_id: str, spec_dir: Path, refused: HandOverRefusedError
) -> None:
    """Park after a refused hand-over; only the impossible one is not yet logged."""
    if isinstance(refused, DelegationImpossibleError):
        await park_impossible(task_id, spec_dir, refused)
    else:
        await park_and_announce(task_id, spec_dir)


def _has_subtasks(spec_dir: Path) -> bool:
    try:
        plan = json.loads((spec_dir / "implementation_plan.json").read_text())
        return any(phase.get("subtasks") for phase in plan.get("phases", []))
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def discard_failed_plan(project_path: Path, spec_id: str) -> None:
    """Set aside a failed planner's plan, so the next run plans again (#2555).

    Both copies: the next planner reads the worktree one. A copy is kept as
    ``implementation_plan.failed.json``. Never raises.
    """
    if not project_path or not spec_id:
        return
    worktree = project_path / ".aifactory" / "worktrees" / "tasks" / spec_id
    for root in (project_path, worktree):
        try:
            spec_dir = spec_dir_for(root, spec_id)
            if not _has_subtasks(spec_dir):
                continue
            path = spec_dir / "implementation_plan.json"
            text = path.read_text()
            (spec_dir / "implementation_plan.failed.json").write_text(text)
            path.write_text(json.dumps({**json.loads(text), "phases": []}, indent=2))
        except Exception:  # the monitor must go on
            logger.exception(
                "[delegation_runner] failed plan not set aside spec=%s",
                sanitize_log(spec_id),
            )


def _agent_service() -> Any:  # AgentService — the import would be a cycle
    from server.services.agent_service import get_agent_service  # noqa: PLC0415

    return get_agent_service()


async def _planner_job_runs(task_id: str, spec_dir: Path) -> bool:
    """A planning Job is still out: its plan is not finished (#2555)."""
    agent_service = _agent_service()
    if agent_service._kubejob_backend_enabled() is not True:
        return False
    if not task_control.read_control(spec_dir).get("delegation"):
        return False
    return task_id in (await agent_service._active_job_ids() or ())


def _has_local_run(task_id: str) -> bool:
    return task_id in _agent_service().running_tasks


def _park(spec_dir: Path) -> None:
    """Nothing runs here any more (#2399): an active status reads as stuck."""
    from .agent_service import run_stopped  # noqa: PLC0415 - import cycle

    if run_stopped():  # the Stop wrote the status; a later run may own it (#2523)
        return
    control = task_control.read_control(spec_dir)
    if control.get("status") == "in_progress" and not control.get("reviewReason"):
        task_control.write_control(spec_dir, status="backlog")


async def park_and_announce(task_id: str, spec_dir: Path) -> None:
    """Park, and tell the live page, which may still show the task as active."""
    from server.websockets.events import emit_task_status  # noqa: PLC0415

    _park(spec_dir)
    # No status on disk reads as backlog too: spec creation rewrites the plan.
    if task_control.read_control(spec_dir).get("status") in (None, "backlog"):
        await emit_task_status(task_id, "backlog")


def _job_spec_dir(job_id: str) -> Path:
    from server.project_registry import resolve_project_path  # noqa: PLC0415

    project_id, _, spec_id = job_id.partition(":")
    return spec_dir_for(resolve_project_path(project_id), spec_id)


def planner_overdue(job_id: str) -> bool:
    """True when a delegated planning Job has passed the planner's time limit."""
    marker = task_control.read_control(_job_spec_dir(job_id)).get("delegation")
    started = (marker or {}).get("startedAt")
    # A Job also has to be scheduled, pull its image and unpack first.
    limit = timedelta(seconds=JOB_START_GRACE_SECONDS + PLANNER_TIMEOUT_SECONDS)
    return (
        bool(started)
        and datetime.now(UTC) - datetime.fromisoformat(str(started)) > limit
    )


def drop_delegation(task_id: str) -> Path | None:
    """Forget a pending delegation. Never raises.

    The spec folder when one was pending, so a stop can set its plan aside.
    """
    try:
        spec_dir = _job_spec_dir(task_id)
        return spec_dir if task_control.claim_delegation(spec_dir) else None
    except Exception:  # noqa: BLE001 - a stop must not fail over this
        logger.warning(
            "[delegation_runner] could not drop delegation task=%s",
            sanitize_log(task_id),
            exc_info=True,
        )
        return None


def discard_stopped_run_plan(proc: object, spec_dir: Path | None) -> None:
    """A stopped local planner's plan is partial: set it aside (#2555)."""
    if spec_dir and getattr(proc, "planner_only", False) is True:
        discard_failed_plan(spec_dir.parents[2], spec_dir.name)


def discard_stopped_job_plan(task_id: str, spec_dir: Path) -> None:
    """A stopped planning Job's plan is partial: set it aside and say so."""
    discard_failed_plan(spec_dir.parents[2], spec_dir.name)
    project_id = task_id.partition(":")[0]
    _log_planner_failure(spec_dir, project_id, "the planner was stopped")


async def continue_delegation(
    job_id: str, active: set[str] | None = None, failed: str | None = None
) -> None:
    """The planner's Job has ended: post the plan and assign (#2422). Never raises.

    The pending mark is taken before any await, so a second call does nothing.
    ``active`` holds the running or queued job ids: a newer run keeps the mark.
    ``failed`` says why the planner run failed: nothing is posted (#2555).
    """
    if job_id in (active or ()):
        return
    project_id, _, spec_id = job_id.partition(":")
    try:
        spec_dir = _job_spec_dir(job_id)
        marker = task_control.claim_delegation(spec_dir)
        if marker is None:
            return
        if failed:
            discard_failed_plan(spec_dir.parents[2], spec_id)
        from core import (  # type: ignore[import-not-found,unused-ignore]  # noqa: PLC0415
            workspace_fetch,
        )

        from server.project_registry import load_projects  # noqa: PLC0415

        from .auto_fix_service import _provider_for  # noqa: PLC0415 - import cycle

        project = load_projects()[project_id]
        try:
            issue = delegation_issue(project_id, project, spec_dir)
        except DelegationImpossibleError as refused:
            await park_impossible(job_id, spec_dir, refused)
            return
        if issue != marker.get("issue"):
            return  # turned off, declined or changed meanwhile
        if failed:
            _log_planner_failure(spec_dir, project_id, "the planner run failed", failed)
            return
        await asyncio.to_thread(workspace_fetch.maybe_fetch_plan, spec_dir, spec_id)
        await run_delegation(
            project_id=project_id,
            project_path=spec_dir.parents[2],
            spec_id=spec_id,
            issue_number=marker["issue"],
            provider=_provider_for(project_id),
            planned=True,
        )
    except (PlannerFailedError, HandOverRefusedError):
        return  # already on the task log
    except Exception as exc:  # Start retries
        note = "Delegation did not finish. Press Start to retry."
        if isinstance(exc, HTTPException) and exc.status_code == HTTPStatus.CONFLICT:
            note = f"Not delegated, {exc.detail}. Resume it, then press Start."
        logger.exception(
            "[delegation_runner] delegation after the planning Job failed task=%s",
            sanitize_log(job_id),
        )
        with contextlib.suppress(Exception):  # the log line above is the fallback
            TaskLogWriter(_job_spec_dir(job_id), project_id).add_entry(
                spec_id,
                TaskPhase.PLANNING,
                "info",
                note,
            )


class HandOverRefusedError(SpecRoutingError):
    """The provider did not accept the assignment (409, #2557)."""


class DelegationImpossibleError(HandOverRefusedError):
    """Ticked, but there is nothing to hand over to (409, #2589)."""


_BUILD_HERE = (
    "To build it here instead, set metadata.enableDelegation to false with "
    "PUT /api/tasks/{task_id}; the portal has no control for this yet."
)
_REFUSED = (
    "Not handed over: the provider did not accept the assignment. Check that Copilot "
    "(GitLab: Duo) is switched on and that the token may start it, then press Start. "
    + _BUILD_HERE
)
_NO_ISSUE = (
    "Not started: this task is set to be delegated, but no issue is linked to it. "
    + _BUILD_HERE
)
_NO_AGENT = (
    "Not started: this task is set to be delegated, but the project's git provider "
    "has no coding agent (only GitHub and GitLab have one). " + _BUILD_HERE
)


async def run_delegation(  # noqa: PLR0913 - keyword-only call record
    *,
    project_id: str,
    project_path: Path,
    spec_id: str,
    issue_number: int,
    provider: Any,  # GitProvider — typed loosely to avoid the import dance
    planned: bool = False,
) -> dict[str, Any]:
    """Delegate, then leave the task in a status that claims no local process."""
    try:
        return await _delegate(
            project_id=project_id,
            project_path=project_path,
            spec_id=spec_id,
            issue_number=issue_number,
            provider=provider,
            planned=planned,
        )
    except Exception as exc:
        if isinstance(exc, PlannerFailedError):
            _log_planner_failure(
                spec_dir_for(project_path, spec_id), project_id, str(exc)
            )
        await park_and_announce(
            f"{project_id}:{spec_id}", spec_dir_for(project_path, spec_id)
        )
        raise
    finally:
        _park(spec_dir_for(project_path, spec_id))


async def _plan_first(
    task_id: str, project_path: Path, spec_id: str, issue_number: int
) -> str | None:
    """Run the planner. None: post the plan now. Else the status to answer."""
    agent_service = _agent_service()
    spec_dir = spec_dir_for(project_path, spec_id)
    # A Job returns no process: its end calls continue_delegation (#2422).
    deferred = agent_service._kubejob_backend_enabled() is True
    pending = task_control.read_control(spec_dir).get("delegation")
    if deferred:
        task_control.record_delegation(spec_dir, issue_number)
    queued = False
    try:
        proc = await agent_service.start_task_execution(
            task_id=task_id,
            project_path=project_path,
            spec_id=spec_id,
            auto_continue=True,
            force=True,
            stop_after_planning=True,
        )
        queued = proc is None
    except ValueError as e:
        # Keep the mark while queued: a build that launches from the queue drops it.
        if deferred and "already queued" in str(e):
            return "planning"
        if "already running" not in str(e):
            if not pending:
                drop_delegation(task_id)
            raise
        if deferred:
            control = task_control.read_control(spec_dir)
            if pending or control.get("planningOnly"):
                return "planning"
            drop_delegation(task_id)  # a full build runs: its end is not a plan
            return "started"
        # "Already running" → another caller is already planning. Wait for
        # the running process to finish before reading the plan file.
        proc = agent_service.running_tasks.get(task_id)
    except Exception:
        if not pending:  # an earlier planner may still be waiting on its mark
            drop_delegation(task_id)
        raise

    if deferred:
        return "planning"
    await _require_planner_done(agent_service, task_id, spec_dir, proc, queued=queued)
    return None


async def _require_planner_done(
    agent_service: Any,
    task_id: str,
    spec_dir: Path,
    proc: Any,
    *,
    queued: bool,
) -> None:
    """Raise unless the local planner ran to a good end (#2555)."""
    failure = None
    if queued:
        failure = (
            "the planner is waiting for a free build slot; "
            "press Start again when it has run"
        )
    elif proc is not None:
        failure = await _wait_for_planner(agent_service, task_id, proc)
    if failure:
        # A planner that stopped to ask is a pause, not a failure.
        _require_not_paused(spec_dir, question_answers.PausedAfterPlanningError)
        raise PlannerFailedError(failure)


async def _delegate(  # noqa: PLR0913 - mirrors run_delegation
    *,
    project_id: str,
    project_path: Path,
    spec_id: str,
    issue_number: int,
    provider: Any,  # GitProvider — typed loosely to avoid the import dance
    planned: bool,
) -> dict[str, Any]:
    """Execute the Copilot delegation flow for the given spec + issue.

    Returns a dict describing the outcome: ``{"status": "delegated", ...}``
    on success; ``{"status": "delegated", "warning": "..."}`` if a step
    degraded but the flow still completed (e.g. comment failed to post but
    Copilot was assigned).
    """
    from ..websockets.events import emit_task_status
    from .delegation_formatter import render_plan_as_comment

    task_id = f"{project_id}:{spec_id}"
    spec_dir = spec_dir_for(project_path, spec_id)

    # ------------------------------------------------------------------
    # 1. Spawn the planner-only subprocess and AWAIT it (gap #3).
    # ------------------------------------------------------------------
    # Before announcing planning.
    _require_not_paused(spec_dir, scan=planned or _has_subtasks(spec_dir))
    if not planned:
        if running := _posting.get(task_id):  # no second planner behind a post
            return await asyncio.shield(running)
        await emit_task_status(task_id, "planning")
    # An existing plan needs no planner: no run, on either build backend (#2399).
    # A running planner's plan is not one yet: wait for that run (#2555).
    # So is any other live run: a planner the queue started is not in _planning.
    busy = not planned and (
        await _planner_job_runs(task_id, spec_dir)
        or (task_id not in _planning and _has_local_run(task_id))
    )
    if not planned and (busy or task_id in _planning or not _has_subtasks(spec_dir)):
        run = _planning.get(task_id)
        if busy:
            waiting: str | None = "planning"
        else:
            if run is None:
                run = asyncio.create_task(
                    _plan_first(task_id, project_path, spec_id, issue_number)
                )
                _planning[task_id] = run
                run.add_done_callback(lambda _done: _planning.pop(task_id, None))
            waiting = await asyncio.shield(run)
        if waiting:
            return {
                "specId": spec_id,
                "taskId": task_id,
                "status": waiting,
                "delegatedAt": None,
                "commentPosted": False,
                "commentSkippedAsDuplicate": False,
                "copilotAssigned": False,
            }

        # ------------------------------------------------------------------
        # 2. Render the enrichment comment.
        # ------------------------------------------------------------------

    plan_md = render_plan_as_comment(
        spec_dir / "implementation_plan.json",
        spec_dir / "spec.md",
    )

    # ------------------------------------------------------------------
    # 3. Dedupe — skip if a previous run already posted the marker.
    # ------------------------------------------------------------------
    # The planner may have stopped to ask.
    _require_not_paused(spec_dir, question_answers.PausedAfterPlanningError)
    # run.py exits 0 also when the planner session fails: the plan is the proof.
    if not _has_subtasks(spec_dir):
        raise PlannerFailedError(
            "no plan was found (the planner wrote none, or it could not be "
            "read back from storage)"
        )
    # Posting now, so a still pending Job end must not post or assign again.
    task_control.claim_delegation(spec_dir)
    post = _posting.get(task_id)
    if post is None:
        post = asyncio.create_task(
            _post_and_assign(project_id, spec_dir, issue_number, provider, plan_md)
        )
        _posting[task_id] = post
        post.add_done_callback(lambda _done: _posting.pop(task_id, None))
    return await asyncio.shield(post)


async def _post_and_assign(
    project_id: str, spec_dir: Path, issue_number: int, provider: Any, plan_md: str
) -> dict[str, Any]:
    """Post the plan once, assign the provider's agent, record the delegation."""
    from server.websockets.events import (  # noqa: PLC0415 - import cycle
        broadcast_event,
        emit_task_status,
    )

    from .auto_fix_service import mark_delegated  # noqa: PLC0415 - import cycle

    spec_id = spec_dir.name
    task_id = f"{project_id}:{spec_id}"
    posted = False
    skipped_dup = False
    try:
        existing = await _existing_enrichment_comment(provider, issue_number)
        if existing is not None:
            logger.info(
                "[delegation_runner] enrichment comment already exists on "
                "issue=%s (id=%s) — skipping re-post",
                sanitize_log(issue_number),
                sanitize_log(existing),
            )
            skipped_dup = True
        else:
            await provider.add_comment(issue_number, plan_md)
            posted = True
    except Exception as e:
        logger.warning(
            "[delegation_runner] comment post failed project=%s issue=%s err=%s",
            sanitize_log(project_id),
            sanitize_log(issue_number),
            sanitize_log(e),
        )

    # ------------------------------------------------------------------
    # 4. Assign Copilot.
    # ------------------------------------------------------------------
    assigned = False
    # The comment calls above are slow.
    _require_not_paused(spec_dir, question_answers.PausedAfterPlanningError)
    # #2545: the agent of an earlier hand-over may still be working: no second one.
    handed_over = copilot_refusal(spec_dir) is not None
    try:
        # #2557: only an explicit False is a refusal; None means "cannot tell".
        assigned = handed_over or (
            await provider.assign_to_user(issue_number, ["Copilot"]) is not False
        )
    except NotImplementedError:
        logger.warning(
            "[delegation_runner] provider does not support assign_to_user (project=%s)",
            sanitize_log(project_id),
        )
    if not assigned:
        TaskLogWriter(spec_dir, project_id).add_entry(
            spec_id, TaskPhase.PLANNING, "info", _REFUSED
        )
        raise HandOverRefusedError(_REFUSED)

    # ------------------------------------------------------------------
    # 5. Emit status + broadcast event.
    # ------------------------------------------------------------------
    delegated_at = datetime.now(UTC).isoformat()
    if not handed_over:  # record as soon as the assignment returns
        record_hand_over(spec_dir, delegated_at)
    # Here, not in the callers: a resumed task comes back through /start.
    mark_delegated(project_id, spec_id, delegated_at)
    await emit_task_status(task_id, "delegated")
    await broadcast_event(
        "auto_fix:delegated",
        {
            "projectId": project_id,
            "issueNumber": issue_number,
            "specId": spec_id,
            "delegateAgent": "github-copilot",
        },
    )

    return {
        "specId": spec_id,
        "taskId": task_id,
        "status": "delegated",
        "delegatedAt": delegated_at,
        "commentPosted": posted,
        "commentSkippedAsDuplicate": skipped_dup,
        "copilotAssigned": True,
    }


async def _existing_enrichment_comment(provider: Any, issue_number: int) -> int | None:
    """Return the comment ID of any prior AIFactory enrichment comment
    on this issue, or None.

    Reads the thread through the provider protocol's ``fetch_comments``
    (Factory#3771), so it works for every provider rather than only GitHub.
    """
    try:
        comments = await provider.fetch_comments(issue_number)
    except Exception as e:
        logger.debug(
            "[delegation_runner] could not list comments on issue=%s: %s",
            sanitize_log(issue_number),
            sanitize_log(e),
        )
        return None
    for c in comments:
        if ENRICHMENT_MARKER in c.body and c.id.isdigit():
            return int(c.id)
    return None
