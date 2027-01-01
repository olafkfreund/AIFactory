"""Kubejob build backend — KubejobMixin for AgentService (#703 spike).

The RFC-0016 kubejob-backend methods, lifted out of the AgentService god-class
into a mixin so the concern lives in its own file. AgentService inherits this
mixin; the methods still run as bound methods on the AgentService instance (they
call sibling methods/attrs like self._emit_log / self._store via the MRO).

This is the #703 spike to measure the mypy cost of the mixin approach.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from factory_common.logsafe import sanitize_log

from server.project_registry import resolve_project_path
from server.services import (
    branch_delivery,
    question_guards,
    question_pause,
    review_redrive_service,
    task_control,
)
from server.specpath import spec_dir_for

from .build_backend import (
    _TERMINAL_STATES,
    BuildBackendUnavailableError,
    GatedTaskRefusedError,
    backend_config_error,
    inpod_agent_refusal,
    kubejob_enabled,
)
from .build_log_stream import PlanSync
from .copilot_dispatch_service import refuse_while_copilot_works
from .delegation_runner import continue_delegation, drop_delegation, planner_overdue
from .task_log_writer import TaskLogWriter
from .task_phase import TaskPhase
from .tfactory_route import SpecRoutingError, refuse_tfactory_spec
from .worktree_cleanup import cleanup_orphaned_worktrees

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_log = logging.getLogger(__name__)


async def _report_orphaned_worktrees(
    job_id: str, active_job_ids: set[str] | None
) -> list[str]:
    """Deregister stale #1467 worktree registrations that are provably unused.

    An orphaned registration holds the branch lock (create-PR pushes and
    TFactory's git_writer fail on it). #2134: instead of only reporting, drop
    registrations of terminal/deleted tasks that nothing holds; see
    ``worktree_cleanup``. ``active_job_ids`` None means the active set was
    unreadable: fail closed and touch nothing.
    """
    project_id, _, _spec = job_id.partition(":")
    if active_job_ids is None:
        _log.warning(
            "[AgentService] #2134 worktree cleanup skipped after %s: active job "
            "state unreadable",
            sanitize_log(job_id),
        )
        return []
    try:
        return cleanup_orphaned_worktrees(
            resolve_project_path(project_id), project_id, active_job_ids
        )
    except Exception:  # noqa: BLE001 - a diagnostic must never fail a build
        _log.exception(
            "[AgentService] worktree cleanup failed for %s (ignored)",
            sanitize_log(job_id),
        )
        return []


def _pause_confirmed(
    spec_dir: Path,
    project_path: Path,
    spec_id: str,
    reason: str,
    claimed: object = None,
) -> bool:
    """Whether control-plane state requires this pause (#1984).

    The Job's claim is necessary, never sufficient, except that a warning it
    ``claimed`` can add a hold (#2547).
    """
    try:
        if reason == "needs_input":
            return question_pause.confirm_kubejob(spec_dir, spec_id) is not None

        from review.state import (  # noqa: PLC0415
            ReviewState,
            requires_review_before_coding,
        )
        from security.content_scan import (  # noqa: PLC0415
            ScanResult,
            run_scan_gate,
        )
        from solo_mode import is_solo_mode_enabled_for_spec  # noqa: PLC0415

        state = ReviewState.load(spec_dir)
        approved = state.is_approval_valid(spec_dir)
        if reason == "plan_review":
            return (
                requires_review_before_coding(spec_dir)
                and not is_solo_mode_enabled_for_spec(spec_dir)
                and not approved
            )
        if reason == "injection_scan":
            wt = project_path / ".aifactory" / "worktrees" / "builds" / spec_id
            tree = wt if wt.is_dir() else project_path
            verdict = spec_dir / "injection_scan.json"
            old = verdict.read_bytes() if verdict.is_file() else None
            result = run_scan_gate(spec_dir, tree)
            # This tree may differ from the Job's: never clear a warning, nor a
            # verdict nobody can read (#2435).
            if not result.blocks and old is not None:
                verdict.write_bytes(old)

            def released(scan: ScanResult) -> bool:
                return bool(approved and state.releases_scan(scan.digest))

            # The Job's next gate compares the Job's own warning, so show that one
            # (#2547), but only when none is held here: a claim never replaces one.
            job = ScanResult.from_claim(claimed)
            if (
                job is not None
                and not released(job)
                and not (result.blocks and not state.releases_scan(result.digest))
                and not question_guards.scan_held(
                    spec_dir, task_control.read_control(spec_dir)
                )
            ):
                verdict.write_text(job.to_json())
            elif not (result.blocks and not released(result)):
                return False
            # A recorded approval of this warning with a stale review approval
            # would park it with no approve control: drop the record.
            if not question_guards.scan_held(
                spec_dir, task_control.read_control(spec_dir)
            ):
                task_control.clear_plan_approval(spec_dir)
            return True
    except Exception:  # noqa: BLE001
        return False
    return False


async def _kubejob_review_reason(job_id: str) -> tuple[Path, str] | None:
    """``(spec_dir, reason)`` when the Job's pushed plan is a confirmed review PAUSE.

    Else None (#1633, #1984).

    A Job that stops for human review (pre-flight approval, injection scan) exits
    0 like a finished build, but nothing was built. Only an allowlisted
    ``reviewReason`` counts, and the Job's claim is necessary, never sufficient
    (#1984): the control plane recomputes whether the pause is required.
    QA's ``human_review/completed`` and ``qa_issues`` are real completions and
    keep the handoff. Blocking I/O runs in a thread. Never raises.
    """
    try:
        from core import workspace_fetch  # noqa: PLC0415

        project_id, _, spec_id = job_id.partition(":")
        if not spec_id:
            return None
        project_path = resolve_project_path(project_id)
        spec_dir = spec_dir_for(project_path, spec_id)
        await asyncio.to_thread(workspace_fetch.maybe_fetch_plan, spec_dir, spec_id)
        raw = await asyncio.to_thread(
            (spec_dir / "implementation_plan.json").read_text, "utf-8"
        )
        plan = json.loads(raw)
        if (
            isinstance(plan, dict)
            and plan.get("status") == "human_review"
            and plan.get("reviewReason") in question_guards.REVIEW_PAUSE_REASONS
        ):
            reason: str = plan["reviewReason"]
            if await asyncio.to_thread(
                _pause_confirmed,
                spec_dir,
                project_path,
                spec_id,
                reason,
                plan.get("injectionScan"),
            ):
                return spec_dir, reason
            _log.warning(
                "[AgentService] ignoring kubejob review-pause claim (%s) for %s: "
                "control-plane state does not require it (#1984)",
                sanitize_log(reason),
                sanitize_log(job_id),
            )
            return None
    except Exception:  # noqa: BLE001 - unreadable plan: take today's path
        _log.debug(
            "[AgentService] review-pause check failed for %s",
            sanitize_log(job_id),
            exc_info=True,
        )
    return None


def _kubejob_scan_hold(job_id: str) -> tuple[Path, str] | None:
    """``(spec_dir, "injection_scan")`` when the finished Job's task is held.

    A Job whose gate passed can still leave a warning no person approved. Park it
    as an in-server build is parked (#2447), so it can be approved (#2547).
    """
    try:
        project_id, _, spec_id = job_id.partition(":")
        spec_dir = spec_dir_for(resolve_project_path(project_id), spec_id)
        control = task_control.read_control(spec_dir)
        if spec_id and question_guards.scan_held(spec_dir, control):
            return spec_dir, "injection_scan"
    except Exception:  # noqa: BLE001 - unreadable state: take today's path
        _log.warning(
            "[AgentService] scan-hold check failed for %s",
            sanitize_log(job_id),
            exc_info=True,
        )
    return None


def _planning_only_spec_dir(job_id: str) -> Path | None:
    """The spec dir when this Job only planned (#2408), else None."""
    project_id, _, spec_id = job_id.partition(":")
    if not spec_id:
        return None
    try:
        spec_dir = spec_dir_for(resolve_project_path(project_id), spec_id)
        if task_control.read_control(spec_dir).get("planningOnly"):
            return spec_dir
    except Exception:  # noqa: BLE001 - unknown: take today's path
        # shortcut: fails open, a planning Job is then completed; fail closed
        # here if an unreadable control file is ever seen in practice.
        _log.warning(
            "[AgentService] planning-only check failed for %s",
            sanitize_log(job_id),
            exc_info=True,
        )
    return None


def _park_planning_only(spec_dir: Path) -> bool:
    """Cover what the shared park leaves alone after a planning Job (#2408).

    A Job start writes no status and a queued one keeps ``queued``. The shared
    park cannot take those: delegation also calls it while the Job is still
    queued or running. ``in_progress`` stays with the shared park. False when the
    task waits for a person: then nothing is written or announced.
    """
    control = task_control.read_control(spec_dir)
    if control.get("reviewReason"):
        return False
    # ``planning`` is a status taken over from an old plan file.
    if control.get("status") in (None, "queued", "planning"):
        task_control.write_control(spec_dir, status="backlog")
    return True


def _job_spec_dir(job_id: str) -> Path | None:
    project_id, _, spec_id = job_id.partition(":")
    try:
        return spec_dir_for(resolve_project_path(project_id), spec_id)
    except Exception:  # noqa: BLE001 - unknown project: nothing is recorded
        return None


async def _settle_pause(job_id: str, pause: tuple[Path, str]) -> None:
    """Deliver a question's checkpoint before the question is announced (#2666)."""
    spec_dir, reason = pause
    try:
        await asyncio.to_thread(
            branch_delivery.settle_pause,
            resolve_project_path(job_id.partition(":")[0]),
            spec_dir,
            spec_dir.name,
            reason,
        )
    except Exception:  # noqa: BLE001 - the resume tries again, or refuses
        _log.exception("checkpoint delivery failed for %s", sanitize_log(job_id))


@contextlib.contextmanager
def _best_effort(step: str, job_id: str) -> Iterator[None]:
    """Log a failed bookkeeping step and go on to the next one."""
    try:
        yield
    except Exception:  # noqa: BLE001
        _log.exception(
            "[AgentService] planning-only %s failed for %s",
            step,
            sanitize_log(job_id),
        )


async def _finish_build(
    service: KubejobMixin, job_id: str, spec_dir: Path | None, run_id: str
) -> str:
    """A kubejob build reached ``done`` (#852): finish it like a real build.

    Returns how it ended: ``done``, ``paused``, ``planned``, or ``pending`` when
    the loop must come back (#2666). With a ``run_id`` the run is marked finished
    here, after the task's own state is written.

    The reaper's ``_done`` only writes the job-state row. Everything the
    in-pod path does on completion is missing here, so without this a green
    packed build (a) leaks its pooled Claude credential, (b) never drains the
    FIFO queue (a queued build waits for an unrelated event), and (c) never
    emits the completion event or fires the TFactory handoff — leaving
    CFactory blind and the independent verifier un-run (Factory#253 "output
    propagation"). ``job_id`` is ``<project_id>:<spec_id>`` (== task_id).
    Best-effort throughout: a build already marked ``done`` must never be
    undone by a bookkeeping failure here.
    """
    service._release_task_credential(job_id)
    # #2408: read before any await. The row is already ``done``, so a new
    # start can be admitted and rewrite the record while we wait.
    planned = _planning_only_spec_dir(job_id)
    # #1633: a Job that stopped for review exits 0 but built nothing. Record
    # the pause and report its spend; it is not a completion (no handoff,
    # endgame or #1407 marker).
    pause = await _kubejob_review_reason(job_id)
    if pause is None:  # before the planning-only finish: that is held too
        pause = await asyncio.to_thread(_kubejob_scan_hold, job_id)
    if pause is not None:
        # Any pause: nothing is posted, Start retries. Before the pause is
        # recorded, so an answer's new mark is never the one dropped (#2422).
        drop_delegation(job_id)
        await _settle_pause(job_id, pause)
        announce = written = True
        try:
            task_control.write_control(
                pause[0],
                status="human_review",
                review_reason=pause[1],
                updated_by="kubejob_review_pause",
            )
        except task_control.ControlUnreadableError as e:
            _log.error("kubejob review pause not recorded: %s", e.detail)
            announce = written = False  # never saved, so never announced
        except Exception:  # noqa: BLE001
            _log.exception(
                "[AgentService] kubejob review-pause record failed for %s (ignored)",
                sanitize_log(job_id),
            )
            written = False
        # The board must leave running/planning now, not at the next poll.
        if announce:
            await service._safe_emit_task_status(job_id, "human_review", pause[1])
        if announce and pause[1] == "needs_input":
            question_pause.on_question_open(job_id)
        return _close_run(spec_dir, run_id, "paused", written=written)
    if planned is not None:
        await service._finish_planning_only_job(job_id, planned)
        return "planned"
    # The status the COMPLETION decided, not the one we asked for: its
    # evidence gate downgrades "completed" to "failed" when the build wrote
    # nothing, and recording the optimistic value would put "completed" in
    # the plan for a build that function already ruled failed (#1430).
    effective = "completed"
    try:
        effective = await service._emit_kubejob_terminal_completion(job_id)
    except Exception:  # noqa: BLE001
        _log.exception("[AgentService] kubejob completion emit failed for %s", job_id)
        # #2666: an unexpected error is never a completed build.
        effective = "failed"
        if spec_dir and branch_delivery.postpone(spec_dir, run_id):
            effective = "in_progress"
    if effective == "in_progress":  # #2666: settle_builds comes back to it
        return "pending"
    written = True
    try:
        await service._record_kubejob_terminal(job_id, effective)
    except Exception:  # noqa: BLE001
        _log.exception(
            "[AgentService] kubejob terminal-status record failed for %s (ignored)",
            job_id,
        )
        written = False
    return _close_run(spec_dir, run_id, "done", written=written)


def _close_run(spec_dir: Path | None, run_id: str, end: str, *, written: bool) -> str:
    """Mark the run finished, once the task itself shows its end (#2666)."""
    if spec_dir is None:
        return end
    with contextlib.suppress(task_control.ControlUnreadableError):
        shown = task_control.read_control(spec_dir).get("status")
        if written and shown not in ("in_progress", "queued"):
            branch_delivery.finish(spec_dir, run_id)
            return end
    _log.error("the end of %s is not recorded yet", sanitize_log(spec_dir.name))
    branch_delivery.postpone(spec_dir, run_id)
    return "pending"


class KubejobMixin:
    """Kubejob build-backend methods (RFC-0016). Mixed into AgentService."""

    if TYPE_CHECKING:
        # Attributes/methods provided by the concrete host (AgentService);
        # declared here so mypy can resolve the self.* references in a mixin.
        _kubejob_log_streamers: dict[str, Any]
        _active_kubejob_task_ids: set[str]
        _held_credentials: set[str]
        _kubejob_dispatched_this_tick: set[str]
        _task_current_phases: dict[str, Any]
        _task_log_writers: dict[str, Any]
        _handle_output_line: Callable[..., Any]
        _redact_nonce: Callable[[str, str], str]
        _marker_nonce_env: Callable[..., dict[str, str]]
        backend_path: Path
        _store_enabled: bool

        async def fixer_works(self, task_id: str) -> bool:
            raise NotImplementedError

        is_running: Callable[[str], bool]
        _task_profiles: dict[str, Any]
        _drain_queue: Callable[..., Any]
        _emit_log: Callable[..., Any]
        _release_task_credential: Callable[..., Any]
        reap_orphaned_subprocess_rows: Callable[..., Any]
        # Declared for the same reason as its siblings above: a sibling mixin
        # provides it, and every self._update_plan_status call in this file was
        # otherwise an attr-defined error (#1430).
        _update_plan_status: Callable[..., Any]
        _resolve_claude_token_pooled: Callable[..., Any]
        _safe_emit_task_status: Callable[..., Any]
        _spawn_task_execution: Callable[..., Any]
        _store: Callable[..., Any]
        _write_skill_context: Callable[..., Any]

    def _kubejob_backend_enabled(self) -> bool:
        """True when builds run as a k8s Job (RFC-0016 #671 control/exec split).

        Env-gated, default OFF (``AIFACTORY_BUILD_BACKEND=subprocess``). The
        kubejob backend requires the durable store (it reconciles by polling
        Postgres + reaps via worker_ref), so when it is requested WITHOUT a
        DATABASE_URL this returns False and ``_start_build_unit`` refuses the
        launch (#1932) rather than running the agent in-pod.
        """
        from .build_backend import kubejob_enabled

        if not kubejob_enabled():
            return False
        if not self._store_enabled:
            _log.warning(
                "[AgentService] AIFACTORY_BUILD_BACKEND=kubejob requires the "
                "durable job-state store (DATABASE_URL) for reconcile/reap — "
                "it is unset; agent launches are refused."
            )
            return False
        return True

    def _build_backend(self) -> Any:
        """Lazily build + cache the k8s-Job build backend (RFC-0016 #671)."""
        if getattr(self, "_kubejob_build_backend", None) is None:
            from .build_backend import KubeJobBuildBackend

            self._kubejob_build_backend = KubeJobBuildBackend(
                self._store(),
                on_done=self._on_kubejob_build_done,
                on_fail=self._on_kubejob_build_failed,
            )
        return self._kubejob_build_backend

    async def _on_kubejob_build_failed(self, job_id: str, reason: str) -> None:
        """A kubejob build reached ``failed`` (#1430): finish it like a real one.

        The counterpart to :meth:`_on_kubejob_build_done`, and missing for the
        same reason its sibling was (#852): the reaper's ``_fail`` writes only
        the job-state row, which nothing downstream reads. Task status lives in
        the plan, so a failed build kept reporting its last phase -- the cockpit
        showed a LIVE AGENT for a build that had died 50 minutes earlier, the
        dispatching card never left "dispatched", and a re-run would adopt the
        phantom.

        The earlier a build failed, the more certainly it was recorded as still
        running, because an early failure is exactly the one that never wrote a
        plan to update.

        Deliberately NOT the done path: no completion event and no TFactory
        handoff. Nothing was built, so handing off would send the verifier at a
        branch that does not exist. What a failure DOES share with a success is
        the bookkeeping -- release the pooled credential and drain the queue, or
        one dead build strands a credential and blocks the FIFO behind it.

        Best-effort throughout: a build already marked failed must never be
        undone by a bookkeeping failure here.
        """
        self._release_task_credential(job_id)
        try:
            _log.warning("[AgentService] kubejob build %s failed: %s", job_id, reason)
            await self._record_kubejob_terminal(job_id, "failed")
        except Exception:  # noqa: BLE001
            _log.exception(
                "[AgentService] kubejob failure record failed for %s (ignored)",
                job_id,
            )
        await self._drain_queue()
        # Last: the usage fetch is an object-store GET that can stall for minutes,
        # and must not delay the queue drain (#1633).
        await continue_delegation(job_id, await self._active_job_ids(), failed=reason)
        await self._report_kubejob_usage(job_id, "failed")

    async def _record_kubejob_terminal(self, job_id: str, status: str) -> None:
        """Write a terminal status where the task API reads it (#1430).

        Both kubejob outcomes need this and neither had it. The reaper writes a
        job-state row that nothing downstream reads; task status lives in the
        plan. So a build that FAILED kept reporting its last phase, and a build
        that SUCCEEDED did too -- spec 160 finished with all four subtasks
        completed, pushed a branch, handed off to TFactory with a 200, and still
        read ``in_progress / planning`` to the task API and ``dispatched`` to the
        card that requested it.

        The failure case was the visible one (a LIVE AGENT for a dead build), but
        the success case is worse: the sequence cannot advance, so the card never
        moves to its next stage even though the work is done.
        """
        project_id, _, spec_id = job_id.partition(":")
        if not spec_id:
            return
        project_path = resolve_project_path(project_id)
        _log.info("[AgentService] recording terminal status %s for %s", status, job_id)
        await self._update_plan_status(project_path, spec_id, status, job_id)

    async def _report_kubejob_usage(
        self, job_id: str, status: str, *, always: bool = False
    ) -> None:
        """Report the spend of a build that ends without a normal completion (#1633).

        Sends a usage snapshot only when fetching the Job's pushed usage wrote NEW,
        higher spend locally; otherwise the terminal event already carried it (or
        there is nothing to report), and CFactory dedupes by event id, not status.
        ``always`` is for a run with no terminal event at all (#2408).
        Best-effort: never raises.
        """
        try:
            from core import workspace_fetch  # noqa: PLC0415

            from . import completion  # noqa: PLC0415

            project_id, _, spec_id = job_id.partition(":")
            if not spec_id:
                return
            spec_dir = spec_dir_for(resolve_project_path(project_id), spec_id)
            fetched = await asyncio.to_thread(
                workspace_fetch.maybe_fetch_usage, spec_dir, spec_id
            )
            if fetched or always:
                completion.emit_usage_snapshot(
                    spec_dir,
                    task_id=job_id,
                    project_id=project_id,
                    spec_id=spec_id,
                    status=status,
                )
        except Exception:  # noqa: BLE001 - usage reporting must never block bookkeeping
            _log.debug(
                "[AgentService] kubejob usage report failed for %s",
                sanitize_log(job_id),
                exc_info=True,
            )

    async def _on_kubejob_build_done(self, job_id: str, ended: str = "") -> None:
        """Finish a build once at a time, and record that it is finished (#2666).

        ``ended`` is the run of the Job that ended; a newer run is left alone.
        """
        spec_dir = _job_spec_dir(job_id)
        run_id = branch_delivery.current_run(spec_dir) if spec_dir else ""
        if ended and run_id not in ("", ended):
            return
        if not spec_dir or not run_id:  # nothing recorded: as before
            end = await _finish_build(self, job_id, None, "")
        else:
            with branch_delivery.claim(spec_dir) as mine:
                # Asked again under the lock: another server may have finished it.
                if (
                    not mine
                    or branch_delivery.is_finished(spec_dir)
                    or branch_delivery.current_run(spec_dir) != run_id
                ):
                    return
                end = await _finish_build(self, job_id, spec_dir, run_id)
        # After the lock: the queue may start this very task again.
        if end == "planned":
            return
        if end != "pending":
            await _report_orphaned_worktrees(job_id, await self._active_job_ids())
        await self._drain_queue()
        if end == "paused":
            await self._report_kubejob_usage(job_id, "human_review")
        elif end == "done":
            await continue_delegation(job_id, await self._active_job_ids())

    async def settle_builds(self) -> None:
        """Finish builds whose push is not settled, or that a restart cut off (#2666)."""
        from server.project_registry import load_projects  # noqa: PLC0415

        active = await self._active_job_ids()
        if active is None:
            return
        for project_id, data in load_projects().items():
            specs = Path(data.get("path", "")) / ".aifactory" / "specs"
            for record in sorted(specs.glob(f"*/{branch_delivery.RECORD}")):
                job_id = f"{project_id}:{record.parent.name}"
                if job_id not in active and branch_delivery.due(record.parent):
                    await self._on_kubejob_build_done(job_id)

    async def _finish_planning_only_job(self, job_id: str, spec_dir: Path) -> None:
        """A planning-only Job is not a build (#2408): no completion, no handoff.

        Same outcome as the in-pod planner run in ``process_monitor`` (#2399):
        neither completed nor failed, parked, usage reported.
        """
        from core import workspace_fetch  # noqa: PLC0415

        from .delegation_runner import park_and_announce  # noqa: PLC0415

        project_id, _, spec_id = job_id.partition(":")
        # A new start may have been admitted meanwhile; the task is its own.
        if job_id not in (await self._active_job_ids() or ()):
            with _best_effort("parking", job_id):
                if _park_planning_only(spec_dir):
                    await park_and_announce(job_id, spec_dir)
            with _best_effort("phase status", job_id):
                # The Job's own task log is not fetched over the one opened at dispatch.
                TaskLogWriter(spec_dir, project_id).set_phase_status(
                    spec_id, TaskPhase.PLANNING, "completed"
                )
        with _best_effort("memory fetch", job_id):
            # No completion runs, so fetch the planner's memory here, before a
            # later build's push replaces it. The review-pause check already
            # fetched the plan.
            await asyncio.to_thread(
                workspace_fetch.maybe_fetch_memory, spec_dir, spec_id
            )
        await _report_orphaned_worktrees(job_id, await self._active_job_ids())
        await self._drain_queue()
        await continue_delegation(job_id, await self._active_job_ids())
        await self._report_kubejob_usage(job_id, "backlog", always=True)

    async def _active_job_ids(self) -> set[str] | None:
        """Job ids running or queued (#2134), or None when state is unreadable."""
        try:
            store = self._store()
            return {
                *getattr(self, "running_tasks", {}),
                *await store.get_running_job_ids(),
                *await store.get_queued_job_ids(),
            }
        except Exception:  # noqa: BLE001 - fail closed: caller skips cleanup
            return None

    async def _emit_kubejob_terminal_completion(self, job_id: str) -> str:
        """Emit the RFC-0001 completion event + side-effects for a done kubejob.

        Reuses the in-pod completion path (``run_terminal_completion``) so the
        kubejob and subprocess backends finish identically (RFC-0016 parity):
        it fetches the plan/usage/task_logs the Job pushed to object storage
        (#852 — the control plane's own copies are the pre-dispatch originals),
        emits the completion event, and — when the task opted in
        (``auto_handover_tfactory``) — hands off to TFactory. ``is_completed`` is
        True: a Job that exited 0 with a pushed branch IS a finished autonomous
        build (RFC-0008). The board still surfaces it for human review via the
        durable ``done`` overlay; the PR endgame stays off unless enabled.
        """
        from server.project_registry import resolve_project_path

        from .completion_orchestration import run_terminal_completion

        project_id, _, spec_id = job_id.partition(":")
        if not spec_id:
            return "completed"
        project_path = resolve_project_path(project_id)
        spec_dir = spec_dir_for(project_path, spec_id)
        try:
            backend_path: Path | None = self.backend_path
        except Exception:  # noqa: BLE001
            backend_path = None
        return await run_terminal_completion(
            spec_dir=spec_dir,
            project_path=project_path,
            spec_id=spec_id,
            task_id=job_id,
            backend_path=backend_path,
            is_terminal=True,
            is_completed=True,
            terminal_status="completed",
            logger=_log,
        )

    async def _dispatch_build_job(
        self,
        *,
        task_id: str,
        project_path: Path,
        spec_id: str,
        correlation_key: str | None,
        stop_after_planning: bool = False,
        parallel: bool | None = None,
        workers: int | None = None,
        force: bool = False,
        base_branch: str | None = None,
        mode: str | None = None,
    ) -> None:
        """Dispatch a k8s Job that runs run.py for this build (RFC-0016 #671).

        The durable slot is already reserved (the row is ``running`` with
        ``worker_ref={kind:subprocess}``); the backend overwrites worker_ref
        with the k8s-job reference so the reconcile-by-poll + reaper loops can
        find the Job. The Job flips the row to its terminal state when it
        finishes — we do not block on it. Surfaces the coding status so the
        cockpit shows the build moving even though no in-pod process exists.

        #671 OAuth-env defect: a dispatched Job is a fresh pod that inherits none
        of the control-plane env, so we resolve the build's credential from the
        SAME token pool the in-pod path uses (#670) — concurrent Jobs draw
        DISTINCT tokens — and hand it to the backend, which injects it (plus the
        provider/runtime SDK env) into the Job container env (never argv). Without
        it run.py started but died ``No OAuth token found``. The pooled credential
        is released when the Job reaches a terminal state (reconcile / reap /
        stop), mirroring the subprocess path's _release_task_credential.

        #914: ``parallel``/``workers`` are forwarded to the backend so they reach
        the Job's run.py argv as ``--parallel [--workers N]``. They used to stop
        one frame up — ``_start_build_unit`` accepted them and never passed them
        on — so the #376 wave harness was inert on the kubejob path, which #671
        made the LIVE DEFAULT: intake labels, the portal setting and
        PFactory-planned contracts all resolved ``parallel`` correctly and then
        built serial anyway.

        #916: ``force`` is forwarded for the same reason, and it stopped at the
        same frame. The manifest hardcoded ``--force`` regardless, so the flag
        described the caller's intent on the subprocess path and nothing at all
        on this one.

        #916 (remainder): ``base_branch`` and ``mode`` stopped at the same frame
        too — a quick-mode task ran the full QA pipeline in the Job and a
        base-branch override was silently ignored (run.py auto-detected the
        default). Both now reach the Job argv/env via the manifest builder. The
        skill context (selectedSkills -> skill_context.md) is materialized into
        the authored spec dir HERE, before dispatch, exactly as the subprocess
        path does in ``_spawn_task_execution`` — the backend's worktree
        population copies the whole spec dir into the Job's ``/work``, so the
        file travels with it.
        """
        # #916: selectedSkills were never materialized for kubejob builds — the
        # in-pod path writes skill_context.md before spawning; do the same before
        # the worktree is populated so the Job's spec dir carries it.
        self._write_skill_context(spec_dir_for(project_path, spec_id))
        # Pooled credential checkout (#670) — distinct token per concurrent Job.
        token, profile_id, profile_name = self._resolve_claude_token_pooled(task_id)
        if token:
            self._task_profiles[task_id] = {
                "profileId": profile_id,
                "profileName": profile_name,
                "attempt": 1,
            }
            _log.info(
                "[AgentService] kubejob build %s using Claude profile %s (%s)",
                sanitize_log(task_id),
                sanitize_log(profile_name),
                sanitize_log(profile_id),
            )
        else:
            _log.warning(
                "[AgentService] no Claude OAuth token available for kubejob "
                "build %s — run.py will fail with 'No OAuth token found'",
                sanitize_log(task_id),
            )
        try:
            await self._build_backend().dispatch(
                task_id=task_id,
                project_path=project_path,
                spec_id=spec_id,
                correlation_key=correlation_key,
                oauth_token=token,
                stop_after_planning=stop_after_planning,
                parallel=parallel,
                workers=workers,
                force=force,
                base_branch=base_branch,
                mode=mode,
                marker_nonce=self._marker_nonce_env(task_id)["AIFACTORY_MARKER_NONCE"],
            )
        except BaseException:
            # A dispatch raise does not prove no Job exists; wait for its 404.
            self._held_credentials.add(task_id)
            raise
        # #1662: the build is live from here, not from the next reconcile
        # tick (≤15s later). Without this, is_running() said False for that
        # window and recovery reset a live Job despite the #1619 guard.
        # After the except block on purpose: a failed dispatch never marks.
        self._active_kubejob_task_ids.add(task_id)
        # #1714: this Job now owns the credential; an earlier hold must not free it.
        self._held_credentials.discard(task_id)
        self._kubejob_dispatched_this_tick.add(task_id)
        # RFC-0017 #680: feed the cockpit log stream + rmux Live Console from the
        # Job pod's logs, exactly as the in-pod subprocess path does — the
        # prerequisite to making kubejob the default. Best-effort: any failure
        # here never affects dispatch or reconcile.
        await self._start_kubejob_log_stream(
            task_id=task_id, project_path=project_path, spec_id=spec_id
        )
        try:
            await self._safe_emit_task_status(task_id, "in_progress")
        except Exception:  # noqa: BLE001 - status emit must not break dispatch
            _log.debug(
                "[AgentService] coding status emit raised after Job dispatch (ignored)",
                exc_info=True,
            )

    async def _start_build_unit(
        self,
        *,
        task_id: str,
        project_path: Path,
        spec_id: str,
        correlation_key: str | None = None,
        auto_continue: bool = True,
        base_branch: str | None = None,
        mode: str | None = "full",
        force: bool = False,
        user_id: str = "",
        stop_after_planning: bool = False,
        parallel: bool | None = None,
        workers: int | None = None,
    ) -> Any:
        """Single backend-selection point for launching a build (RFC-0016 #671).

        kubejob → dispatch a k8s Job (returns None; the Job owns execution +
        reports its own terminal state). Else → the in-pod subprocess (returns
        the Process). EVERY build-launch path must route through here —
        ``start_task_execution`` AND the queue-drain paths — so a flipped backend
        (``AIFACTORY_BUILD_BACKEND=kubejob``) takes effect no matter how the build
        was promoted. The drain paths previously called ``_spawn_task_execution``
        directly, so a queued/drained build silently ran in-pod even with the
        flip on (the flip was a no-op for everything that went through admission).

        An unrunnable backend config refuses the launch (#1932) instead of
        falling back to the in-pod subprocess.
        """
        spec_dir = spec_dir_for(project_path, spec_id)
        if question_guards.approval_blocked(spec_dir):
            raise GatedTaskRefusedError(question_guards.APPROVAL_PENDING)
        if branch_delivery.unfinished(spec_dir):  # #2666: a drain, or a late race
            raise GatedTaskRefusedError(branch_delivery.STILL_DELIVERING)
        try:  # the drains come here without passing start_task_execution (#2474)
            refuse_tfactory_spec(spec_dir)
            # #2533: again, admitted: a hand-over may have ended meanwhile.
            refuse_while_copilot_works(spec_dir)
        except SpecRoutingError:
            # A drain drops the build: the card must not keep reading "queued".
            with _best_effort("unqueue", task_id):
                if task_control.read_control(spec_dir).get("status") == "queued":
                    task_control.write_control(spec_dir, status="backlog")
                    await self._safe_emit_task_status(task_id, "backlog")
            raise
        if problem := backend_config_error(self._store_enabled):
            raise BuildBackendUnavailableError(f"Builds refused: {problem}")
        if self._kubejob_backend_enabled():
            with branch_delivery.claim(spec_dir) as mine:
                # #2666: asked again under the lock that the last run's end holds.
                if not mine or branch_delivery.unfinished(spec_dir):
                    raise GatedTaskRefusedError(branch_delivery.STILL_DELIVERING)
                # #2408: read again when the Job ends.
                task_control.record_planning_only(
                    spec_dir_for(project_path, spec_id), stop_after_planning
                )
                await self._dispatch_build_job(
                    task_id=task_id,
                    project_path=project_path,
                    spec_id=spec_id,
                    correlation_key=correlation_key,
                    stop_after_planning=stop_after_planning,
                    parallel=parallel,
                    workers=workers,
                    force=force,
                    base_branch=base_branch,
                    mode=mode,
                )
            if stop_after_planning:  # dispatched: the planner's time limit starts
                with _best_effort("planner clock", task_id):
                    task_control.start_planner_clock(
                        spec_dir_for(project_path, spec_id)
                    )
            return None
        if problem := inpod_agent_refusal():
            raise BuildBackendUnavailableError(f"Builds refused: {problem}")
        # The task list reads it for this backend's finished row too.
        task_control.record_planning_only(
            spec_dir_for(project_path, spec_id), stop_after_planning
        )
        # #1705: claim before spawn so a crash between them leaves this pod's row;
        # a claim error is a spawn failure and callers free the slot.
        if getattr(self, "_store_enabled", False):
            await self._store().mark_running(task_id)
        return await self._spawn_task_execution(
            task_id=task_id,
            project_path=project_path,
            spec_id=spec_id,
            auto_continue=auto_continue,
            base_branch=base_branch,
            mode=mode,
            force=force,
            user_id=user_id,
            stop_after_planning=stop_after_planning,
            parallel=parallel,
            workers=workers,
        )

    async def _start_kubejob_log_stream(
        self, *, task_id: str, project_path: Path, spec_id: str
    ) -> None:
        """Start Job-native log streaming for a dispatched build (#680).

        Creates the passive rmux session (so the Live Console pane FIFO exists
        for viewers, mirroring the in-pod path's ``create_if_enabled``) and
        spawns a background task that follows the build Job's pod logs into the
        cockpit log sink + the rmux feed. The Job ref (namespace/job_name) is
        read from the durable worker_ref the backend just wrote. Wholly
        best-effort — never raises, never blocks dispatch.
        """
        # #1110: the Job's stdout carries the same __EXEC_PHASE__ markers the in-pod
        # subprocess emits, and the control plane was throwing all of it at the
        # log pane without reading it. `_spawn_task_execution` is the ONLY place
        # that builds a TaskLogWriter, and the kubejob backend does not go
        # through it — so `task_logs.json` never appeared beside the spec, and
        # `get_execution_progress` (which reads exactly that file) returned None
        # for the whole build. The Job writes its own copy inside its /work
        # emptyDir and pushes it back at the END, which is why every phase
        # arrived in one step at completion.
        #
        # Write to the MAIN spec dir, not the worktree one the in-pod path uses:
        # the Job's worktree is inside the Job, and nothing syncs it here.
        log_writer = self._kubejob_log_writer(project_path, spec_id, task_id)

        ref = await self._kubejob_worker_ref(task_id)
        if ref is None:
            return
        namespace, job_name = ref

        # Passive rmux session so the WS bridge has a pane FIFO to stream from.
        try:
            from ..rmux.integration import create_if_enabled as _rmux_create

            project_id = task_id.split(":", 1)[0] if ":" in task_id else None
            await _rmux_create(spec_id, project_path, "", project_id=project_id)
        except Exception:  # noqa: BLE001 - rmux session is optional; degrade
            _log.debug(
                "[AgentService] rmux create for kubejob build raised (ignored); "
                "spec_id=%s",
                sanitize_log(spec_id),
                exc_info=True,
            )

        from .build_log_stream import KubeJobLogStreamer

        async def _cockpit_sink(line: str) -> None:
            await self._handle_output_line(
                task_id,
                line,
                current_phase=self._task_current_phases.get(
                    task_id, TaskPhase.PLANNING
                ),
                log_writer=log_writer,
                spec_id=spec_id,
            )

        raw_feed = self._kubejob_rmux_feed()

        def _redacting_feed(spec: str, data: bytes) -> None:
            # #1929: mask the marker nonce, as the in-pod tee does; the pane is shared.
            shown = self._redact_nonce(task_id, data.decode("utf-8", errors="replace"))
            raw_feed(spec, shown.encode())

        rmux_feed = _redacting_feed if raw_feed is not None else None

        streamer = KubeJobLogStreamer(
            log_sink=_cockpit_sink,
            rmux_feed=rmux_feed,
            # #1228: the same gap #1110 closed for phase progress, for the file
            # that carries per-subtask state. The Job advances subtask
            # status/started_at in the plan inside its /work emptyDir; the
            # control plane pulled that copy only at completion, so CFactory's
            # execution DAG showed every node waiting for the whole build.
            # Pull it on the stream's own clock instead — the push and the pull
            # both already exist, they were just each called once.
            plan_sync=self._kubejob_plan_sync(project_path, spec_id),
        )

        async def _run_stream() -> None:
            try:
                await streamer.stream(
                    namespace=namespace,
                    job_name=job_name,
                    spec_id=spec_id,
                    # #1619: without this the pump stopped on the FIRST
                    # end-of-stream, which for a build pod arrives while its
                    # init containers are still running — so nothing was
                    # followed for the rest of the build. The authority on "is
                    # this Job alive" is the reconcile loop's own set,
                    # refreshed every 15s from the job-state rows.
                    job_active=self._kubejob_still_active(task_id),
                )
            finally:
                self._kubejob_log_streamers.pop(task_id, None)

        self._cancel_kubejob_log_stream(task_id)
        self._kubejob_log_streamers[task_id] = asyncio.create_task(
            _run_stream(), name=f"kubejob-log-stream-{task_id}"
        )

    def _kubejob_log_writer(
        self, project_path: Path, spec_id: str, task_id: str
    ) -> TaskLogWriter | None:
        """Open ``task_logs.json`` beside the spec for a dispatched Job (#1110).

        Seeds the planning phase immediately, exactly as the in-pod path does at
        spawn, so ``GET /api/tasks/{id}`` reports a phase from the moment the
        Job is dispatched rather than ``executionProgress: null`` until the very
        end. Best-effort: progress reporting must never fail a dispatch.
        """
        try:
            spec_dir = spec_dir_for(project_path, spec_id)
            spec_dir.mkdir(parents=True, exist_ok=True)
            project_id = task_id.split(":", 1)[0] if ":" in task_id else None
            writer = TaskLogWriter(spec_dir, project_id)
            writer.set_phase_status(spec_id, TaskPhase.PLANNING, "active")
        except Exception:  # noqa: BLE001 - reporting must not break the build
            _log.warning(
                "[AgentService] could not open task_logs.json for %s; the build "
                "will run but report no live progress",
                sanitize_log(task_id),
                exc_info=True,
            )
            return None
        self._task_current_phases.setdefault(task_id, TaskPhase.PLANNING)
        self._task_log_writers[task_id] = (writer, writer)
        return writer

    @staticmethod
    def _kubejob_plan_sync(project_path: Path, spec_id: str) -> PlanSync | None:
        """Return the throttled plan pull for this build's log stream (#1228).

        ``None`` off the packed path — ``maybe_fetch_plan`` is a no-op there
        (``/work`` is the co-mounted data PVC, so the Job writes the control
        plane's own copy in place and there is nothing to pull), and returning
        None keeps the streamer from paying for a call that can never do
        anything.
        """
        # Read the env var NAME from workspace_fetch rather than spelling it
        # here, so the packed-path test cannot drift away from the one the pull
        # itself applies.
        from core.workspace_fetch import (  # noqa: PLC0415
            WORKSPACE_URI_ENV,
            maybe_fetch_plan,
        )

        if not os.environ.get(WORKSPACE_URI_ENV, "").strip():
            return None

        spec_dir = spec_dir_for(project_path, spec_id)
        return lambda: maybe_fetch_plan(spec_dir, spec_id)

    async def _kubejob_worker_ref(self, task_id: str) -> tuple[str, str] | None:
        """Read (namespace, job_name) from the build's durable worker_ref (#680).

        Returns None when the row/ref is missing or not a k8s-job — Job-native
        log streaming is simply skipped (the build is unaffected).
        """
        try:
            state = await self._store().get_state(task_id)
        except Exception:  # noqa: BLE001 - store read failure → skip streaming
            _log.debug(
                "[AgentService] worker_ref read failed for %s (no log stream)",
                sanitize_log(task_id),
                exc_info=True,
            )
            return None
        if not state:
            return None
        ref = state.get("worker_ref") or {}
        if ref.get("kind") != "k8s-job":
            return None
        namespace = ref.get("namespace")
        job_name = ref.get("job_name")
        if not namespace or not job_name:
            return None
        return str(namespace), str(job_name)

    @staticmethod
    def _kubejob_rmux_feed() -> Any:
        """Return the rmux feed callable, or None when rmux is off (#680)."""
        try:
            from ..rmux.integration import feed_if_enabled as _feed
            from ..rmux.integration import is_enabled as _on

            return _feed if _on() else None
        except Exception:  # noqa: BLE001 - rmux integration optional
            return None

    def _kubejob_still_active(self, task_id: str) -> Callable[[], Any]:
        """A liveness check for ``KubeJobLogStreamer`` (#1619, #1670).

        Answers exactly what ``is_running`` answers for a kubejob id:
        membership in ``self._active_kubejob_task_ids``, the set dispatch
        marks and each reconcile tick replaces.

        Read the attribute on every call; never capture the set. The tick
        rebinds it to a new object (``live | _kubejob_dispatched_this_tick``),
        so a captured set would keep saying True for the rest of the build.

        An id dispatch never marked is not active. There is no time-based
        grace; ``_MAX_EMPTY_REATTACHES`` stops a dead stream either way.
        """

        async def _active() -> bool:
            return task_id in self._active_kubejob_task_ids

        return _active

    def _cancel_kubejob_log_stream(self, task_id: str) -> None:
        """Cancel + drop a build's Job-native log streamer if present (#680)."""
        streamer = self._kubejob_log_streamers.pop(task_id, None)
        if streamer is not None and not streamer.done():
            streamer.cancel()

    async def _reap_kubejob_console(self, task_id: str) -> None:
        """Reap the passive rmux pane created for a kubejob build (#680).

        ``spec_id`` is the suffix of the composite ``task_id``. No-op + never
        raises when rmux is off or no session exists.
        """
        spec_id = task_id.split(":", 1)[1] if ":" in task_id else task_id
        try:
            from ..rmux.integration import reap_if_enabled as _rmux_reap

            await _rmux_reap(spec_id)
        except Exception:  # noqa: BLE001 - console reap is best-effort
            _log.debug(
                "[AgentService] rmux reap for kubejob build raised (ignored); "
                "spec_id=%s",
                sanitize_log(spec_id),
                exc_info=True,
            )

    async def reconcile_kubejob_builds(self) -> dict[str, str]:
        """Reconcile k8s-Job builds from durable state (RFC-0016 #671).

        The conventions' reconcile-by-poll: for each ``running`` k8s-job row,
        observe whether the Job wrote a terminal lifecycle_state and, if so,
        drain any freed slot. A missed completion event therefore never strands
        a build. Returns ``{job_id: terminal_state}`` for builds that reached a
        terminal state this pass. No-op unless the kubejob backend is enabled.
        """
        out: dict[str, str] = {}
        if not self._kubejob_backend_enabled():
            return out
        # #1662: reset BEFORE the first await. Single-threaded asyncio
        # means every id added from here on was dispatched after this
        # tick's store read began — exactly the rows it may have missed.
        self._kubejob_dispatched_this_tick = set()
        try:
            rows = await self._store().get_active_kubejobs()
        except Exception:  # noqa: BLE001 - reconcile must never crash the loop
            _log.exception("[AgentService] kubejob reconcile: store read failed")
            return out
        backend = self._build_backend()
        live: set[str] = set()
        for row in rows:
            job_id = row["job_id"]
            try:
                terminal = await backend.reconcile_by_poll(job_id)
            except Exception:  # noqa: BLE001
                _log.exception("[AgentService] kubejob reconcile failed for %s", job_id)
                # #1693: unknown this tick → keep last tick's answer.
                if job_id in self._active_kubejob_task_ids:
                    live.add(job_id)
                continue
            if terminal is not None:
                out[job_id] = terminal
                # RFC-0017 #680: the Job is terminal → its pod log stream is
                # ending; cancel the streamer + reap the rmux pane so we don't
                # leak the background task or the console FIFO.
                self._cancel_kubejob_log_stream(job_id)
                await self._reap_kubejob_console(job_id)
                # #671 OAuth-env: return the pooled credential checked out at
                # dispatch now that the Job is done (mirrors the subprocess path).
                self._release_task_credential(job_id)
            else:
                live.add(job_id)  # #1619: still running → is_running() says so
                # #1249: still running → this IS the tick that used to be the
                # ONLY route into check_review_obligation (monitor_process's
                # subprocess-tied loop), which never runs for a kubejob build.
                # A peer review requested but never started stayed stuck
                # forever with nothing to log, because the failure mode is
                # silence. Every active kubejob row passes through here, so
                # this is the one place that fixes it for both the direct
                # and queue-drained paths.
                await self._redrive_kubejob_review(job_id)
        # #1619: replace the live set wholesale from THIS tick's rows, never
        # mutate it incrementally. A set that is only added to drifts into
        # claiming dead builds are alive, and `is_running` saying "running"
        # about a finished build strands it and blocks /start. Only reached
        # when the poll above succeeded: an early return leaves the previous
        # tick's answer standing rather than reporting every build dead
        # because the store hiccuped.
        # #1662: keep builds dispatched while this tick was reading;
        # bounded to one tick because the next tick resets the set.
        self._active_kubejob_task_ids = live | self._kubejob_dispatched_this_tick
        if out:
            # Builds finished → fill freed slots from the FIFO queue.
            await self._drain_queue()
        return out

    async def _redrive_kubejob_review(self, job_id: str) -> None:
        """Re-drive a stuck peer review for a still-running kubejob build (#1249).

        ``check_review_obligation`` early-outs unless the MAIN spec dir has a
        ``qa_review_cycle.json`` — but the running build writes that file into
        its WORKTREE spec dir, and nothing copies it to main under kubejob (the
        generic worktree-sync loop that used to do that never runs here
        either). ``check_review_obligation`` now syncs that one file itself
        before checking, so calling it here is enough — no new sync loop.
        Best-effort throughout: a redrive failure must never affect reconcile.
        """
        project_id, _, spec_id = job_id.partition(":")
        if not spec_id:
            return
        try:
            project_path = resolve_project_path(project_id)
        except Exception:  # noqa: BLE001 - unknown/unresolvable project
            return
        try:
            await asyncio.to_thread(
                review_redrive_service.check_review_obligation, project_path, spec_id
            )
        except Exception:  # noqa: BLE001 - redrive must never crash reconcile
            _log.debug(
                "[AgentService] kubejob review re-drive check skipped for %s",
                job_id,
                exc_info=True,
            )

    async def kubejob_reconcile_loop(
        self, *, stop: asyncio.Event, interval_seconds: float = 15.0
    ) -> None:
        """Periodic reconcile and reaper for build rows (#671, #1705).

        Started from the app lifespan for kubejob or durable subprocess builds.
        Each tick polls Postgres for terminal transitions the Jobs wrote
        (so a missed completion event never strands a build) and reaps vanished
        Jobs. Never raises — a bad tick is logged and the loop continues.
        """
        _log.info(
            "[AgentService] kubejob reconcile loop started (interval=%.0fs)",
            interval_seconds,
        )
        tick = 0
        while not stop.is_set():
            try:
                await self.reconcile_kubejob_builds()
                await self.reap_kubejob_builds()
                await self.reap_orphaned_subprocess_rows()
                # Task-level reaper on a slower cadence (#1001): the spec-dir scan
                # is heavier than the job-state poll and the deadline is generous,
                # so every ~4th tick (~60s at the default interval) is plenty.
                tick += 1
                if tick % 4 == 0 and kubejob_enabled():
                    await self.settle_builds()
                    await self.reap_abandoned_tasks()
            except Exception:  # noqa: BLE001 - loop must survive a bad tick
                _log.exception("[AgentService] kubejob reconcile tick failed")
            # Timeout is the normal tick cadence, not an error.
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
        _log.info("[AgentService] kubejob reconcile loop stopped")

    async def reap_kubejob_builds(
        self, *, deadline_seconds: int | None = None
    ) -> list[str]:
        """Reap stranded k8s-Job builds (RFC-0016 #671 reaper).

        Marks a ``running`` k8s-job row ``failed`` when its Job disappears /
        exceeds the deadline without a terminal write, then drains. Returns the
        reaped job_ids. No-op unless the kubejob backend is enabled.
        """
        if not self._kubejob_backend_enabled():
            return []
        clean = False
        try:
            reaped = await self._build_backend().reap_vanished_jobs(
                deadline_seconds=deadline_seconds
            )
            clean = True
        except Exception:  # noqa: BLE001 - reaper must never crash the loop
            _log.exception("[AgentService] kubejob reaper failed")
            reaped = []
        if reaped:
            # #671 OAuth-env: return each reaped build's pooled credential.
            for job_id in reaped:
                self._release_task_credential(job_id)
            await self._drain_queue()
        if clean:  # else a finished Job may still read as running
            await self._expire_delegated_planners()
        for task_id in list(self._held_credentials):
            try:
                if await self._build_backend().job_gone(task_id):
                    self._release_task_credential(task_id)
                    self._held_credentials.discard(task_id)
            except Exception:  # noqa: BLE001 - retry on the next tick
                _log.exception(
                    "[AgentService] could not verify Job for held credential %s",
                    sanitize_log(task_id),
                )
        try:
            await self._build_backend().sweep_orphan_jobs()
        except Exception:  # noqa: BLE001 - sweep must never crash the loop
            _log.exception("[AgentService] kubejob orphan sweep failed")
        return reaped

    async def _expire_delegated_planners(self) -> None:
        """End a delegated planning Job at the local planner's time limit (#2422)."""
        try:
            rows = await self._store().get_active_kubejobs()
        except Exception:  # noqa: BLE001 - reaper must never crash the loop
            _log.exception("[AgentService] planner time limit: store read failed")
            return
        for row in rows:
            job_id = row["job_id"]
            try:
                # A pending row (no Job name) is still being dispatched: expiring
                # it would let the later worker ref set it running again.
                if not row["job_name"] or not planner_overdue(job_id):
                    continue
                if not await self._build_backend().delete_running_job(
                    job_id,
                    row["job_name"],
                    row["namespace"],
                    partial(planner_overdue, job_id),
                ):
                    continue  # ended, replaced or unreadable: the reaper decides
                await self._store().mark_terminal(
                    job_id, "failed", error="planner timed out"
                )
                self._cancel_kubejob_log_stream(job_id)
                await self._reap_kubejob_console(job_id)
                await self._on_kubejob_build_failed(job_id, "planner timed out")
            except Exception:  # noqa: BLE001 - retry on the next tick
                _log.exception(
                    "[AgentService] planner time limit failed for %s",
                    sanitize_log(job_id),
                )

    # Frontend statuses that claim a live build. A task at one of these with no
    # live build behind it is stranded and lists as "running" forever (#1001).
    _REAPABLE_RUNNING_STATUSES = frozenset({"in_progress"})

    async def reap_abandoned_tasks(self, *, deadline_seconds: int = 600) -> list[str]:
        """Reap a task stuck ``in_progress`` with no live build behind it (#1001).

        A build's Job can die WITHOUT a terminal event (killed pod, node drain,
        control-plane roll, or a manually-cleared job-state row); the task then
        lists as ``in_progress`` forever and the cockpit shows it as running. This
        is the task-level complement to ``reap_kubejob_builds`` (which only touches
        tasks that still have a durable job-state row).

        Mark it ``failed`` — AIFactory's canonical failure path (moves it out of the
        running bucket + emits the status event) — when ALL hold: frontend status is
        ``in_progress``; it is NOT running in THIS pod's subprocess table; it has no
        ``running`` durable job-state row; and its spec dir has been untouched past
        ``deadline_seconds``. The staleness grace makes false-reaping impossible for
        a just-dispatched build (status set before its job-state row lands) and for a
        genuinely-live build (which keeps writing files, so its mtime stays fresh).
        Best-effort; never raises. Returns the reaped task ids."""
        from datetime import UTC, datetime

        from server.project_registry import load_projects

        from ..routes.task_service import get_spec_dirs, spec_to_task

        reaped: list[str] = []
        now = datetime.now(UTC)
        try:
            projects = load_projects()
        except Exception:  # noqa: BLE001 - reaper must never crash the loop
            return reaped
        for pid, pdata in projects.items():
            project_path = Path(pdata.get("path", ""))
            try:
                spec_dirs = get_spec_dirs(project_path)
            except Exception:  # noqa: BLE001
                continue
            for spec_dir in spec_dirs:
                try:
                    task = spec_to_task(pid, spec_dir)
                except Exception:  # noqa: BLE001
                    continue
                if task.status not in self._REAPABLE_RUNNING_STATUSES:
                    continue
                if self.is_running(task.id):
                    continue  # a live subprocess build in THIS pod
                if await self._kubejob_liveness(task.id) != "absent":
                    # "live" (a running durable row) or "unknown" (a
                    # transient store-read error, or a row in a state we
                    # don't recognize as terminal) — either way, a watchdog
                    # that destroys work must fail toward LEAVING IT ALONE,
                    # so only a definite "absent" reaps. Note: with no
                    # durable store, is_running() above is already the full
                    # answer (single-pod only), so _kubejob_liveness reads
                    # that configuration as "absent" too, not "unknown"
                    # (#1551).
                    continue
                if not self._task_stale(task.updated_at, now, deadline_seconds):
                    continue
                # #2495: another replica may be writing its spec.
                on_store = getattr(self, "_store_enabled", False)
                if on_store and await self.fixer_works(task.id):
                    continue
                try:
                    await self._update_plan_status(
                        project_path, spec_dir.name, "failed", task.id
                    )
                    reaped.append(task.id)
                    _log.info(
                        "[AgentService] reaped abandoned in_progress task %s "
                        "(no live build, stale > %ds) (#1001)",
                        task.id,
                        deadline_seconds,
                    )
                except Exception:  # noqa: BLE001
                    _log.exception(
                        "[AgentService] reap of abandoned task %s failed", task.id
                    )
        # After every task is marked failed: the usage fetch is an object-store GET
        # that can stall, and must not hold up the reap (#1633). Concurrent, so a
        # blackholed store costs one timeout window, not one per task.
        await asyncio.gather(*(self._report_kubejob_usage(t, "failed") for t in reaped))
        return reaped

    async def is_running_anywhere(self, task_id: str) -> bool:
        """True when a build runs here or any running row exists (#1669, #1705).

        The sync ``is_running`` sees only this pod's memory. A store read
        failure reads as running (fail closed: Recover refuses, never
        double-starts). The reaper closes orphaned subprocess rows.
        """
        if self.is_running(task_id):
            return True
        if not getattr(self, "_store_enabled", False):
            return False
        try:
            state = await self._store().get_state(task_id)
        except Exception:  # noqa: BLE001
            _log.warning(
                "[AgentService] job-state read failed for %s; reading as running (#1669)",
                sanitize_log(task_id),
            )
            return True
        return state is not None and state.get("lifecycle_state") == "running"

    async def _kubejob_liveness(self, task_id: str) -> str:
        """Tri-state liveness for ``task_id``, per the backend actually in play.

        Returns ``"live"`` (durable row says ``running``), ``"absent"`` (a
        definite negative — see below), or ``"unknown"`` for every path that
        cannot prove the build is over. ONLY CALL THIS after the caller has
        already checked ``is_running(task_id)`` (``reap_abandoned_tasks``
        does) — the "no store" branch below leans on that having happened.

        #1551: the old ``_has_live_kubejob`` returned a plain ``bool`` and
        collapsed every uncertain case — a transient store read error, a row
        in a state this code doesn't recognize — into ``False``, which
        ``reap_abandoned_tasks`` read as "no live build" and reaped. Three
        concurrent tasks were killed this way while their Jobs were genuinely
        ``Running`` in the cluster: the store read raced the concurrent
        admits/writes for those tasks and the resulting exception (previously
        swallowed silently — no log at all) was indistinguishable from
        "definitely nothing running". A watchdog that destroys work must fail
        toward LEAVING IT ALONE, so only a proven terminal row reaches
        ``"absent"`` in that configuration.

        No durable store is a DIFFERENT case, not more doubt: the kubejob
        backend refuses to dispatch a Job without the store (see
        ``_kubejob_backend_enabled``), so with no store EVERY build in this
        deployment is an in-pod subprocess — a single-pod-only configuration
        (``_store_enabled`` gates the durable, multi-replica-safe admission
        path; its own startup log calls the in-memory fallback "single-pod
        dev only... NOT multi-replica safe"). ``is_running(task_id)``, which
        the caller already checked, is therefore the FULL answer for whether
        this task has a live build anywhere — there is no second replica and
        no k8s Job that could be holding it open. So "no store" is a definite
        ``"absent"``, not ``"unknown"``: the leak this would otherwise cause
        (a dead subprocess staying ``in_progress`` forever, shrinking the cap
        on every occurrence) is a real regression, not a safe default.
        """
        if not getattr(self, "_store_enabled", False):
            return "absent"
        try:
            state = await self._store().get_state(task_id)
        except Exception:  # noqa: BLE001 - never let a doubt read as "absent"
            _log.warning(
                "[AgentService] job-state read failed for %s — treating "
                "liveness as unknown, never reaping on doubt (#1551)",
                sanitize_log(task_id),
                exc_info=True,
            )
            return "unknown"
        if state is None:
            # A row should already exist for anything ever admitted through
            # the durable path (admit() writes it before the task's status
            # can flip to in_progress) — a miss here is itself the anomaly
            # #1551 tracks, not a clean "never built" answer.
            return "unknown"
        lifecycle = state.get("lifecycle_state")
        if lifecycle == "running":
            return "live"
        if lifecycle in _TERMINAL_STATES:
            # A proven negative: mark_terminal is written ONLY by the control
            # plane (agent_service.py / build_backend.py's _done/_fail) —
            # never by run.py in the Job pod, which has no job-state write at
            # all. For a k8s-job row specifically, build_backend's _done/_fail
            # write this AFTER observing the Job's own status via the batch
            # API (reap_vanished_jobs / _job_outcome), which runs every
            # reconcile tick BEFORE the task-level reaper -- so a stranded
            # "running" row is already cluster-confirmed terminal by the time
            # this predicate ever sees it as non-running.
            return "absent"
        return "unknown"  # e.g. "queued", or a future state this doesn't know

    @staticmethod
    def _task_stale(updated_at: str, now: Any, deadline_seconds: int) -> bool:
        """True when ``updated_at`` (spec-dir mtime, ISO) is older than the
        deadline. An unparseable timestamp reads NOT stale — never reap on doubt."""
        from datetime import UTC, datetime

        try:
            dt = datetime.fromisoformat(updated_at)
        except (ValueError, TypeError):
            return False
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return (now - dt).total_seconds() > deadline_seconds

    async def _stop_kubejob_build(self, task_id: str) -> bool:
        """Stop a build running as a k8s Job (RFC-0016 #671).

        Deletes the Job (best-effort) and marks the durable row failed so the
        slot frees and the reconcile/reaper loops don't keep watching it.
        Returns True when a running k8s-job row was found + stopped.
        """
        try:
            state = await self._store().get_state(task_id)
        except Exception:  # noqa: BLE001
            _log.warning(
                "[AgentService] could not read state to stop kubejob %s",
                sanitize_log(task_id),
                exc_info=True,
            )
            return False
        if state is None or state.get("lifecycle_state") != "running":
            return False
        if (state.get("worker_ref") or {}).get("kind") != "k8s-job":
            return False
        # RFC-0017 #680: stop the Job-native log streamer + reap the console
        # pane before deleting the Job (the pod log stream is about to vanish).
        self._cancel_kubejob_log_stream(task_id)
        await self._reap_kubejob_console(task_id)
        try:
            await self._build_backend().delete_job(task_id)
        except Exception:  # noqa: BLE001 - delete is best-effort; row mark below frees the slot
            _log.warning(
                "[AgentService] could not delete k8s Job for %s (ignored)",
                sanitize_log(task_id),
                exc_info=True,
            )
        try:
            await self._store().mark_terminal(
                task_id, "failed", error="stopped by user"
            )
        except Exception:  # noqa: BLE001
            _log.warning(
                "[AgentService] could not free durable slot on kubejob stop %s",
                sanitize_log(task_id),
                exc_info=True,
            )
        # #671 OAuth-env: return the pooled credential checked out at dispatch.
        self._release_task_credential(task_id)
        # Or is_running refuses a new Start until the next reconcile (#2523).
        self._active_kubejob_task_ids.discard(task_id)
        self._kubejob_dispatched_this_tick.discard(task_id)
        await self._safe_emit_task_status(task_id, "human_review", "errors")
        await self._drain_queue()
        await self._report_kubejob_usage(task_id, "failed")
        _log.info("[AgentService] Stopped k8s-Job build %s", sanitize_log(task_id))
        return True
