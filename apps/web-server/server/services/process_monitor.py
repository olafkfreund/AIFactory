"""Subprocess lifecycle monitor for :class:`AgentService` (#649).

This module holds the ~670-line ``_monitor_process`` body that used to live
inline in ``agent_service.py``. It was extracted verbatim (a pure, behaviour-
preserving move) to shrink that god-file; ``AgentService._monitor_process``
now delegates here.

The function is intentionally written as a free function that takes the live
:class:`AgentService` instance as its first argument (``service``). Every
``self.<x>`` reference in the original method is preserved exactly as
``service.<x>`` — no attribute, branch, or ordering was changed — so the
runtime behaviour is identical. The recursive failover/continuation restarts
go back through ``service._monitor_process`` (the thin delegating method),
which routes here again, exactly as before.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from factory_common.logsafe import sanitize_log

from server.background import spawn
from server.services.task_phase import is_qa_incomplete
from server.specpath import spec_dir_for

from . import question_pause, task_control
from .agent_service import (
    HANDOFF_RUN,
    TaskPhase,
    TaskProgress,
    _control_or_none,
    is_failed_build,
    run_stopped,
)
from .question_guards import scan_held
from .task_log_writer import TaskLogWriter
from .tfactory_route import SpecRoutingError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .agent_service import AgentService

logger = logging.getLogger(__name__)


def resolve_created_spec_dir(
    service: AgentService, task_id: str, specs_dir: Path
) -> Path | None:
    """The spec dir that THIS task's spec-creation process authored.

    ``_spec_dirs[task_id]`` is the task's own record, written by
    ``SpecCreationMixin.start_spec_creation`` before the process is spawned and
    handed to the agent as ``--spec-dir``. It is the authoritative answer and is
    read first.

    This used to be "whichever spec directory has the newest mtime", which is
    correct for exactly one task at a time and wrong the moment two run
    together (#1395). Three concurrent tasks in one project all resolved to the
    same spec, built it, and pushed to its branch; two specs were never built
    and all three reported success. An mtime scan cannot be made safe here --
    every task finishing in the same window sees the same newest directory, so
    tightening the ordering only narrows the window.

    The scan is kept, and only as a fallback for a task with no record: a spec
    the agent named itself, where nothing knew the id up front. It is logged at
    warning level because it is a guess, and under concurrency it is the guess
    that produced #1395.
    """
    owned = service._spec_dirs.get(task_id)
    if owned is not None:
        owned = Path(owned)
        if owned.is_dir():
            return owned
        # Recorded but gone: fall through rather than return a dead path, and
        # say so -- a missing spec dir is a different fault from an absent
        # record and should not read as one.
        logger.warning(
            "[AgentService] task %s recorded spec dir %s but it does not exist; "
            "falling back to newest-directory detection",
            sanitize_log(task_id),
            sanitize_log(str(owned)),
        )

    candidates = sorted(
        (d for d in specs_dir.iterdir() if d.is_dir()),
        key=lambda d: d.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        return None
    logger.warning(
        "[AgentService] task %s has no recorded spec dir; guessing the newest "
        "of %d (#1395 -- unreliable if another task is creating a spec now)",
        sanitize_log(task_id),
        len(candidates),
    )
    return candidates[0]


async def _start_next(
    service: AgentService, task_id: str, run: Any, start: Any, /, **kwargs: Any
) -> bool:
    """Start what follows ``run``, unless a Stop ends it (#2523). False: stopped."""
    token = HANDOFF_RUN.set(run)  # the start and a delegation read its mark
    try:
        if not run_stopped():
            await start(**kwargs)
    except Exception:
        if not run_stopped():
            raise
    finally:
        stopped = run_stopped()
        HANDOFF_RUN.reset(token)
        # What comes next is registered: the hand-off is over.
        if not stopped and getattr(service, "_handoffs", {}).get(task_id) is run:
            del service._handoffs[task_id]
    if stopped:
        logger.info(
            "[AgentService] Nothing more started for %s: stopped by user",
            sanitize_log(task_id),
        )
    return not stopped


async def monitor_process(
    service: AgentService,
    task_id: str,
    proc: asyncio.subprocess.Process,
    project_path: Path | None = None,
    spec_id: str | None = None,
    cmd: list[str] | None = None,
    env: dict | None = None,
) -> None:
    """Monitor subprocess and clean up when it finishes.

    Also periodically syncs files from worktree to main spec dir if project_path
    and spec_id are provided. Supports profile failover on early failures when
    cmd and env are provided.
    """
    # stop_task has no cmd: it reads this to know the run's plan is partial (#2555).
    planner_only = "--stop-after-planning" in (cmd or ())
    proc.planner_only = planner_only  # type: ignore[attr-defined]

    def overtaken() -> bool:
        """Stopped, or a newer run holds the id: touch nothing more (#2523)."""
        return (
            getattr(proc, "stopped_by_user", False) is True
            or service.running_tasks.get(task_id, proc) is not proc
        )

    try:
        # Periodic sync loop while process is running. The interval and the
        # auto-continuation cap come from the pydantic-settings boundary (#651);
        # defaults (3.0s / 10 rounds) match the prior hardcoded behaviour.
        sync_interval = service.settings.AGENT_MONITOR_SYNC_INTERVAL
        max_continuation_rounds = service.settings.AGENT_MAX_CONTINUATION_ROUNDS

        rate_limit_forced_restart = False
        return_code: int | None = None

        while True:
            # Check if process has finished
            try:
                return_code = await asyncio.wait_for(proc.wait(), timeout=sync_interval)
                # Process finished
                break
            except TimeoutError:
                # Process still running, sync files
                if project_path and spec_id:
                    await service._sync_worktree_files(project_path, spec_id, task_id)

                    # #260: re-drive a peer review that was requested but
                    # never started — first an inbox nudge to the running
                    # reviewer, then escalation to human_review. Idempotent
                    # within its back-off window; never raises.
                    try:
                        from . import review_redrive_service

                        await asyncio.to_thread(
                            review_redrive_service.check_review_obligation,
                            project_path,
                            spec_id,
                        )
                    except Exception as redrive_exc:  # noqa: BLE001
                        logger.debug(
                            f"[AgentService] review re-drive check skipped: {redrive_exc}"
                        )

                # Fix Bug #3: For spec creation, check if review checkpoint reached while process is running
                if project_path and not spec_id:
                    # Detect if spec_runner created plan_review.html (review checkpoint reached)
                    # Parse spec_id from task_id (format: "project_id:spec_id")
                    detected_spec_id = None
                    if ":" in task_id:
                        _, detected_spec_id = task_id.split(":", 1)

                    if detected_spec_id:
                        detected_spec_dir = spec_dir_for(project_path, detected_spec_id)
                        plan_review_file = detected_spec_dir / "plan_review.html"

                        # Check if plan_review.html exists (indicates review checkpoint reached)
                        if plan_review_file.exists():
                            # Check if we've already emitted PLAN_REVIEW for this task
                            current_phase = service._task_current_phases.get(task_id)
                            if current_phase != TaskPhase.PLAN_REVIEW:
                                logger.info(
                                    "[AgentService] Detected review checkpoint for %s (plan_review.html exists)",
                                    sanitize_log(detected_spec_id),
                                )

                                # Update plan status to human_review
                                written = await service._update_plan_status(
                                    project_path,
                                    detected_spec_id,
                                    "human_review",
                                    task_id,
                                )
                                if overtaken():
                                    break

                                # Emit PLAN_REVIEW phase (maps to "human_review" status) — plan_review always scales to 20%
                                if written:
                                    await service._emit_progress(
                                        TaskProgress(
                                            task_id=task_id,
                                            phase=TaskPhase.PLAN_REVIEW,
                                            message="Spec created - waiting for human approval",
                                            percentage=100,
                                        ),
                                        previous_phase=TaskPhase.SPEC_CREATION,  # Enable status event emission
                                    )
                                if overtaken():
                                    break

                                # Mark phase as emitted
                                service._task_current_phases[task_id] = (
                                    TaskPhase.PLAN_REVIEW
                                )
                                logger.info(
                                    "[AgentService] Emitted PLAN_REVIEW status for %s",
                                    sanitize_log(task_id),
                                )

                # If we detect a rate limit and failover is enabled, don't wait for the process to exit.
                if cmd and env:
                    profile_info = service._task_profiles.get(task_id, {})
                    attempt = profile_info.get("attempt", 1)
                    rate_limit_detected = service._task_rate_limits.get(task_id, False)

                    if (
                        rate_limit_detected
                        and attempt == 1
                        and service._should_retry_with_failover()
                    ):
                        logger.warning(
                            "[AgentService] Rate limit detected for %s while running; terminating process to trigger profile failover",
                            sanitize_log(task_id),
                        )
                        rate_limit_forced_restart = True
                        try:  # bounded: a child may keep the pipes open (#2494)
                            await service._stop_process(proc)
                            return_code = proc.returncode
                        except Exception as stop_exc:  # noqa: BLE001
                            logger.debug(
                                f"[AgentService] stop after rate limit raised (ignored): {stop_exc}"
                            )
                            return_code = 1
                        break

        if return_code is None:
            return_code = 1
        if rate_limit_forced_restart and return_code == 0:
            # Ensure we trigger the retry path.
            return_code = 1

        # Process exited - do final sync
        if project_path and spec_id:
            await service._sync_worktree_files(project_path, spec_id, task_id)

        # A failed or stopped planner's plan must go before anything reuses it (#2555).
        stopped = getattr(proc, "stopped_by_user", False) is True
        failed = return_code != 0 or stopped
        # A newer run's plan is not this run's to discard (#2523).
        newer = service.running_tasks.get(task_id, proc) is not proc
        if failed and planner_only and not newer and project_path and spec_id:
            from .delegation_runner import discard_failed_plan  # noqa: PLC0415

            discard_failed_plan(project_path, spec_id)

        # #2494: a stopped run takes no further step: no model fallback, no
        # profile failover, no next stage. stop_task has done the clean-up.
        if stopped:
            return

        exit_model = service._task_profiles.get(task_id, {}).get("model", "unknown")
        logger.info(
            "[AgentService] [Model: %s] Task %s process exited with code %s",
            sanitize_log(exit_model),
            sanitize_log(task_id),
            sanitize_log(return_code),
        )

        # Early model fallback: if a non-Claude model failed, retry with Sonnet
        # before any other processing (spec detection, plan status, etc.)
        if return_code != 0 and cmd and env:
            _fb_info = service._task_profiles.get(task_id, {})
            _fb_model = _fb_info.get("model", "")
            _fb_attempt = _fb_info.get("attempt", 1)
            _fb_is_non_claude = (
                _fb_model
                and not _fb_model.startswith("claude-")
                and _fb_model not in ("haiku", "sonnet", "opus", "opus-1m")
            )
            logger.info(
                f"[AgentService] Fallback check: model={_fb_model!r}, attempt={_fb_attempt}, is_non_claude={_fb_is_non_claude}, cmd={'yes' if cmd else 'no'}, env={'yes' if env else 'no'}"
            )
            if _fb_is_non_claude and _fb_attempt <= 1:
                new_proc = await service._retry_task_with_fallback_model(
                    task_id, project_path, spec_id, cmd, env, run=proc
                )
                # #2514: stopped while the retry was starting.
                if getattr(proc, "stopped_by_user", False) is True:
                    return
                if new_proc:
                    service._task_rate_limits.pop(task_id, None)
                    service.running_tasks[task_id] = new_proc

                    log_writer = None
                    main_log_writer = None
                    if task_id in service._task_log_writers:
                        log_writer, main_log_writer = service._task_log_writers[task_id]

                    spawn(
                        service._process_output(
                            task_id,
                            new_proc.stdout,
                            is_stderr=False,
                            log_writer=log_writer,
                            spec_id=spec_id,
                        )
                    )
                    spawn(
                        service._process_output(
                            task_id,
                            new_proc.stderr,
                            is_stderr=True,
                            log_writer=log_writer,
                            spec_id=spec_id,
                        )
                    )
                    spawn(
                        service._monitor_process(
                            task_id, new_proc, project_path, spec_id, cmd=cmd, env=None
                        )
                    )
                    logger.info(
                        "[AgentService] Task %s restarted with fallback model (sonnet)",
                        sanitize_log(task_id),
                    )
                    return

        # Special case: Spec creation (project_path provided, spec_id is None)
        # Need to detect the created spec_id and check if it requires review
        # #1932: a failed spec Job must not launch a build from stale spec files.
        if project_path and not spec_id and (proc.pid is not None or return_code == 0):
            logger.info(
                "[AgentService] Spec creation completed, detecting created spec..."
            )
            try:
                specs_dir = project_path / ".aifactory" / "specs"
                if specs_dir.exists():
                    owned_spec_dir = resolve_created_spec_dir(
                        service, task_id, specs_dir
                    )
                    if owned_spec_dir is not None:
                        detected_spec_dir = owned_spec_dir
                        detected_spec_id = detected_spec_dir.name
                        logger.info(
                            f"[AgentService] Detected created spec: {detected_spec_id}"
                        )

                        # Check if this spec requires review
                        review_state_file = detected_spec_dir / "review_state.json"
                        if review_state_file.exists():
                            review_data = json.loads(review_state_file.read_text())
                            if not review_data.get("approved", False):
                                # Spec creation completed, now waiting for review
                                logger.info(
                                    f"[AgentService] Spec {detected_spec_id} requires human review"
                                )

                                # Update plan status to human_review
                                written = await service._update_plan_status(
                                    project_path,
                                    detected_spec_id,
                                    "human_review",
                                    task_id,
                                )

                                if overtaken():
                                    return
                                # Clean up tracking data
                                if task_id in service.running_tasks:
                                    del service.running_tasks[task_id]
                                service._task_sequence_numbers.pop(task_id, None)
                                service._last_emitted_task_update.pop(task_id, None)
                                service._task_start_times.pop(task_id, None)
                                service._task_current_phases.pop(task_id, None)
                                service._release_task_credential(
                                    task_id
                                )  # #670: return pooled credential + pop profile
                                service._task_subtask_states.pop(task_id, None)

                                # Emit PLAN_REVIEW phase (maps to "human_review" status) — plan_review always scales to 20%
                                if written:
                                    await service._emit_progress(
                                        TaskProgress(
                                            task_id=task_id,
                                            phase=TaskPhase.PLAN_REVIEW,
                                            message="Spec created - waiting for human approval",
                                            percentage=100,
                                        ),
                                        previous_phase=TaskPhase.SPEC_CREATION,  # Enable status event emission
                                    )

                                logger.info(
                                    f"[AgentService] Spec {detected_spec_id} transitioned to PLAN_REVIEW phase"
                                )
                                return  # Exit early - not a failure

                        # If we reach here, spec was created but doesn't need review
                        # Auto-start task execution immediately
                        logger.info(
                            f"[AgentService] Spec {detected_spec_id} created successfully (no review required) — auto-starting execution"
                        )

                        # Clean up tracking data from spec creation
                        service._handoffs[task_id] = proc
                        if task_id in service.running_tasks:
                            del service.running_tasks[task_id]
                        service._task_sequence_numbers.pop(task_id, None)
                        service._last_emitted_task_update.pop(task_id, None)
                        service._task_start_times.pop(task_id, None)
                        service._task_current_phases.pop(task_id, None)
                        service._release_task_credential(
                            task_id
                        )  # #670: return pooled credential + pop profile
                        service._task_rate_limits.pop(task_id, None)
                        service._task_subtask_states.pop(task_id, None)
                        # #2495: the delegation and the build both refuse a claimed task.
                        await service.end_spec_claim(task_id)
                        if getattr(proc, "stopped_by_user", False) is True:
                            return

                        # A delegated task is delegated, not built (#2399).
                        from server.project_registry import (  # noqa: PLC0415
                            load_projects,
                        )

                        from .delegation_runner import (  # noqa: PLC0415
                            DelegationImpossibleError,
                            delegation_issue,
                            park_and_announce,
                            park_impossible,
                            run_delegation,
                        )

                        project_id = task_id.split(":", 1)[0]
                        # What this process did was fixed when it started. A
                        # job (no cmd) and --no-build stop after the spec;
                        # anything else has built it already, so never both.
                        stopped = cmd is None or "--no-build" in cmd
                        issue, refused = None, None
                        try:
                            issue = delegation_issue(
                                project_id,
                                load_projects().get(project_id, {}),
                                detected_spec_dir,
                            )
                        except DelegationImpossibleError as exc:  # #2589
                            refused = exc
                        if refused is not None and stopped:
                            await park_impossible(task_id, detected_spec_dir, refused)
                            return
                        if issue is None and refused is None:
                            note = "Not delegated: the task is built here."
                        elif not stopped:
                            note = (
                                "Delegation was turned on after spec creation "
                                "started: the task is built here, not delegated."
                            )
                        elif return_code != 0:
                            note = (
                                "Spec creation failed: not delegated and not "
                                "built. Press Start to retry."
                            )
                        else:
                            note = f"Delegating issue #{issue}: nothing is built here."
                        TaskLogWriter(detected_spec_dir, project_id).add_entry(
                            detected_spec_id, TaskPhase.PLANNING, "info", note
                        )
                        if issue is not None and stopped:
                            if return_code == 0:
                                from .auto_fix_service import (  # noqa: PLC0415
                                    _provider_for,
                                )

                                try:
                                    await _start_next(
                                        service,
                                        task_id,
                                        proc,
                                        run_delegation,
                                        project_id=project_id,
                                        project_path=project_path,
                                        spec_id=detected_spec_id,
                                        issue_number=issue,
                                        provider=_provider_for(project_id),
                                    )
                                    return
                                except Exception:  # Start retries
                                    logger.exception(
                                        "[AgentService] Delegation failed for %s",
                                        sanitize_log(detected_spec_id),
                                    )
                            if getattr(proc, "stopped_by_user", False) is not True:
                                await park_and_announce(task_id, detected_spec_dir)
                            return
                        # Auto-start task execution
                        try:
                            _par, _wrk = service._read_parallel_opts(
                                project_path, detected_spec_id
                            )
                            started = await _start_next(
                                service,
                                task_id,
                                proc,
                                service.start_task_execution,
                                task_id=task_id,
                                project_path=project_path,
                                spec_id=detected_spec_id,
                                auto_continue=True,
                                parallel=_par,
                                workers=_wrk,
                            )
                            if started:
                                logger.info(
                                    "[AgentService] Task execution auto-started "
                                    f"for {detected_spec_id}"
                                )
                        except Exception as exec_err:
                            logger.error(
                                f"[AgentService] Failed to auto-start execution for {detected_spec_id}: {exec_err}"
                            )
                            # Fall back to human_review status so user can start manually
                            await service._update_plan_status(
                                project_path,
                                detected_spec_id,
                                # Refused by routing: nothing ran (#2474).
                                "backlog"
                                if isinstance(exec_err, SpecRoutingError)
                                else "completed",
                                task_id,
                            )
                        return  # Exit early
            except Exception as e:
                logger.warning(f"[AgentService] Failed to detect created spec: {e}")
                # Fall through to normal completion handling

        # Check if task is waiting for review (can exit with code 0 or 1)
        # Code 0: auto_continue mode (web UI) - exits cleanly after saving review state
        # Code 1: CLI mode - exits with error when blocked (legacy behavior)
        if project_path and spec_id:
            spec_dir = spec_dir_for(project_path, spec_id)
            review_state_file = spec_dir / "review_state.json"
            claimed = question_pause.local_pause_claimed(spec_dir)
            needs_input = claimed and question_pause.confirm_local(spec_dir) is not None

            # A content-scan hold exits 0 and may have no review_state.json: park it
            # like a question, never record it as completed (#2447). The reason must
            # not be plan_review: that write removes the plan approval, and this is
            # not a plan pause. A person's stop still wins.
            control = _control_or_none(spec_dir)
            held = (
                getattr(proc, "stopped_by_user", False) is not True
                and control is not None
                and scan_held(spec_dir, control)
            )
            pause = "needs_input" if needs_input else "injection_scan" if held else None

            # If review_state.json exists with approved=false, task is waiting for human review
            if pause or (not claimed and review_state_file.exists()):
                try:
                    review_data = (
                        {} if pause else json.loads(review_state_file.read_text())
                    )
                    if pause or (
                        review_data.get("reason") != "needs_input"
                        and not review_data.get("approved", False)
                    ):
                        # This is NOT a failure - it's waiting for human review!
                        logger.info(
                            "[AgentService] Task %s awaiting human review (not a failure)",
                            sanitize_log(task_id),
                        )

                        # Get actual phase BEFORE cleanup
                        actual_phase = service._get_current_phase(task_id)

                        # Finalize log writers for the phase we were in
                        if task_id in service._task_log_writers:
                            log_writer, main_log_writer = service._task_log_writers[
                                task_id
                            ]
                            if spec_id:
                                log_writer.finalize(spec_id, actual_phase)
                                log_writer.set_phase_status(
                                    spec_id, actual_phase, "completed"
                                )
                                main_log_writer.finalize(spec_id, actual_phase)
                                main_log_writer.set_phase_status(
                                    spec_id, actual_phase, "completed"
                                )
                            del service._task_log_writers[task_id]

                        if pause:
                            try:
                                task_control.write_control(
                                    spec_dir,
                                    status="human_review",
                                    review_reason=pause,
                                    updated_by=f"{pause}_pause",
                                )
                            except task_control.ControlUnreadableError as e:
                                logger.error("%s not recorded: %s", pause, e.detail)
                            else:
                                await service._safe_emit_task_status(
                                    task_id, "human_review", pause
                                )
                                if needs_input and not overtaken():
                                    question_pause.on_question_open(task_id)
                        else:
                            written = await service._update_plan_status(
                                project_path, spec_id, "human_review", task_id
                            )

                        if overtaken():
                            return
                        # Clean up tracking data
                        if task_id in service.running_tasks:
                            del service.running_tasks[task_id]
                        service._task_sequence_numbers.pop(task_id, None)
                        service._last_emitted_task_update.pop(task_id, None)
                        service._task_start_times.pop(task_id, None)
                        service._task_current_phases.pop(task_id, None)
                        service._release_task_credential(
                            task_id
                        )  # #670: return pooled credential + pop profile
                        service._task_subtask_states.pop(task_id, None)
                        service._spec_dirs.pop(task_id, None)

                        if pause:
                            return

                        # Determine emit phase based on what phase the task was actually in
                        # If task was coding/QA, it finished implementation → show 100% progress
                        # If task was still planning, it just finished planning → show 20% progress
                        if actual_phase in (
                            TaskPhase.CODING,
                            TaskPhase.QA_REVIEW,
                            TaskPhase.QA_FIXING,
                            TaskPhase.COMPLETED,
                        ):
                            emit_phase = TaskPhase.COMPLETED
                            emit_message = "Task completed - waiting for human review"
                            emit_overall = 100
                        else:
                            emit_phase = TaskPhase.PLAN_REVIEW
                            emit_message = "Plan created - waiting for human approval"
                            emit_overall = None  # Let scale_progress handle it (20%)

                        if written:
                            await service._emit_progress(
                                TaskProgress(
                                    task_id=task_id,
                                    phase=emit_phase,
                                    message=emit_message,
                                    percentage=100,
                                    overall_progress=emit_overall,
                                ),
                                previous_phase=actual_phase,  # Enable status event emission
                            )

                        logger.info(
                            "[AgentService] Task %s transitioned to %s phase (was %s)",
                            sanitize_log(task_id),
                            sanitize_log(emit_phase.value),
                            sanitize_log(actual_phase.value),
                        )
                        return  # Exit early - not a failure

                except (json.JSONDecodeError, OSError) as e:
                    logger.debug(
                        f"[AgentService] Could not read review_state.json: {e}"
                    )
                    # Fall through to treat as actual failure

        # Check for early failure and attempt profile failover
        if return_code != 0 and project_path and spec_id and cmd and env:
            spec_dir = spec_dir_for(project_path, spec_id)

            # Check if this is an early failure (no logs written)
            is_early = service._is_early_failure(spec_dir, return_code)
            rate_limit_detected = service._task_rate_limits.get(task_id, False)

            # Check if we should retry (settings enabled + first attempt)
            profile_info = service._task_profiles.get(task_id, {})
            attempt = profile_info.get("attempt", 1)
            should_retry = (
                (is_early or rate_limit_detected)
                and attempt == 1  # Only retry once
                and service._should_retry_with_failover()
            )

            if should_retry:
                failed_profile_id = profile_info.get("profileId")
                reason = "rate_limit" if rate_limit_detected else "early_failure"
                logger.info(
                    "[AgentService] %s detected for %s, attempting profile failover",
                    sanitize_log(reason.replace("_", " ")),
                    sanitize_log(task_id),
                )

                # Attempt retry with different profile
                if not failed_profile_id:
                    logger.warning(
                        "[AgentService] No failed profile recorded for %s; cannot failover",
                        sanitize_log(task_id),
                    )
                    new_proc = None
                else:
                    new_proc = await service._retry_task_with_profile(
                        task_id,
                        project_path,
                        spec_id,
                        cmd,
                        env,
                        failed_profile_id,
                        reason,
                        run=proc,
                    )

                # #2514: stopped while the retry was starting.
                if getattr(proc, "stopped_by_user", False) is True:
                    return

                if new_proc:
                    # Clear the flag for the new attempt so it can detect rate limits again.
                    service._task_rate_limits.pop(task_id, None)

                    # Update running task reference
                    service.running_tasks[task_id] = new_proc

                    # Get log writers for output processing
                    log_writer = None
                    main_log_writer = None
                    if task_id in service._task_log_writers:
                        log_writer, main_log_writer = service._task_log_writers[task_id]

                    # Restart output processing for new subprocess
                    spawn(
                        service._process_output(
                            task_id,
                            new_proc.stdout,
                            is_stderr=False,
                            log_writer=log_writer,
                            spec_id=spec_id,
                        )
                    )
                    spawn(
                        service._process_output(
                            task_id,
                            new_proc.stderr,
                            is_stderr=True,
                            log_writer=log_writer,
                            spec_id=spec_id,
                        )
                    )

                    # Restart monitoring for new subprocess (without cmd/env to prevent infinite retry)
                    spawn(
                        service._monitor_process(
                            task_id,
                            new_proc,
                            project_path,
                            spec_id,
                            cmd=cmd,  # Tells what was run
                            env=None,  # Prevent second retry
                        )
                    )

                    logger.info(
                        "[AgentService] Task %s restarted with alternate profile",
                        sanitize_log(task_id),
                    )
                    return  # Exit this monitor instance
                else:
                    logger.warning(
                        "[AgentService] No alternate profile available for task %s, trying model fallback",
                        sanitize_log(task_id),
                    )

        # If stop_task() already handled cleanup, skip duplicate processing
        if getattr(proc, "stopped_by_user", False) is True:
            logger.info(
                "[AgentService] Task %s was stopped by user, skipping _monitor_process cleanup",
                sanitize_log(task_id),
            )
            return

        # Get actual phase BEFORE cleanup (needed for proper status emission)
        actual_phase = service._get_current_phase(task_id)

        # Issue #287: a clean process exit (return_code == 0) does NOT mean
        # the build succeeded. The coder loop exits 0 even when every
        # subtask failed/stuck and no code was produced. Treat a finished
        # build that made zero progress (0 completed + >=1 failed/stuck) as
        # a FAILED build so it lands in human_review + reviewReason
        # "errors" (needs attention) instead of being masked as
        # "completed". Builds with at least one completed subtask keep the
        # genuine success / partial-review path untouched.
        build_succeeded = return_code == 0
        qa_incomplete = False  # #2499: QA did not approve, and the CLI exits 0
        if build_succeeded and spec_id and project_path:
            plan_file = spec_dir_for(project_path, spec_id) / "implementation_plan.json"
            if plan_file.exists():
                try:
                    plan = json.loads(plan_file.read_text())
                    qa_incomplete = is_qa_incomplete(plan)
                    if qa_incomplete:
                        build_succeeded = False
                    if is_failed_build(plan):
                        build_succeeded = False
                        logger.warning(
                            f"[AgentService] Build {sanitize_log(spec_id)} exited cleanly but no "
                            f"subtask completed and at least one failed — marking "
                            f"the build as FAILED (needs attention), not completed."
                        )
                except (json.JSONDecodeError, OSError) as e:
                    logger.warning(
                        "[AgentService] Could not evaluate build success for %s: %s",
                        sanitize_log(spec_id),
                        sanitize_log(e),
                    )

        final_status = "completed" if build_succeeded else "failed"

        # Finalize and clean up log writers
        if task_id in service._task_log_writers:
            log_writer, main_log_writer = service._task_log_writers[task_id]

            # Finalize both log writers - set status on the phase the task was actually in
            if spec_id:
                log_writer.finalize(spec_id, actual_phase)
                log_writer.set_phase_status(spec_id, actual_phase, final_status)
                main_log_writer.finalize(spec_id, actual_phase)
                main_log_writer.set_phase_status(spec_id, actual_phase, final_status)

            del service._task_log_writers[task_id]
            logger.debug(
                f"[AgentService] Finalized task logs for {sanitize_log(task_id)}"
            )

        # Auto-continuation: if process exited successfully but subtasks remain,
        # restart execution instead of marking as completed (max 10 continuation rounds)
        # A planner-only run (delegation) is not a build: restarting it would
        # build here what goes to Copilot, and "completed" would hand off nothing.
        planned_only = return_code == 0 and "--stop-after-planning" in (cmd or ())

        if (
            return_code == 0
            and spec_id
            and project_path
            and cmd
            and env
            and not planned_only
        ):
            plan_file = spec_dir_for(project_path, spec_id) / "implementation_plan.json"
            if plan_file.exists():
                try:
                    plan_data = json.loads(plan_file.read_text())
                    pending_count = 0
                    completed_count = 0
                    total_count = 0
                    for phase in plan_data.get("phases", []):
                        for subtask in phase.get("subtasks", []):
                            total_count += 1
                            st = subtask.get("status", "pending")
                            if st in ("pending", "in_progress"):
                                pending_count += 1
                            elif st == "completed":
                                completed_count += 1

                    # Track continuation rounds to prevent infinite loops
                    continuation_key = f"_continuation_{task_id}"
                    round_num = getattr(service, continuation_key, 0) + 1

                    if pending_count > 0 and round_num <= max_continuation_rounds:
                        setattr(service, continuation_key, round_num)
                        logger.info(
                            "[AgentService] Auto-continuation round %s: %s/%s subtasks done, %s remaining for %s",
                            sanitize_log(round_num),
                            sanitize_log(completed_count),
                            sanitize_log(total_count),
                            sanitize_log(pending_count),
                            sanitize_log(spec_id),
                        )

                        # Clean up current run tracking
                        service._handoffs[task_id] = proc
                        if task_id in service.running_tasks:
                            del service.running_tasks[task_id]
                        service._task_sequence_numbers.pop(task_id, None)
                        service._last_emitted_task_update.pop(task_id, None)
                        service._task_start_times.pop(task_id, None)
                        service._task_current_phases.pop(task_id, None)
                        service._release_task_credential(
                            task_id
                        )  # #670: return pooled credential + pop profile
                        service._task_rate_limits.pop(task_id, None)
                        service._task_subtask_states.pop(task_id, None)
                        if task_id in service._task_log_writers:
                            log_writer, main_log_writer = service._task_log_writers[
                                task_id
                            ]
                            if spec_id:
                                actual_phase_for_logs = service._get_current_phase(
                                    task_id
                                )
                                log_writer.finalize(spec_id, actual_phase_for_logs)
                                main_log_writer.finalize(spec_id, actual_phase_for_logs)
                            del service._task_log_writers[task_id]

                        # Restart execution
                        try:
                            _par, _wrk = service._read_parallel_opts(
                                project_path, spec_id
                            )
                            started = await _start_next(
                                service,
                                task_id,
                                proc,
                                service.start_task_execution,
                                task_id=task_id,
                                project_path=project_path,
                                spec_id=spec_id,
                                auto_continue=True,
                                parallel=_par,
                                workers=_wrk,
                            )
                            if started:
                                logger.info(
                                    "[AgentService] Auto-continuation started for %s (round %s)",
                                    sanitize_log(spec_id),
                                    sanitize_log(round_num),
                                )
                            return  # Exit this monitor — new monitor will take over
                        except Exception as e:
                            logger.error(
                                "[AgentService] Auto-continuation failed for %s: %s",
                                sanitize_log(spec_id),
                                sanitize_log(e),
                            )
                            # Fall through to normal completion
                    elif pending_count > 0 and round_num > max_continuation_rounds:
                        logger.warning(
                            "[AgentService] Auto-continuation limit reached (%s rounds) for %s, %s subtasks still pending",
                            sanitize_log(max_continuation_rounds),
                            sanitize_log(spec_id),
                            sanitize_log(pending_count),
                        )
                    else:
                        # All subtasks done — clean up continuation tracker
                        if hasattr(service, continuation_key):
                            delattr(service, continuation_key)
                        logger.info(
                            "[AgentService] All %s subtasks completed for %s",
                            sanitize_log(total_count),
                            sanitize_log(spec_id),
                        )
                except (json.JSONDecodeError, OSError) as e:
                    logger.warning(
                        f"[AgentService] Could not check subtask status for auto-continuation: {e}"
                    )

        # Update implementation_plan.json status for frontend display.
        # emit_events=False (Issue #14): the subsequent _emit_progress
        # call at lines ~1830/1856 is the SINGLE canonical terminal
        # emission. Letting _update_plan_status also emit produced the
        # 5-event flurry + phase:N/A blip — kept the file write here,
        # moved the WebSocket events to the explicit _emit_progress.
        written = not planned_only  # False: do not broadcast the status
        if planned_only and spec_id and project_path:
            # No terminal event follows, so report the planner's spend here.
            from .completion import emit_usage_snapshot  # noqa: PLC0415

            emit_usage_snapshot(
                spec_dir_for(project_path, spec_id),
                task_id=task_id,
                project_id=task_id.split(":", 1)[0],
                spec_id=spec_id,
                status="backlog",
            )
        if written and spec_id and project_path:
            status = "completed" if build_succeeded else "failed"
            logger.info(
                "[AgentService._monitor_process] About to call _update_plan_status: spec_id=%s, status=%s, task_id=%s, project_path=%s",
                sanitize_log(spec_id),
                sanitize_log(status),
                sanitize_log(task_id),
                sanitize_log(project_path),
            )
            written = await service._update_plan_status(
                project_path, spec_id, status, task_id, emit_events=False
            )
            logger.info(
                "[AgentService._monitor_process] _update_plan_status call completed"
            )

        # Before anything by task id: a Stop may have come during the write (#2523).
        if overtaken():
            return

        # Send email/in-app notifications on task completion or failure
        _notif_user_id = service._task_user_ids.pop(task_id, "")

        # Emit completion/failure progress with previous_phase to trigger status event
        # NOTE: Cleanup is deferred until AFTER these emissions so _emit_progress
        # can still read _spec_dirs (for plan file), _task_sequence_numbers, and _task_start_times
        # Use build_succeeded (not raw return_code): a clean exit with no
        # successful subtask (Issue #287) is emitted as FAILED so the
        # frontend lands in human_review + "errors" (needs attention)
        # rather than human_review + "completed".
        if build_succeeded:
            if written:
                await service._emit_progress(
                    TaskProgress(
                        task_id=task_id,
                        phase=TaskPhase.COMPLETED,
                        message="Task completed successfully",
                        percentage=100,
                        overall_progress=100,
                    ),
                    previous_phase=actual_phase,  # Enable status event emission
                )
            # A refused completion is no success; a run stopped just now sends nothing.
            if _notif_user_id and written and not overtaken():
                try:
                    from .notification_service import notification_service

                    _proj_name = project_path.name if project_path else ""
                    _proj_id = task_id.split(":")[0] if ":" in task_id else ""
                    await notification_service.notify(
                        user_id=_notif_user_id,
                        type="task_complete",
                        title=f"Task completed: {spec_id}",
                        message=f"Task {spec_id} in project {_proj_name} completed successfully.",
                        data={"task_id": task_id, "project_id": _proj_id},
                    )
                except Exception:
                    logger.debug(
                        "Failed to send task completion notification", exc_info=True
                    )
        else:
            if qa_incomplete:
                fail_message = "QA did not approve the build — needs attention"
                logger.warning(
                    "[AgentService] Task %s ended without QA approval (#2499)",
                    sanitize_log(task_id),
                )
            elif return_code == 0:
                fail_message = (
                    "Build finished but no subtask completed — needs attention"
                )
                logger.error(
                    f"[AgentService] Task {sanitize_log(task_id)} exited cleanly but produced no "
                    f"completed subtasks — treating as failed build (#287)"
                )
            else:
                fail_message = f"Task failed with exit code {return_code}"
                logger.error(
                    "[AgentService] Task %s failed with exit code %s",
                    sanitize_log(task_id),
                    sanitize_log(return_code),
                )
            if written:
                await service._emit_progress(
                    TaskProgress(
                        task_id=task_id,
                        phase=TaskPhase.FAILED,
                        message=fail_message,
                        data={"review_reason": "qa_rejected"} if qa_incomplete else {},
                    ),
                    previous_phase=actual_phase,  # Enable status event emission
                )
            # A planner-only exit 0 is not a build, so not a failed one.
            if _notif_user_id and not planned_only and not overtaken():
                try:
                    from .notification_service import notification_service

                    _proj_name = project_path.name if project_path else ""
                    _proj_id = task_id.split(":")[0] if ":" in task_id else ""
                    await notification_service.notify(
                        user_id=_notif_user_id,
                        type="task_failed",
                        title=f"Task failed: {spec_id}",
                        message=f"Task {spec_id} in project {_proj_name} failed: {fail_message}.",
                        data={"task_id": task_id, "project_id": _proj_id},
                    )
                except Exception:
                    logger.debug(
                        "Failed to send task failure notification", exc_info=True
                    )

        # Epic #44 R1 — reap the rmux session if the feature was on.
        # Idempotent + no-op when flag is unset, so safe on every path.
        from ..rmux.integration import reap_if_enabled as _rmux_reap

        _reap_spec_id = task_id.split(":", 1)[1] if ":" in task_id else task_id
        if overtaken():  # the session may be the next run's
            return
        try:
            await _rmux_reap(_reap_spec_id)
        except Exception:
            logger.warning(
                "[AgentService] rmux reap hook raised (ignored); spec_id=%s",
                sanitize_log(_reap_spec_id),
            )

        if overtaken():
            return
        # Clean up tracking data AFTER all emissions are complete
        # This must happen after _emit_progress so it can still read
        # _spec_dirs, _task_sequence_numbers, and _task_start_times
        if task_id in service.running_tasks:
            del service.running_tasks[task_id]
        service._task_sequence_numbers.pop(task_id, None)
        service._last_emitted_task_update.pop(task_id, None)
        service._task_start_times.pop(task_id, None)
        service._task_current_phases.pop(task_id, None)
        service._release_task_credential(
            task_id
        )  # #670: return pooled credential + pop profile
        service._task_rate_limits.pop(task_id, None)
        service._task_subtask_states.pop(task_id, None)
        service._spec_dirs.pop(task_id, None)
    except asyncio.CancelledError:
        # Task was cancelled, cleanup already handled by stop_task
        pass
    except Exception as e:
        # #1771: record the terminal status like a failed exit does, or the
        # board shows in_progress forever. Never let this skip the cleanup.
        written = True
        if spec_id and project_path:
            try:
                written = await service._update_plan_status(
                    project_path, spec_id, "failed", task_id, emit_events=False
                )
            except Exception:
                logger.exception(
                    "[AgentService] could not record terminal status for %s",
                    sanitize_log(task_id),
                )
        if overtaken():
            return
        # Unexpected error, ensure cleanup
        if task_id in service.running_tasks:
            del service.running_tasks[task_id]
        service._task_sequence_numbers.pop(task_id, None)
        service._last_emitted_task_update.pop(task_id, None)
        service._task_start_times.pop(task_id, None)
        service._task_current_phases.pop(task_id, None)
        service._task_user_ids.pop(task_id, None)
        service._release_task_credential(
            task_id
        )  # #670: return pooled credential + pop profile
        service._task_rate_limits.pop(task_id, None)
        service._task_subtask_states.pop(task_id, None)
        service._spec_dirs.pop(task_id, None)
        if written:
            await service._emit_progress(
                TaskProgress(
                    task_id=task_id,
                    phase=TaskPhase.FAILED,
                    message=f"Task monitoring error: {e}",
                )
            )
