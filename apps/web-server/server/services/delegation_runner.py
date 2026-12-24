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
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory_common.logsafe import sanitize_log
from fastapi import HTTPException

from server.services import question_answers, question_pause, task_control
from server.services.question_guards import paused_reason
from server.specpath import spec_dir_for

logger = logging.getLogger(__name__)


# Marker the formatter emits on every enrichment comment. We grep for it to
# detect a prior delegation run on the same issue so we don't double-post.
ENRICHMENT_MARKER = "## ✨ AIFactory enrichment"

# How long to wait for the planner subprocess to write
# implementation_plan.json before giving up and posting whatever we have.
# 5 min covers the 95p planner runtime; longer is rare enough that we
# accept a degraded comment over an indefinite hang.
PLANNER_TIMEOUT_SECONDS = 300


def _require_not_paused(
    spec_dir: Path, error: type[HTTPException] = HTTPException
) -> None:
    """Refuse with 409 while the task waits for a person (#2394)."""
    reason = paused_reason(task_control.read_control(spec_dir))
    # An answer restarts the task before it clears needs_input.
    if reason and not (
        reason == "needs_input" and question_answers.answers_resuming(spec_dir)
    ):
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
    answered delegation is not handed over again (#2400).
    """
    from .auto_fix_service import (  # noqa: PLC0415 - import cycle
        _read_task_metadata,
        delegation_closed,
    )

    flags = _read_task_metadata(spec_dir)
    settings = project.get("settings") or {}
    provider_type = (settings.get("gitProvider") or "github").lower()
    if not flags.get("enableDelegation") or provider_type not in ("github", "gitlab"):
        return None
    if delegation_closed(project_id, spec_dir.name):
        return None
    issue = flags.get("githubIssueNumber")
    if isinstance(issue, str) and issue.isascii() and issue.isdigit():
        return int(issue)
    if isinstance(issue, int) and not isinstance(issue, bool):
        return issue
    logger.warning(
        "[delegation_runner] %s has enableDelegation=true but no "
        "githubIssueNumber; building locally",
        sanitize_log(spec_dir.name),
    )
    return None


def _has_subtasks(spec_dir: Path) -> bool:
    try:
        plan = json.loads((spec_dir / "implementation_plan.json").read_text())
        return any(phase.get("subtasks") for phase in plan.get("phases", []))
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def _park(spec_dir: Path) -> None:
    """Nothing runs here any more (#2399): an active status reads as stuck."""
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


async def run_delegation(
    *,
    project_id: str,
    project_path: Path,
    spec_id: str,
    issue_number: int,
    provider: Any,  # GitProvider — typed loosely to avoid the import dance
) -> dict[str, Any]:
    """Delegate, then leave the task in a status that claims no local process."""
    try:
        return await _delegate(
            project_id=project_id,
            project_path=project_path,
            spec_id=spec_id,
            issue_number=issue_number,
            provider=provider,
        )
    except Exception:
        await park_and_announce(
            f"{project_id}:{spec_id}", spec_dir_for(project_path, spec_id)
        )
        raise
    finally:
        _park(spec_dir_for(project_path, spec_id))


async def _delegate(
    *,
    project_id: str,
    project_path: Path,
    spec_id: str,
    issue_number: int,
    provider: Any,  # GitProvider — typed loosely to avoid the import dance
) -> dict[str, Any]:
    """Execute the Copilot delegation flow for the given spec + issue.

    Returns a dict describing the outcome: ``{"status": "delegated", ...}``
    on success; ``{"status": "delegated", "warning": "..."}`` if a step
    degraded but the flow still completed (e.g. comment failed to post but
    Copilot was assigned).
    """
    from ..services.agent_service import get_agent_service
    from ..websockets.events import broadcast_event, emit_task_status
    from .auto_fix_service import mark_delegated  # noqa: PLC0415 - import cycle
    from .delegation_formatter import render_plan_as_comment

    task_id = f"{project_id}:{spec_id}"
    spec_dir = spec_dir_for(project_path, spec_id)

    # ------------------------------------------------------------------
    # 1. Spawn the planner-only subprocess and AWAIT it (gap #3).
    # ------------------------------------------------------------------
    _require_not_paused(spec_dir)  # before announcing planning
    await emit_task_status(task_id, "planning")
    # An existing plan needs no planner: no run, on either build backend (#2399).
    if not _has_subtasks(spec_dir):
        agent_service = get_agent_service()
        try:
            proc = await agent_service.start_task_execution(
                task_id=task_id,
                project_path=project_path,
                spec_id=spec_id,
                auto_continue=True,
                force=True,
                stop_after_planning=True,
            )
        except ValueError as e:
            # "Already running" → another caller is already planning. Wait for
            # the running process to finish before reading the plan file.
            if "already running" in str(e):
                proc = agent_service.running_tasks.get(task_id)
            else:
                raise

        if proc is not None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=PLANNER_TIMEOUT_SECONDS)
            except TimeoutError:
                logger.warning(
                    "[delegation_runner] planner timed out after %ss task=%s — "
                    "posting comment with whatever was written so far",
                    sanitize_log(PLANNER_TIMEOUT_SECONDS),
                    sanitize_log(task_id),
                )
                # ponytail: process may have exited on its own between the timeout
                # and the kill attempt.
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()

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
    try:
        await provider.assign_to_user(issue_number, ["Copilot"])
        assigned = True
    except NotImplementedError:
        logger.warning(
            "[delegation_runner] provider does not support assign_to_user; "
            "skipping Copilot assignment (project=%s)",
            sanitize_log(project_id),
        )

    # ------------------------------------------------------------------
    # 5. Emit status + broadcast event.
    # ------------------------------------------------------------------
    delegated_at = datetime.now(UTC).isoformat()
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
        "copilotAssigned": assigned,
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
