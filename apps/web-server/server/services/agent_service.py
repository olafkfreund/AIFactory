"""
Agent execution service.

Wraps the existing run.py and spec_runner.py CLI tools as async services,
enabling task execution with real-time streaming of logs and progress.
"""

import asyncio
import contextlib
import functools
import json
import logging
import os
import signal
import sys
import threading
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ParamSpec, TypeVar

from factory_common.logsafe import sanitize_log

from server.background import close_when_ended, spawn
from server.specpath import spec_dir_for
from server.utils.subprocess_env import dotenv_key_blocked, make_subprocess_env

from ..config import get_settings
from . import (
    branch_delivery,
    job_state_store,
    project_settings_store,
    task_control,
)
from .agent_credential import CredentialMixin
from .agent_emit import (
    MONITORED_RUN,
    EmitMixin,
    _dedup_signature,  # noqa: F401  (re-export)
)
from .agent_kubejob import KubejobMixin
from .agent_queue import QueueMixin, _store_queued
from .agent_skill_context import SkillContextMixin
from .agent_spec_creation import SpecCreationMixin
from .agent_worktree_sync import WorktreeSyncMixin
from .build_backend import GatedTaskRefusedError, subprocess_gate_refusal
from .copilot_dispatch_service import refuse_while_copilot_works
from .fixer_claim import FixerClaim
from .question_guards import APPROVAL_PENDING, approval_blocked
from .spec_job_backend import SpecJobProcess
from .tfactory_route import refuse_tfactory_spec

# subprocess_env adds apps/backend to sys.path before this import.
# isort: split
from core.auth import is_denied_env_key
from core.proc_tree import kill_descendants

# Module-level logger for the admission-control paths (RFC-0016 #668). The rest
# of this (legacy) module still uses local ``import logging`` inside methods.
_log = logging.getLogger(__name__)
_HTTP_NOT_FOUND = 404
_UNWATCHED_GRACE_S = 5.0
# Seconds a stopped build gets after SIGTERM, and again after SIGKILL (#2494).
_STOP_GRACE_S = 5.0
_SA_NAMESPACE_FILE = Path("/var/run/secrets/kubernetes.io/serviceaccount/namespace")


def _own_namespace() -> str | None:
    try:
        return _SA_NAMESPACE_FILE.read_text().strip() or None
    except OSError:
        return None


def _incluster_core_api() -> tuple[Any, Any]:
    """(CoreV1Api, ApiClient) for this pod's own cluster, or (None, None) (#1705).

    No kubeconfig fallback: a dev kubeconfig points at some other cluster.
    """
    if _own_namespace() is None:
        return None, None
    try:
        from kubernetes_asyncio import (  # noqa: PLC0415 - optional dependency
            client,
            config,
        )

        config.load_incluster_config()  # type: ignore[no-untyped-call]
        api_client = client.ApiClient()
        return client.CoreV1Api(api_client), api_client
    except Exception:  # noqa: BLE001 - no client means no pod is proven gone
        _log.warning("[AgentService] no in-cluster client (#1705)", exc_info=True)
        return None, None


async def _pod_gone(core: Any, pod: str) -> bool:
    """True only when the API answers 404 for ``pod`` (#1705); anything else is alive."""
    ns = _own_namespace()
    if ns is None:
        return False
    try:
        await core.read_namespaced_pod(pod, ns)
    except Exception as exc:  # noqa: BLE001 - any doubt reads as alive
        status = getattr(exc, "status", None)
        if status == _HTTP_NOT_FOUND:
            return True
        _log.warning(
            "[AgentService] pod read failed for %s (status=%s; 403 means missing "
            "Pods get RBAC); leaving subprocess row live (#1705)",
            sanitize_log(pod),
            status,
        )
    return False


# ---------------------------------------------------------------------------
# Re-exports from the god-file decomposition. Every name below moved out of this
# module and is imported back so existing callers are unchanged. isort sorts
# this block, so a comment naming one module cannot sit above another's import;
# each is annotated inline instead.
# ---------------------------------------------------------------------------
# Agent task runtime models (services/agent_task_models.py).
from .agent_task_models import (  # noqa: E402,F401
    QueuedTask,
    TaskLog,
    TaskProgress,
)

# TaskLogWriter (services/task_log_writer.py).
from .task_log_writer import TaskLogWriter  # noqa: E402,F401

# Task-phase model + phase/progress helpers (services/task_phase.py).
from .task_phase import (  # noqa: E402,F401
    PHASE_RANGES,
    TaskPhase,
    _append_parallel_flags,
    _append_quick_mode_flag,
    is_failed_build,
    is_qa_incomplete,
    phase_to_review_reason,
    phase_to_status,
    scale_progress,
    should_pass_force,
    sync_require_review_metadata,
)

# Tenant Isolation Mode — namespace routing, Epic #35 #36 PR-2
# (services/tenant_target.py).
from .tenant_target import TenantTarget, resolve_tenant_target  # noqa: E402,F401

# Statuses after which nothing else runs. Only these justify creating a plan
# file that was never written: a mid-run status has a live process that will
# write one, whereas a terminal status is the last word and has nowhere else to
# go. "human_review" is deliberately absent -- it is a checkpoint, and a task
# reaching it has a plan by definition.
_TERMINAL_PLAN_STATUSES = frozenset({"completed", "failed"})


def _load_backend_env(path: Path, env: dict[str, str]) -> None:
    with path.open() as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                key = key.strip()
                if (
                    key not in env
                    and not is_denied_env_key(key)
                    and not dotenv_key_blocked(key)
                ):
                    env[key] = value.strip()


async def _ended(proc: "asyncio.subprocess.Process | SpecJobProcess") -> None:
    """Wait for the exit and for the end of the output.

    uvloop's ``wait()`` returns at the exit, while a child may still hold the
    pipes; the stdlib one returns only after both.
    """
    await proc.wait()
    pipes = (getattr(proc, "stdout", None), getattr(proc, "stderr", None))
    streams = [s for s in pipes if s is not None]
    while not all(s.at_eof() for s in streams):  # noqa: ASYNC110 - no EOF event to await
        await asyncio.sleep(0.05)


def _exit_lifecycle(task_id: str, spec_dir: Path | None) -> tuple[str, str | None]:
    """Map the control-plane status (task_control.json) to a lifecycle_state."""
    if spec_dir is None:
        return "done", None
    try:
        ctrl = task_control.read_control(spec_dir)
        status = (ctrl.get("status") or "").lower()
        reason = (ctrl.get("review_reason") or "").lower()
        if status in ("failed",) or reason in ("errors", "invalid_plan"):
            return "failed", reason or "build failed"
        if status in ("human_review", "ai_review", "review_pending"):
            return "review", None
    except task_control.ControlUnreadableError as e:
        # Never record success over a state nobody could read.
        _log.error("[AgentService] Exit of %s: %s", sanitize_log(task_id), e.detail)
        return "failed", "task control state unreadable"
    except Exception:  # noqa: BLE001 - status read is best-effort
        _log.debug(
            "[AgentService] could not read control status for %s on exit",
            sanitize_log(task_id),
            exc_info=True,
        )
    return "done", None


def _control_or_none(spec_dir: Path) -> dict[str, Any] | None:
    """The pause state, or None (logged) when it cannot be read."""
    try:
        return task_control.read_control(spec_dir)
    except task_control.ControlUnreadableError as e:
        _log.error("[AgentService] Plan status not updated: %s", e.detail)
        return None


# The exited run a monitor is starting the next process for (#2523).
HANDOFF_RUN: ContextVar[Any] = ContextVar("handoff_run", default=None)


def run_stopped() -> bool:
    """True in a hand-off whose run a person has stopped (#2523)."""
    return getattr(HANDOFF_RUN.get(), "stopped_by_user", False) is True


_P = ParamSpec("_P")
_R = TypeVar("_R")


def _tracked_start(
    start: Callable[_P, Awaitable[_R]],
) -> Callable[_P, Coroutine[Any, Any, _R]]:
    """Refuse a start after a Stop, and let a Stop wait for one under way (#2523)."""

    @functools.wraps(start)
    async def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        self: Any = args[0]
        task_id: Any = kwargs.get("task_id") or args[1]
        if run_stopped():
            raise RuntimeError("Not started: stopped by user")
        if self.between_runs(task_id):
            raise ValueError(f"Task {task_id} is already running")
        done = asyncio.Event()
        starts = self.__dict__.setdefault("_starting", {}).setdefault(task_id, set())
        starts.add(done)
        try:
            return await start(*args, **kwargs)
        finally:
            done.set()
            starts.discard(done)
            if not starts:
                self._starting.pop(task_id, None)

    return wrapper


class AgentService(
    KubejobMixin,
    CredentialMixin,
    EmitMixin,
    QueueMixin,
    WorktreeSyncMixin,
    SkillContextMixin,
    SpecCreationMixin,
):
    """Service for executing AI agents on tasks."""

    def __init__(self):
        self.settings = get_settings()
        self.running_tasks: dict[str, asyncio.subprocess.Process] = {}
        # #2489: tasks a fixer holds, when there is no durable store.
        self._fixers: set[str] = set()
        self._spec_claims: dict[str, FixerClaim] = {}  # #2495
        # #1619: kubejob builds run as k8s Jobs, never as an entry in
        # ``running_tasks`` (only ``_spawn_task_execution``'s subprocess writes
        # there). The reconcile loop replaces this set wholesale each tick from
        # the rows it just polled, so ``is_running`` can answer for both
        # backends without a Kubernetes call or a DB round-trip per request.
        self._active_kubejob_task_ids: set[str] = set()
        # #1714 task ids whose dispatch raised; released when their Job 404s.
        self._held_credentials: set[str] = set()
        # #1704: spec-creation process per task, so Start/approve stop only that.
        self._spec_creation_procs: dict[str, Any] = {}
        # #1662: ids dispatched since the current reconcile tick began
        # its store read; that tick unions them in so it cannot drop a
        # build whose row it read too early. Reset every tick.
        self._kubejob_dispatched_this_tick: set[str] = set()
        self._log_callbacks: dict[str, list[Callable]] = {}
        self._progress_callbacks: dict[str, list[Callable]] = {}
        self._task_log_writers: dict[str, tuple[TaskLogWriter, TaskLogWriter]] = {}
        # Per-spec stderr capture file paths (#146).
        self._spec_stderr_logs: dict[str, Path] = {}
        # Track sequence numbers per task for frontend out-of-order detection
        self._task_sequence_numbers: dict[str, int] = {}
        # Issue #14 — last emitted task:update signature per task. Used by
        # _safe_emit_task_update to suppress identical re-emissions (e.g. the
        # 3-second periodic _sync_worktree_files tick during long phases).
        self._last_emitted_task_update: dict[str, tuple] = {}
        # Track task start times for UI display
        self._task_start_times: dict[str, str] = {}
        # Track user IDs per task for email notifications
        self._task_user_ids: dict[str, str] = {}
        # Track current execution phase per task (for proper phase status on completion)
        self._task_current_phases: dict[str, TaskPhase] = {}
        # Track which Claude profile each task is using (for reactive failover)
        self._task_profiles: dict[str, dict] = {}
        # RFC-0016 #670 Claude token pool. Admission control (#672) runs MULTIPLE
        # builds concurrently in one pod; without a pool they all draw the SAME
        # token and collide on one rate limit. The pool hands DISTINCT creds when
        # several are configured and shares the single one otherwise (no change
        # for the 1-token case). Lazily built on first checkout so test/runtime
        # changes to the profiles file / env are picked up. The build is guarded
        # by _token_pool_build_lock so concurrent first-checkouts don't each
        # construct a private pool (which would all hand out the same LRU
        # credential — the very collision this fixes).
        self._token_pool: Any = None
        self._token_pool_build_lock = threading.Lock()
        # Track rate limit detection per task to allow reactive failover
        self._task_rate_limits: dict[str, bool] = {}
        # Per-task nonce authenticating build stdout control markers (#1929)
        self._task_marker_nonces: dict[str, str] = {}
        # Track previous subtask statuses per task for granular change detection
        # Format: {task_id: {subtask_id: status_string}}
        self._task_subtask_states: dict[str, dict[str, str]] = {}
        # Track spec directory per task for reading implementation plans
        self._spec_dirs: dict[str, Path] = {}
        # Track tasks that were manually stopped (to prevent _monitor_process from re-handling)
        # Monitor between two processes of one task: the run a Stop marks (#2523).
        self._handoffs: dict[str, Any] = {}
        # Track byte offset into build-progress.txt per task so the periodic
        # worktree-sync tick can emit only NEW lines as task:log events. Lets
        # the kanban detail view scroll the agent's narrative in real time
        # rather than waiting for full-page reload (Tier B auto-reload).
        self._task_build_progress_offset: dict[str, int] = {}
        # Live running-cost throttle (cost): monotonic ts of the last usage
        # snapshot emitted per task from the worktree-sync tick, so the cockpit
        # shows accruing cost mid-build without flooding the webhook.
        self._task_usage_emit_ts: dict[str, float] = {}
        # Admission control (RFC-0016 #668). A global concurrency cap keyed off
        # ``settings.MAX_CONCURRENT_TASKS``. Builds admitted while at the cap are
        # parked FIFO in ``_task_queue`` and auto-started when a running build
        # finishes (drained from the subprocess-exit monitor). The lock
        # serialises the count-check + spawn + dequeue so admit and exit-callback
        # can never race on the same freed slot. Single event loop, no busy-wait.
        self._admission_lock = asyncio.Lock()
        self._task_queue: deque[QueuedTask] = deque()
        # RFC-0016 #668 durable job state. When DATABASE_URL is set the cap +
        # FIFO queue + running set are backed by Postgres (survives restart,
        # multi-replica safe via SELECT ... FOR UPDATE). When unset we keep the
        # in-memory deque above and log that it is NOT multi-replica safe. The
        # in-process ``running_tasks`` dict is ALWAYS the authority for killing
        # this replica's own subprocesses; the store is the cross-replica gate.
        from .job_state_store import store_enabled

        self._store_enabled: bool = store_enabled()
        self._job_store: Any = None  # lazily built (needs the DB engine)
        # RFC-0016 #671 control/execution split. When AIFACTORY_BUILD_BACKEND=
        # kubejob the build runs as a k8s Job (run.py) instead of an in-pod
        # subprocess; this backend dispatches the Job + reconciles/reaps it.
        # Lazily built (needs the store). Default OFF — see _kubejob_backend_enabled.
        self._kubejob_build_backend: Any = None
        # RFC-0017 #680 Job-native log streaming. Per-task background tasks that
        # follow each build Job's pod logs into the cockpit + rmux sinks (the
        # in-pod path's two log sinks). Cancelled when the build reaches a
        # terminal state (reconcile) or is stopped. Keyed by task_id.
        self._kubejob_log_streamers: dict[str, asyncio.Task[Any]] = {}
        if self._store_enabled:
            _log.info(
                "[AgentService] RFC-0016 durable job-state store ENABLED "
                "(DATABASE_URL set) — cap/queue backed by Postgres."
            )
        else:
            _log.warning(
                "[AgentService] RFC-0016 durable job-state store DISABLED "
                "(DATABASE_URL unset) — using IN-MEMORY admission cap/queue. "
                "This is single-pod dev only and is NOT multi-replica safe; "
                "the cap/queue will NOT survive a restart."
            )

    def _store(self) -> Any:
        """Lazily build + cache the durable job-state store (RFC-0016 #668)."""
        if self._job_store is None:
            from .job_state_store import JobStateStore

            self._job_store = JobStateStore()
        return self._job_store

    def _make_spawn_args(self, **kwargs: Any) -> Any:
        """Build a JSON-portable SpawnArgs from start/queue kwargs (#668)."""
        from .job_state_store import SpawnArgs

        project_path = kwargs.pop("project_path")
        return SpawnArgs(project_path=str(project_path), **kwargs)

    def _read_correlation_key(self, project_path: Path, spec_id: str) -> str | None:
        """Read the upstream GitHub issue number for the correlation key (#612).

        Threads ``requirements.json -> provenance.issue_number`` into the
        durable job-state row so a build is joinable across PFactory/TFactory/
        CFactory. Best-effort: returns None when the spec has no provenance.
        """
        try:
            req_file = spec_dir_for(project_path, spec_id) / "requirements.json"
            if not req_file.exists():
                return None
            req = json.loads(req_file.read_text())
            prov = req.get("provenance")
            if isinstance(prov, dict) and prov.get("issue_number") is not None:
                return str(prov["issue_number"])
        except (OSError, ValueError):
            _log.debug(
                "failed to read provenance issue number for %s",
                sanitize_log(spec_id),
                exc_info=True,
            )
        return None

    @property
    def backend_path(self) -> Path:
        """Get path to the backend directory."""
        return Path(self.settings.BACKEND_PATH)

    def register_log_callback(self, task_id: str, callback: Callable) -> Callable:
        """Register a callback for task logs. Returns unregister function."""
        if task_id not in self._log_callbacks:
            self._log_callbacks[task_id] = []
        self._log_callbacks[task_id].append(callback)
        return lambda: self._log_callbacks.get(task_id, []).remove(callback)

    def register_progress_callback(self, task_id: str, callback: Callable) -> Callable:
        """Register a callback for task progress. Returns unregister function."""
        if task_id not in self._progress_callbacks:
            self._progress_callbacks[task_id] = []
        self._progress_callbacks[task_id].append(callback)
        return lambda: self._progress_callbacks.get(task_id, []).remove(callback)

    async def _monitor_process(
        self,
        task_id: str,
        proc: asyncio.subprocess.Process,
        project_path: Path | None = None,
        spec_id: str | None = None,
        cmd: list[str] | None = None,
        env: dict | None = None,
    ) -> None:
        """Monitor subprocess and clean up when it finishes.

        Thin delegator: the ~670-line body now lives in
        ``services/process_monitor.monitor_process`` (#649). Kept here so the
        public call sites (``self._monitor_process(...)``) and the recursive
        failover/continuation restarts are unchanged. Imported lazily to avoid
        an import cycle (process_monitor imports names from this module).
        """
        HANDOFF_RUN.set(None)  # this run's own context, not an inherited one (#2523)
        MONITORED_RUN.set(proc)  # its events end with a Stop (#2523)
        from .process_monitor import monitor_process

        # RFC-0016 #668: capture the spec_dir BEFORE the monitor runs, because
        # the monitor pops ``_spec_dirs[task_id]`` during its terminal cleanup —
        # we still need it afterwards to read the control-plane status and map
        # it to a durable terminal lifecycle_state (never-overclaim).
        spec_dir_hint = self._spec_dirs.get(task_id)
        if spec_dir_hint is None and project_path is not None and spec_id:
            spec_dir_hint = spec_dir_for(project_path, spec_id)

        spec_claim = self._spec_claims.get(task_id)
        try:
            await monitor_process(self, task_id, proc, project_path, spec_id, cmd, env)
        finally:  # #2495: the claim lasts as long as the process
            if getattr(self, "_handoffs", {}).get(task_id) is proc:
                del self._handoffs[task_id]
            # Not on a cancel (shutdown): a spec Job may outlive us, let it expire.
            # Not after a retry: the next monitor releases.
            monitor = asyncio.current_task()
            if (
                spec_claim
                and not (monitor and monitor.cancelling())
                and self.running_tasks.get(task_id, proc) is proc
            ):
                await proc.wait()  # the monitor can give up on a live process
                if spec_claim is self._spec_claims.get(task_id):
                    await self.end_spec_claim(task_id)

        # #2494: stop_task freed this run's row and drained. A new start of the
        # task may be queued by now; this late exit must not write over its row.
        if getattr(proc, "stopped_by_user", False) is True:
            return

        # A build just exited (or this monitor instance handed off to a
        # failover/continuation restart). Free the durable slot first (so the
        # cap reflects reality before we drain), then try to fill any free slot
        # from the FIFO queue. ``_drain_queue`` is slot-count driven and
        # lock-guarded, so it is a safe no-op when a restart kept the task in
        # ``running_tasks`` (count unchanged) and only admits when a slot freed.
        await self._free_durable_slot_on_exit(task_id, spec_dir_hint)
        await self._drain_queue()

    async def _k8s_job_owns(self, task_id: str) -> bool:
        """True when this task's row carries a live k8s-job reference (#1628).

        On the ``/start`` path the subprocess whose exit calls the caller is
        **spec creation**, not the build — the build that follows runs as a
        Kubernetes Job on the same row. Marking the task terminal there left a
        row holding a live Job reference AND ``done``, which
        ``get_active_kubejobs`` (it selects ``running``) never returns, so
        reconcile, the reaper, the #1249 review re-drive, streamer cancellation
        and credential release were all blind to that build. A Job owns its
        task's lifecycle; the reconcile loop marks it terminal.

        A read failure answers False: the terminal write is the safer default,
        because leaving a dead build ``running`` strands its slot.
        """
        try:
            state = await self._store().get_state(task_id)
        except Exception:  # noqa: BLE001 - a read failure must not skip the write
            return False
        ref = (state or {}).get("worker_ref") or {}
        if not (isinstance(ref, dict) and ref.get("kind") == "k8s-job"):
            return False
        _log.debug(
            "[AgentService] not marking %s terminal on subprocess exit: a "
            "k8s Job owns this task (#1628)",
            sanitize_log(task_id),
        )
        return True

    async def _free_durable_slot_on_exit(
        self, task_id: str, spec_dir: Path | None = None
    ) -> None:
        """Move a finished build's durable row out of ``running`` (RFC-0016 #668).

        Called after the process monitor returns. If the task is still in
        ``running_tasks`` the monitor handed off to a failover/continuation
        restart (same slot, still running) — leave the row ``running``. Only
        when the subprocess is truly gone do we record the terminal state so
        the cap frees up. The terminal lifecycle mirrors the control-plane
        status the monitor just wrote (review_pending/human_review → ``review``;
        failures → ``failed``). Best-effort: never breaks the exit path.
        """
        if not self._store_enabled:
            return
        if task_id in self.running_tasks:
            # Restart/continuation kept the slot — not terminal yet.
            return
        if spec_dir is None:
            spec_dir = self._spec_dirs.get(task_id)
        lifecycle, error = _exit_lifecycle(task_id, spec_dir)
        # Running-cost: a build that paused at review still spent real tokens, but
        # emit_terminal_completion only fires on terminal states (done/failed/
        # stuck), so a review-paused build's usage never reaches the cockpit. Emit
        # a non-terminal usage snapshot here so the accrued cost is recorded
        # regardless of whether the task terminally completes. Best-effort.
        if lifecycle == "review" and spec_dir is not None:
            try:
                from .completion import emit_usage_snapshot

                pid = task_id.split(":", 1)[0] if ":" in task_id else ""
                sid = task_id.split(":", 1)[1] if ":" in task_id else spec_dir.name
                emit_usage_snapshot(
                    spec_dir,
                    task_id=task_id,
                    project_id=pid,
                    spec_id=sid,
                    status="human_review",
                )
            except Exception:  # noqa: BLE001 - usage reporting is best-effort
                _log.debug(
                    "[AgentService] usage snapshot emit failed for %s",
                    sanitize_log(task_id),
                    exc_info=True,
                )

        # #1628: on the /start path this handler fires when SPEC CREATION's
        # subprocess exits, not the build's — and the build that follows runs as
        # a k8s Job on the same row. Marking the task terminal there left a row
        # carrying a live Job reference AND `done`, which `get_active_kubejobs`
        # (it selects `running`) never returns, so reconcile, the reaper, the
        # #1249 review re-drive, streamer cancellation and credential release
        # were all blind to that build. A Job owns its task's lifecycle; the
        # reconcile loop is what marks it terminal.
        if await self._k8s_job_owns(task_id):
            return
        try:
            await self._store().mark_terminal(task_id, lifecycle, error=error)
        except Exception:  # noqa: BLE001 - never break the exit/drain path
            _log.exception(
                "[AgentService] could not free durable slot for %s",
                sanitize_log(task_id),
            )

    async def _update_plan_status(
        self,
        project_path: Path,
        spec_id: str,
        status: str,
        task_id: str,
        *,
        emit_events: bool = True,
    ) -> bool:
        """Update the status field in implementation_plan.json after task completion.

        Also emits WebSocket events so the frontend updates in real-time UNLESS
        ``emit_events=False`` is passed — used by ``_monitor_process`` at the
        terminal exit branch (Issue #14) where the subsequent ``_emit_progress``
        is the single canonical terminal emission. Mid-run callers
        (plan_review / human_review checkpoints) keep the default ``True`` so
        kanban gets subtask data immediately.

        Returns False when the write was refused (unreadable pause state), so the
        caller must not announce ``status``.
        """

        logger = logging.getLogger(__name__)
        plan_file = spec_dir_for(project_path, spec_id) / "implementation_plan.json"
        logger.info(
            "[AgentService._update_plan_status] CALLED for spec_id=%s, status=%s, task_id=%s",
            sanitize_log(spec_id),
            sanitize_log(status),
            sanitize_log(task_id),
        )
        logger.info(
            f"[AgentService._update_plan_status] plan_file path: {sanitize_log(plan_file)}"
        )
        logger.info(
            f"[AgentService._update_plan_status] plan_file exists: {plan_file.exists()}"
        )
        # Read before either branch below: an unreadable pause state gets no
        # write and no announcement, plan or no plan.
        spec_dir = plan_file.parent
        control = _control_or_none(spec_dir)
        if control is None:
            return False

        if not plan_file.exists():
            # A TERMINAL status must not depend on an artifact the failure
            # prevented (#1430). Task status lives in the plan file, so a build
            # that died before writing one had nowhere to record that it died --
            # it kept reporting its last phase forever. The cockpit showed a
            # LIVE AGENT for a build that had failed 50 minutes earlier, and the
            # dispatching card never left "dispatched", so the sequence could
            # neither advance nor report failure.
            #
            # The earlier a build failed, the more certain it was to be recorded
            # as still running. That is exactly backwards.
            #
            # Writing a minimal plan is safe HERE and only here: the file is
            # ABSENT, not unreadable. #1081's rule -- "I cannot read this is
            # never a licence to replace it" -- is about a plan that exists and
            # would be lost. There is nothing to lose when none was ever
            # written, and the alternative is a task that is permanently a lie.
            if status not in _TERMINAL_PLAN_STATUSES:
                logger.warning(
                    "[AgentService._update_plan_status] plan_file does not exist, "
                    "returning early (status=%s is not terminal)",
                    sanitize_log(status),
                )
                return True
            logger.warning(
                "[AgentService._update_plan_status] plan_file does not exist; "
                "recording terminal status=%s so the task does not stay running",
                sanitize_log(status),
            )
            try:
                plan_file.parent.mkdir(parents=True, exist_ok=True)
                plan_file.write_text(
                    json.dumps(
                        {
                            "status": status,
                            "phases": [],
                            "recorded_by": "terminal-status-fallback",
                        },
                        indent=2,
                    )
                )
            except OSError:
                # Escalate rather than log-and-return. A dropped terminal status
                # is the one update that must never be lost silently -- losing it
                # is what produced the phantom agent this branch exists to stop.
                logger.exception(
                    "[AgentService._update_plan_status] could not record terminal "
                    "status=%s for %s",
                    sanitize_log(status),
                    sanitize_log(spec_id),
                )
                raise

        # Map internal status to frontend-compatible status using the canonical helpers
        # (defined before try so it's available in the except fallback)
        phase_enum_map = {
            "completed": TaskPhase.COMPLETED,
            "failed": TaskPhase.FAILED,
            "human_review": TaskPhase.PLAN_REVIEW,
        }
        phase_enum = phase_enum_map.get(status)

        recorded = True  # False: refused, so the caller must not announce it
        try:
            plan = json.loads(plan_file.read_text())

            # Don't overwrite if user explicitly marked task as done via kanban.
            # Issue #259: the control store is the source of truth for this; fall
            # back to the plan file for pre-#259 specs (read_control migrates it).
            control_status = control.get("status")
            if (
                status == control_status == "human_review"
                and control.get("reviewReason") == "needs_input"
                and not control.get("_migratedFromPlan")
            ):
                return True
            if control_status == "done" or plan.get("status") == "done":
                logger.info(
                    "[AgentService._update_plan_status] Status is 'done' (user-set), skipping overwrite for %s",
                    sanitize_log(spec_id),
                )
                return True

            # Fix 2: Validate that the plan is not just a minimal status object
            # A valid plan should have phases and subtasks from spec creation
            if "phases" not in plan or not plan.get("phases"):
                logger.error(
                    "[AgentService] Invalid or minimal implementation plan detected for %s",
                    sanitize_log(spec_id),
                )
                if emit_events:
                    await self._safe_emit_task_status(task_id, "failed", "invalid_plan")
                return True

            # Compute the control-plane status/reviewReason this checkpoint sets.
            new_review_reason: str | None = None
            review_detail: str | None = None
            if phase_enum:
                new_status = phase_to_status(phase_enum)
                new_review_reason = phase_to_review_reason(phase_enum)
                if (
                    phase_enum == TaskPhase.FAILED
                    and control.get("reviewReason") == "branch_push_failed"
                    and (spec_dir / "build_push_failed.json").is_file()
                ):  # #2666: written by this run's completion, just before
                    new_review_reason = "branch_push_failed"
                    review_detail = control.get("reviewDetail")
                elif phase_enum == TaskPhase.FAILED and is_qa_incomplete(plan):
                    new_review_reason = "qa_rejected"  # #2499
            else:
                new_status = status

            # Keep writing status/reviewReason into the plan file for backward
            # compatibility with any reader that hasn't migrated, but the
            # authoritative copy is task_control.json below.
            plan["status"] = new_status
            if new_review_reason:
                plan["reviewReason"] = new_review_reason

            logger.info(
                f"[AgentService._update_plan_status] About to write file with status={plan.get('status')}, reviewReason={plan.get('reviewReason')}"
            )
            plan_file.write_text(json.dumps(plan, indent=2))
            logger.info(
                "[AgentService._update_plan_status] Successfully wrote plan_file"
            )

            # Issue #259: persist the authoritative control-plane state. This is
            # the web-server's OWN orchestration writing a terminal/checkpoint
            # status — it is control-plane, not an agent artifact.
            task_control.write_control(
                spec_dir,
                status=new_status,
                review_reason=new_review_reason,
                review_detail=review_detail,
                clear_review_reason=new_review_reason is None,
                updated_by="web_server",
            )
            logger.info(
                "[AgentService] Updated plan status to '%s' for %s",
                sanitize_log(plan["status"]),
                sanitize_log(spec_id),
            )

            # Emit the RFC-0001 completion event on a terminal build phase so the
            # cockpit (CFactory) threads the unit end to end. Both COMPLETED and
            # FAILED fire here — FAILED especially, since a failed build is never
            # marked "done" and would otherwise never emit. The route's "done"
            # transition emits the later human-approval event; CFactory dedups by
            # (service, correlation_key, status), so completed/failed/done are
            # distinct, complementary events. Best-effort; never breaks the build.
            # NOT gated on emit_events. emit_events controls WS double-emission
            # (Issue #14) and is False on the _monitor_process terminal path — so
            # gating the completion event on it meant a successful build (which
            # ends at human_review via that path) NEVER emitted the RFC-0001 event
            # to CFactory, and never emitted the per-worker OTel metrics that ride
            # inside it. Result: an empty cockpit + empty OpenObserve dashboard.
            # Mirror the side-effects block below: fire on the terminal phase with
            # a fire-once marker so the multiple COMPLETED call paths
            # (~emit_events=True and ~emit_events=False) don't double-emit. CFactory
            # also dedups by (service, correlation_key, status), but the OTel
            # metrics are NOT deduped, so the marker is what protects them.

            # Fire-once terminal-completion emission + side-effects (the RFC-0001
            # completion event on COMPLETED/FAILED, and the TFactory handoff + PR
            # endgame on COMPLETED). Extracted to completion_orchestration.py (#556)
            # so the marker-based fire-once gating is isolated and testable; gating
            # is NOT tied to emit_events (see #71). Behaviour-preserving — see
            # tests/test_terminal_completion_characterization.py.
            from .completion_orchestration import run_terminal_completion

            # backend_path is only used by the (best-effort) TFactory handoff and
            # was previously accessed inside that try/except; access it defensively
            # here so a half-built service still emits the completion event.
            try:
                _backend_path = self.backend_path
            except Exception:  # noqa: BLE001
                _backend_path = None
            await run_terminal_completion(
                spec_dir=spec_dir,
                project_path=project_path,
                spec_id=spec_id,
                task_id=task_id,
                backend_path=_backend_path,
                # human_review (PLAN_REVIEW) is also terminal for usage-reporting:
                # a successful build parks there (auto-merge off) and would
                # otherwise NEVER emit its RFC-0001 usage block to CFactory — the
                # cockpit then shows $0/0 tokens for real, completed spend. Emitting
                # here is usage-reporting only: is_completed (COMPLETED-only) still
                # gates the PR endgame/TFactory handoff, so human_review stays
                # resumable. The fire-once marker keeps it idempotent.
                is_terminal=phase_enum
                in (TaskPhase.COMPLETED, TaskPhase.FAILED, TaskPhase.PLAN_REVIEW),
                is_completed=phase_enum == TaskPhase.COMPLETED,
                terminal_status=(
                    "completed"
                    if phase_enum == TaskPhase.COMPLETED
                    else "human_review"
                    if phase_enum == TaskPhase.PLAN_REVIEW
                    else "failed"
                ),
                logger=logger,
            )

            # Extract subtasks for WebSocket broadcast
            subtasks_data = []
            phases = plan.get("phases", [])
            for phase in phases:
                phase_subtasks = phase.get("subtasks", [])
                for subtask in phase_subtasks:
                    subtasks_data.append(
                        {
                            "id": subtask.get("id", ""),
                            "status": subtask.get("status", "pending"),
                            "title": subtask.get("description", ""),
                        }
                    )

            # Emit WebSocket events so frontend updates in real-time. Skipped
            # at the terminal exit branch (Issue #14) — the _monitor_process
            # caller will emit a single canonical _emit_progress(COMPLETED|FAILED)
            # that fires both task:update and task:status itself.
            if emit_events:
                review_reason = plan.get("reviewReason")
                # First emit status change
                await self._safe_emit_task_status(
                    task_id, plan["status"], review_reason
                )
                # Then emit task update with subtasks so they appear immediately
                # in UI. Payload is ENRICHED with an executionProgress block (Issue #14)
                # so the frontend's log doesn't render `phase: N/A` and the store
                # receives a coherent terminal phase value.
                completed_count = sum(
                    1 for s in subtasks_data if s["status"] == "completed"
                )
                # Use the caller-supplied `status` argument (the raw terminal
                # signal — "completed" / "failed") rather than the already-mapped
                # `plan["status"]` (which for completed tasks becomes
                # "human_review" via phase_to_status). The dedup-signature
                # consumers downstream want the raw phase value.
                terminal_phases = {"completed": "completed", "failed": "failed"}
                terminal_phase_value = terminal_phases.get(status)
                update_payload: dict = {
                    "subtasks": subtasks_data,
                    "subtasksCompleted": completed_count,
                    "subtasksTotal": len(subtasks_data),
                }
                if terminal_phase_value:
                    update_payload["phase"] = terminal_phase_value
                    update_payload["executionProgress"] = {
                        "phase": terminal_phase_value,
                        "phaseProgress": 100,
                        "overallProgress": 100,
                    }
                await self._safe_emit_task_update(task_id, update_payload)
        except task_control.ControlUnreadableError as e:
            logger.error("[AgentService] Plan status not updated: %s", e.detail)
            recorded = False
        except Exception as e:
            logger.error(f"[AgentService] Failed to update plan status: {e}")
            # Still emit status event so frontend updates even if plan file write failed
            if emit_events:
                try:
                    fallback_status = (
                        phase_to_status(phase_enum) if phase_enum else status
                    )
                    fallback_reason = (
                        phase_to_review_reason(phase_enum) if phase_enum else None
                    )
                    await self._safe_emit_task_status(
                        task_id, fallback_status, fallback_reason
                    )
                except Exception:
                    logger.error(
                        "[AgentService] Failed to emit fallback task:status for %s",
                        sanitize_log(task_id),
                    )
        return recorded

    def _read_parallel_opts(
        self, project_path: Path, spec_id: str
    ) -> tuple[bool | None, int | None]:
        """Read persisted parallel/workers from a spec's task_metadata.json (#376).

        The auto-continue build path (spec→plan→build) honors the same parallel
        settings the /start route accepts, so a normal create→auto-build run can
        go parallel without an explicit manual start.
        """
        try:
            meta_file = spec_dir_for(project_path, spec_id) / "task_metadata.json"
            if meta_file.exists():
                meta = json.loads(meta_file.read_text())
                return meta.get("parallel"), meta.get("workers")
        except (OSError, ValueError):
            _log.debug(
                "failed to read task_metadata.json for %s",
                sanitize_log(spec_id),
                exc_info=True,
            )
        return None, None

    def _concurrency_cap(self) -> int:
        """Global concurrent-build cap (RFC-0016 #668).

        Reads ``settings.MAX_CONCURRENT_TASKS`` (env override
        ``APP_MAX_CONCURRENT_TASKS``). A value <= 0 means *unlimited* — the
        previous behaviour before this cap existed — so existing deployments
        that set 0 keep oversubscribing exactly as before. Default is 5.
        """
        try:
            return int(self.settings.MAX_CONCURRENT_TASKS)
        except (TypeError, ValueError):
            return 5

    @_tracked_start
    async def start_task_execution(  # noqa: PLR0913 - public API parity with _spawn_task_execution
        self,
        task_id: str,
        project_path: Path,
        spec_id: str,
        auto_continue: bool = True,
        base_branch: str | None = None,
        mode: str | None = "full",
        force: bool = False,
        user_id: str = "",
        stop_after_planning: bool = False,
        parallel: bool | None = None,
        workers: int | None = None,
    ) -> asyncio.subprocess.Process | None:
        """Admit a build: start it now, or queue it when at the concurrency cap.

        Admission control (RFC-0016 #668). Behaviour:

        * The per-task "already running" guard is preserved — re-starting the
          SAME ``task_id`` still raises ``ValueError`` (the route maps this to a
          409). The cap below is across DIFFERENT task_ids.
        * Below the cap (or cap <= 0 = unlimited): spawn immediately and return
          the ``Process``, exactly as before.
        * At the cap: the task is NOT rejected and the event loop is NOT
          blocked. It is parked FIFO in ``_task_queue``, marked ``queued`` in
          the control-plane store (so the cockpit/poller can see it), and
          auto-started when a running build finishes (see ``_drain_queue``).
          Returns ``None`` to signal "queued, not started".

        See ``_spawn_task_execution`` for the full argument semantics.
        """
        # Every coder start passes here; queued builds were admitted here (#2474).
        refuse_tfactory_spec(spec_dir_for(project_path, spec_id))
        # Per-task guard stays OUTSIDE the admission lock so a duplicate start of
        # the same running task still fast-fails with 409 regardless of the cap.
        if task_id in self.running_tasks:
            raise ValueError(f"Task {task_id} is already running")
        if any(q.task_id == task_id for q in self._task_queue):
            raise ValueError(f"Task {task_id} is already queued")
        spec_dir = spec_dir_for(project_path, spec_id)
        if approval_blocked(spec_dir):
            raise GatedTaskRefusedError(APPROVAL_PENDING)
        # #2533: Recover, approval, auto-fix and the rest, not only Start.
        refuse_while_copilot_works(spec_dir)
        if branch_delivery.unfinished(spec_dir):  # #2666
            raise GatedTaskRefusedError(branch_delivery.STILL_DELIVERING)
        if problem := subprocess_gate_refusal(spec_dir, mode):
            raise GatedTaskRefusedError(problem)

        # #376 shipped the parallel harness but left it dark for every caller
        # except the auto-continue monitor, which read task_metadata itself.
        # Resolve the spec's persisted setting HERE — the one place every entry
        # point funnels through (intake from-issue, /start, plan-approval,
        # auto-fix, delegation, and both queue-drain paths, which inherit the
        # values resolved before parking). An explicit argument still wins, so
        # callers that pass parallel=False keep their serial build.
        if parallel is None:
            parallel, meta_workers = self._read_parallel_opts(project_path, spec_id)
            if workers is None:
                workers = meta_workers

        # RFC-0016 #668: durable, multi-replica-safe path. The store decides
        # admit-vs-queue under SELECT ... FOR UPDATE so two replicas can't
        # exceed the cap or double-start the same job_id. The in-memory path
        # below is the single-pod-dev fallback (no DATABASE_URL).
        if self._store_enabled:
            return await self._start_task_execution_durable(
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

        async with self._admission_lock:
            # Again, under the lock: another Start may have got in while this
            # one waited for it (#2484).
            if any(q.task_id == task_id for q in self._task_queue):
                raise ValueError(f"Task {task_id} is already queued")
            if task_id in self.running_tasks:
                raise ValueError(f"Task {task_id} is already running")
            if task_id in self._fixers:
                raise ValueError(f"Task {task_id} has a fixer working")
            cap = self._concurrency_cap()
            # cap <= 0 => unlimited (back-compat). Otherwise admit immediately
            # only when strictly below the cap.
            if cap <= 0 or len(self.running_tasks) < cap:
                return await self._start_build_unit(  # type: ignore[no-any-return]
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

            # At the cap — park FIFO and mark queued. Do not start, do not 409.
            # Stored before a drain can see the entry, so the mark cannot land
            # on a later status (#2476); unreadable control parks nothing.
            _store_queued(project_path, spec_id)
            self._task_queue.append(
                QueuedTask(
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
            )
            _log.info(
                "[AgentService] At concurrency cap (%s running, cap=%s) — "
                "queued task %s (position %s)",
                len(self.running_tasks),
                sanitize_log(cap),
                sanitize_log(task_id),
                len(self._task_queue),
            )

        # Mark queued + emit OUTSIDE the lock (I/O + WS fan-out): the task is
        # already safely parked in the queue, so releasing the lock first keeps
        # admissions snappy and avoids holding it across non-admission work.
        await self._mark_task_queued(task_id, project_path, spec_id)
        return None

    async def _start_task_execution_durable(  # noqa: PLR0913 - parity with start_task_execution
        self,
        task_id: str,
        project_path: Path,
        spec_id: str,
        auto_continue: bool,
        base_branch: str | None,
        mode: str | None,
        force: bool,
        user_id: str,
        stop_after_planning: bool,
        parallel: bool | None,
        workers: int | None,
    ) -> asyncio.subprocess.Process | None:
        """Postgres-backed admit-or-queue (RFC-0016 #668).

        Asks the durable store to grant a slot or queue the build inside a
        ``SELECT ... FOR UPDATE`` transaction (cap read from live Postgres
        counts, not memory). On ``"started"`` it spawns the subprocess exactly
        as the in-memory path does; on ``"queued"`` it marks the build queued
        and returns ``None``. A duplicate active ``job_id`` raises ``ValueError``
        (→ 409), preserving the per-task guard across replicas + restarts.
        """
        spawn_args = self._make_spawn_args(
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
        correlation_key = self._read_correlation_key(project_path, spec_id)
        cap = self._concurrency_cap()

        # ValueError (already running/queued) propagates to the 409 mapping.
        # ``on_park`` stores ``queued`` before any drain can see the row (#2476);
        # it raising (unreadable control) rolls the admission back.
        outcome = await self._store().admit(
            task_id,
            spawn_args,
            cap,
            correlation_key=correlation_key,
            on_park=lambda: _store_queued(project_path, spec_id),
        )

        if outcome == "started":
            # The store reserved the slot durably; now start the real execution
            # unit. RFC-0016 #671: the control/execution split picks the backend
            # by env — ``kubejob`` dispatches a k8s Job that runs run.py, default
            # ``subprocess`` keeps today's in-pod behaviour. Either way, if the
            # start itself fails, free the durable slot so it isn't leaked (a
            # stuck "running" row would shrink the cap forever).
            try:
                # Single backend-selector (#671): kubejob Job vs in-pod subprocess.
                # The drain paths route through the SAME helper (agent_queue) so a
                # flipped backend applies to queued builds too.
                return await self._start_build_unit(
                    task_id=task_id,
                    project_path=project_path,
                    spec_id=spec_id,
                    correlation_key=correlation_key,
                    auto_continue=auto_continue,
                    base_branch=base_branch,
                    mode=mode,
                    force=force,
                    user_id=user_id,
                    stop_after_planning=stop_after_planning,
                    parallel=parallel,
                    workers=workers,
                )
            except BaseException:  # a cancelled start frees its row too (#2494)
                # Unless a process or Job got going: its own exit frees the row.
                if task_id not in self.running_tasks and not await self._k8s_job_owns(
                    task_id
                ):
                    await self._store().mark_terminal(
                        task_id, "failed", error="spawn failed during admission"
                    )
                raise

        # outcome == "queued": surface the queued status for the cockpit.
        await self._mark_task_queued(task_id, project_path, spec_id)
        return None

    async def _spawn_task_execution(
        self,
        task_id: str,
        project_path: Path,
        spec_id: str,
        auto_continue: bool = True,
        base_branch: str | None = None,
        mode: str | None = "full",
        force: bool = False,
        user_id: str = "",
        stop_after_planning: bool = False,
        parallel: bool | None = None,
        workers: int | None = None,
    ) -> asyncio.subprocess.Process:
        """Spawn task execution (run.py) — the real subprocess start.

        Admission/queueing is handled by ``start_task_execution``; by the time
        this runs a slot has already been reserved under the admission lock.

        Args:
            mode: "quick" for simplified prompts (~70% fewer tokens), "full" for comprehensive prompts.
            force: If True, bypasses approval checks (use when plan was already manually approved).
            stop_after_planning: Passes ``--stop-after-planning`` to run.py.
                Used by the Copilot delegation flow (#94) — the planner writes
                implementation_plan.json and run.py exits cleanly before the
                coder/QA phases.
            parallel: When True, passes ``--parallel`` to run.py so independent
                subtasks run concurrently in dependency-graph waves (#376).
            workers: When set with ``parallel``, passes ``--workers N`` to cap
                concurrent subtasks per wave.
        """

        logger = logging.getLogger(__name__)

        if task_id in self.running_tasks:
            raise ValueError(f"Task {task_id} is already running")

        # Build command
        cmd = [
            sys.executable,
            str(self.backend_path / "run.py"),
            "--spec",
            spec_id,
            "--project-dir",
            str(project_path),
        ]

        if auto_continue:
            cmd.append("--auto-continue")

        spec_dir = spec_dir_for(project_path, spec_id)

        # Write skill context file based on selectedSkills in task_metadata
        self._write_skill_context(spec_dir)

        # --force iff review is not required, or the plan was manually
        # approved (force=True from the approve_plan endpoint). Shared with
        # the kubejob manifest builder so the two paths cannot drift (#916).
        if should_pass_force(spec_dir, force):
            cmd.append("--force")  # Bypass approval check for headless execution
            if force:
                logger.info(
                    "[AgentService] Using --force for %s (plan manually approved)",
                    sanitize_log(task_id),
                )
        else:
            logger.info(
                "[AgentService] Human review before coding enabled for task %s - not using --force",
                sanitize_log(task_id),
            )

        if base_branch:
            cmd.extend(["--base-branch", base_branch])

        # Skip QA for quick mode (simple tasks) - coder_quick.md validates inline.
        # Shared with the kubejob manifest builder so the two paths cannot drift (#916).
        if _append_quick_mode_flag(cmd, mode):
            logger.info(
                f"[AgentService] Skipping QA for quick mode task {sanitize_log(task_id)}"
            )

        # Stop after planning for Copilot delegation flow (#94)
        if stop_after_planning:
            cmd.append("--stop-after-planning")
            logger.info(
                "[AgentService] Stop-after-planning for %s (Copilot delegation)",
                sanitize_log(task_id),
            )

        # Parallel subtask execution (#376): run independent subtasks in
        # dependency-graph waves. Previously these flags were accepted by the
        # API but silently dropped here.
        if _append_parallel_flags(cmd, parallel, workers):
            logger.info(
                f"[AgentService] Parallel execution enabled for {sanitize_log(task_id)} "
                f"(workers={sanitize_log(workers or 'default')})"
            )

        # Set environment — scrub ANTHROPIC_API_KEY so spawned subprocesses
        # can never silently bill the direct-API account (OAuth-only policy;
        # see apps/backend/core/auth.py).
        env = await asyncio.to_thread(
            make_subprocess_env, github=True, project_path=project_path
        )
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        # Run Claude in non-interactive mode - bypass permission prompts
        env["CLAUDE_CODE_ENTRYPOINT"] = "cli"  # Signal non-interactive mode
        env["CI"] = "true"  # Many CLI tools use this to detect non-interactive mode

        # Quick Mode: Use simplified prompts (~70% fewer tokens)
        if mode == "quick":
            env["QUICK_MODE"] = "true"
            logger.info(
                f"[AgentService] Quick Mode enabled for task {sanitize_log(task_id)}"
            )

        # Load backend .env file for graphiti and other settings
        backend_env_file = self.backend_path / ".env"
        if backend_env_file.exists():
            try:
                _load_backend_env(backend_env_file, env)
                logger.info(
                    f"[AgentService] Loaded backend .env from {backend_env_file}"
                )
            except Exception as e:
                logger.warning(f"[AgentService] Failed to load backend .env: {e}")

        # Project settings store: allowlisted project settings only (#1745, #1795)
        await project_settings_store.load_project_env(project_path, env)

        # Get OAuth token from the pool (#670) so concurrent builds draw DISTINCT
        # credentials; returned to the pool when this build ends.
        token, profile_id, profile_name = self._resolve_claude_token_pooled(task_id)
        if token:
            env["CLAUDE_CODE_OAUTH_TOKEN"] = token
            logger.info(
                f"[AgentService] Using Claude profile: {profile_name} ({profile_id})"
            )
            # Store for potential retry — read model from task_metadata.json
            exec_model = "sonnet"  # default
            exec_spec_dir = spec_dir_for(project_path, spec_id)
            exec_metadata_file = exec_spec_dir / "task_metadata.json"
            if exec_metadata_file.exists():
                try:
                    exec_metadata = json.loads(exec_metadata_file.read_text())
                    exec_model = exec_metadata.get("model", "sonnet")
                except (json.JSONDecodeError, OSError):
                    _log.debug(
                        "failed to read exec model from task_metadata.json for %s",
                        sanitize_log(spec_id),
                        exc_info=True,
                    )
            self._task_profiles[task_id] = {
                "profileId": profile_id,
                "profileName": profile_name,
                "attempt": 1,
                "model": exec_model,
            }
        else:
            logger.warning("[AgentService] No Claude OAuth token available")

        exec_model_display = self._task_profiles.get(task_id, {}).get("model", "sonnet")
        logger.info(
            "[AgentService] [Model: %s] Starting task execution for %s",
            sanitize_log(exec_model_display),
            sanitize_log(task_id),
        )
        logger.info(f"[AgentService] Command: {sanitize_log(' '.join(cmd))}")

        # Claude Code Remote Control (Issue #50 / native --remote-control flag).
        # When enabled per-task, the spawned `claude` registers a session with
        # Anthropic's API that the user can drive from claude.ai/code or the
        # Claude mobile app.  Two prerequisites are tightly coupled:
        #   1. Append ``--remote-control "AIFactory: <spec-id>"`` to cmd so the
        #      session is named and discoverable in the claude.ai/code session list.
        #   2. Scrub ``CLAUDE_CODE_OAUTH_TOKEN`` (and ``ANTHROPIC_AUTH_TOKEN``)
        #      from env so the subprocess falls back to ~/.claude/.credentials.json.
        #      Remote Control rejects setup-token-issued tokens with the error
        #      "Remote Control requires a full-scope login token".  The full-scope
        #      token lives in ~/.claude/.credentials.json (from ``claude auth login``)
        #      and is what core/auth.py's fallback chain reaches when env vars are
        #      absent (priority 4 in get_auth_token).
        #
        # Toggle source (in order):
        #   1. task_metadata.json :: enableRemoteControl  (per-task, frontend-set)
        #   2. project.settings.remoteControlByDefault    (per-project default)
        # Default off — Remote Control requires a paid Anthropic subscription
        # (Pro/Max/Team/Enterprise) so we can't enable it for everyone.
        _rc_enabled = False
        _rc_spec_dir = spec_dir_for(project_path, spec_id)
        _rc_metadata_file = _rc_spec_dir / "task_metadata.json"
        if _rc_metadata_file.exists():
            try:
                _rc_meta = json.loads(_rc_metadata_file.read_text())
                _rc_enabled = bool(_rc_meta.get("enableRemoteControl", False))
            except (json.JSONDecodeError, OSError):
                _log.debug(
                    "failed to read enableRemoteControl for %s, defaulting off",
                    sanitize_log(spec_id),
                    exc_info=True,
                )
        if not _rc_enabled:
            try:
                from server.project_registry import load_projects

                _rc_projs = load_projects()
                _rc_pid = task_id.split(":", 1)[0]
                _rc_proj = _rc_projs.get(_rc_pid, {})
                if (_rc_proj.get("settings") or {}).get("remoteControlByDefault"):
                    _rc_enabled = True
            except Exception:  # noqa: BLE001 - default-remote-control probe is best-effort
                logger.debug(
                    "[AgentService] remoteControlByDefault probe failed (ignored)",
                    exc_info=True,
                )

        if _rc_enabled:
            _rc_session_name = f"AIFactory: {spec_id}"
            cmd.extend(["--remote-control", _rc_session_name])
            env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
            env.pop("ANTHROPIC_AUTH_TOKEN", None)
            logger.warning(
                "[AgentService] Remote Control ENABLED for task_id=%s — "
                "session %r will appear in claude.ai/code. "
                "Scrubbed CLAUDE_CODE_OAUTH_TOKEN/ANTHROPIC_AUTH_TOKEN — "
                "agent will fall back to ~/.claude/.credentials.json "
                "(must be a full-scope token from `claude auth login`).",
                sanitize_log(task_id),
                sanitize_log(_rc_session_name),
            )

        # E2E test mode (Epic #44 R4): when AIFACTORY_TEST_AGENT_CMD is
        # set, the agent subprocess is replaced with the override (e.g.
        # ``sleep 300``).  The rmux create hook below still fires because
        # it derives the session purely from spec_id/project_path — so the
        # Playwright suite can exercise the Live Console without burning
        # LLM tokens.  MUST NOT be set in production — bypasses the agent
        # entirely.  We log loudly when it kicks in.
        _test_cmd = os.environ.get("AIFACTORY_TEST_AGENT_CMD", "").strip()
        if _test_cmd:
            import shlex

            cmd = shlex.split(_test_cmd)
            logger.warning(
                "[AgentService] AIFACTORY_TEST_AGENT_CMD active — replacing "
                "agent command with %r (task_id=%s). MUST NOT be set in prod.",
                sanitize_log(cmd),
                sanitize_log(task_id),
            )

        # Start subprocess with a pseudo-TTY to prevent "Stream closed" errors
        # Claude Code CLI expects a TTY for permission handling
        import pty

        # Tee stderr to a per-spec file so failures that happen before
        # the agent writes task_logs.json are still debuggable (#146).
        # _process_output still drains the PIPE; this is an additional
        # post-mortem capture, not a replacement.
        spec_stderr_log = spec_dir_for(project_path, spec_id) / "spawn_stderr.log"
        try:
            spec_stderr_log.parent.mkdir(parents=True, exist_ok=True)
            spec_stderr_log.write_text("")  # truncate any previous capture
        except OSError as _e:
            logger.debug(f"[AgentService] could not prep spawn_stderr.log: {_e}")

        # #363: optional OS sandbox — passthrough unless AIFACTORY_AGENT_SANDBOX
        # is set and bwrap is installed (zero behaviour change by default).
        from .sandbox import build_sandboxed_command

        cmd = build_sandboxed_command(cmd, project_path)

        # #1667: stamp from the REAL argv. --unshare-pid counts only before "--",
        # since what follows is agent-adjacent input.
        from . import sandbox  # noqa: PLC0415
        from .trusted_contract_store import stamp_spawn  # noqa: PLC0415

        head = cmd[: cmd.index("--")] if "--" in cmd else cmd
        pidns = (
            bool(head) and head[0] == sandbox._bwrap_path() and "--unshare-pid" in head
        )
        await stamp_spawn(spec_dir, "sandbox-pidns" if pidns else "none")

        from .question_pause import start_attempt  # noqa: PLC0415
        from .trusted_contract import spawn_env  # noqa: PLC0415

        env.update(await spawn_env(spec_dir))
        env.update(await project_settings_store.mcp_spawn_env(project_path))
        # #1929: after make_subprocess_env(), which denies this name.
        env.update(self._marker_nonce_env(task_id))
        env["AIFACTORY_TASK_ID"] = task_id  # #1972: not a secret
        env["AIFACTORY_ATTEMPT_ID"] = start_attempt(spec_dir)["AIFACTORY_ATTEMPT_ID"]

        # A Stop during the hand-off: the last point before a process exists.
        if run_stopped():
            self._release_task_credential(task_id)
            raise RuntimeError("Not started: stopped by user")

        master_fd, slave_fd = pty.openpty()
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=slave_fd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(project_path),
                env=env,
                # Own session/process group so stop_task can kill the whole tree
                # (run.py + coder/git children) instead of orphaning them.
                start_new_session=True,
            )
        except BaseException:
            os.close(master_fd)
            raise
        finally:
            os.close(slave_fd)  # the child has its own
        close_when_ended(proc, master_fd)

        # Track the per-spec stderr file so _process_output can mirror
        # stderr lines into it.
        self._spec_stderr_logs[task_id] = spec_stderr_log

        # Until the monitor below is attached nothing watches the process, so a
        # failed step stops it before the caller frees the slot (#2484).
        try:
            self.running_tasks[task_id] = proc

            # Initialize tracking for sequence numbers and start time
            self._task_sequence_numbers[task_id] = 0
            self._task_start_times[task_id] = datetime.now(UTC).isoformat()
            # Store spec directory for reading implementation plans during progress updates
            self._spec_dirs[task_id] = spec_dir

            # Create TaskLogWriter for detailed phase logs
            # Write to worktree spec dir (will be synced to main spec dir)
            worktree_spec_dir = spec_dir_for(
                project_path / ".aifactory" / "worktrees" / "tasks" / spec_id,
                spec_id,
            )
            worktree_spec_dir.mkdir(parents=True, exist_ok=True)
            _log_pid = task_id.split(":", 1)[0] if ":" in task_id else None
            log_writer = TaskLogWriter(worktree_spec_dir, _log_pid)

            # Also write to main spec dir for immediate visibility
            main_spec_dir = spec_dir_for(project_path, spec_id)
            main_spec_dir.mkdir(parents=True, exist_ok=True)
            main_log_writer = TaskLogWriter(main_spec_dir, _log_pid)

            # Store log writers for cleanup
            self._task_log_writers[task_id] = (log_writer, main_log_writer)

            # Initialize planning phase in logs
            log_writer.set_phase_status(spec_id, TaskPhase.PLANNING, "active")
            main_log_writer.set_phase_status(spec_id, TaskPhase.PLANNING, "active")

            # Emit initial progress (100% within planning phase → 20% overall)
            await self._emit_progress(
                TaskProgress(
                    task_id=task_id,
                    phase=TaskPhase.PLANNING,
                    message="Starting task execution...",
                    percentage=100,
                )
            )
        except BaseException:
            await self._discard_unwatched_process(task_id, proc)
            raise

        # Start output processing in background with log writers
        spawn(
            self._process_output(
                task_id,
                proc.stdout,
                is_stderr=False,
                log_writer=log_writer,
                spec_id=spec_id,
            )
        )
        spawn(self._process_output(task_id, proc.stderr, is_stderr=True))

        # Start process monitor to clean up when finished (with file syncing and failover support)
        spawn(self._monitor_process(task_id, proc, project_path, spec_id, cmd, env))

        # Epic #44 R1 — opt-in Live Agent Console. No-op when
        # AIFACTORY_RMUX_ENABLED is unset/false (the default), so the
        # bank-pilot image's behaviour is byte-for-byte unchanged.
        from ..rmux.integration import create_if_enabled as _rmux_create

        try:
            # #322: thread the owning project id so the console bridge can
            # authorize attach/stream against the task's org.
            _rmux_project_id = task_id.split(":", 1)[0] if ":" in task_id else None
            await _rmux_create(
                spec_id, project_path, " ".join(cmd), project_id=_rmux_project_id
            )
        except Exception:
            # Already swallowed inside _rmux_create; this except is a
            # belt-and-suspenders guard so a wrapper bug here cannot
            # take down task execution.
            logger.warning(
                f"[AgentService] rmux create hook raised (ignored); spec_id={sanitize_log(spec_id)}"
            )

        return proc

    @staticmethod
    def _signal_process_tree(
        proc: "asyncio.subprocess.Process | SpecJobProcess", sig: int
    ) -> None:
        """Send ``sig`` to the whole process group, falling back to the proc.

        Builds are spawned with start_new_session=True, so the run.py pid leads a
        process group containing all its descendants (coder subprocesses, git).
        Signalling the group terminates the entire tree; without this the children
        orphan and the build keeps running after a stop (the stop-resistance bug).
        """
        if isinstance(proc, SpecJobProcess):
            # A spec Job has no pid or process group; this deletes the Job (#1932).
            proc.send_signal(sig)
            return
        pid = getattr(proc, "pid", None)
        if pid is None:
            return
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(os.getpgid(pid), sig)
            return
        # Fall back to signalling just the process (e.g. non-POSIX, or no pgrp).
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.send_signal(sig)

    async def _discard_unwatched_process(
        self, task_id: str, proc: "asyncio.subprocess.Process"
    ) -> None:
        """Stop a build no monitor was attached to, then forget it (#2484)."""
        try:
            await self._kill_process_group(proc)
        finally:
            self.running_tasks.pop(task_id, None)
            self._spec_stderr_logs.pop(task_id, None)
            self._task_sequence_numbers.pop(task_id, None)
            self._last_emitted_task_update.pop(task_id, None)
            self._task_start_times.pop(task_id, None)
            self._spec_dirs.pop(task_id, None)
            self._task_log_writers.pop(task_id, None)
            self._task_current_phases.pop(task_id, None)
            self._release_task_credential(task_id)
            self._task_marker_nonces.pop(task_id, None)
            self._task_user_ids.pop(task_id, None)

    @staticmethod
    def _kill_group(proc: "asyncio.subprocess.Process | SpecJobProcess") -> None:
        """SIGKILL what is left of ``proc``'s group."""
        # By group id, not through the leader: asyncio may have reaped it while
        # a child in its group lives on. Group 0 is the server's own.
        pid = getattr(proc, "pid", None)
        if isinstance(pid, int) and pid > 0:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pid, signal.SIGKILL)

    async def _kill_process_group(self, proc: "asyncio.subprocess.Process") -> None:
        """SIGTERM, then SIGKILL, within a bounded time (#2484)."""
        self._signal_process_tree(proc, signal.SIGTERM)
        # communicate, not wait: nothing else reads the pipes yet.
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(proc.communicate(), _UNWATCHED_GRACE_S)
        finally:
            self._kill_group(proc)
        # Bounded: a child outside the group may hold a pipe open.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.communicate(), _UNWATCHED_GRACE_S)

    async def _stop_process(
        self, proc: "asyncio.subprocess.Process | SpecJobProcess"
    ) -> None:
        """SIGTERM, then SIGKILL, and end ``proc.wait()`` in a bounded time (#2494).

        For a process whose pipes are already being read; ``_kill_process_group``
        is for one that nothing reads yet.
        """
        self._signal_process_tree(proc, signal.SIGTERM)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(_ended(proc), _STOP_GRACE_S)
            self._kill_group(proc)  # a child that holds no pipe may live on
            return
        if not isinstance(proc, SpecJobProcess):
            kill_descendants(proc)  # finds a setsid child while its parent lives
        self._signal_process_tree(proc, signal.SIGKILL)
        self._kill_group(proc)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(_ended(proc), _STOP_GRACE_S)
            return
        # A process outside the group holds a pipe open. Closing our end ends
        # the output readers (and, on the stdlib loop, proc.wait()). There is no
        # public API for it; the stdlib Process has this under uvloop too.
        transport = getattr(proc, "_transport", None)
        if transport is not None:
            transport.close()

    async def stop_stale_spec_creation(self, task_id: str) -> None:
        proc = self.running_tasks.get(task_id)
        if proc is None or proc is not self._spec_creation_procs.get(task_id):
            return
        # Spec creation never owns a running row, so a running row (or an
        # unreadable one) is another build: stop_task would fail it. Leave
        # both alone and let the caller's 409 check refuse (#1704).
        if self._store_enabled:
            try:
                state = await self._store().get_state(task_id)
            except Exception:  # noqa: BLE001 - doubt reads as live
                return
            if state is not None and state.get("lifecycle_state") == "running":
                return
        try:
            await self.stop_task(task_id)
        except Exception:  # noqa: BLE001 - same fallback the routes had
            _log.warning(
                "[AgentService] failed to stop stale spec creation for %s",
                sanitize_log(task_id),
                exc_info=True,
            )
            self.running_tasks.pop(task_id, None)
        self._spec_creation_procs.pop(task_id, None)

    async def stop_task(self, task_id: str) -> bool:
        """Stop a running task, or take a queued one out of the queue."""
        if done := self.__dict__.get("_stopping", {}).get(task_id):
            await done.wait()  # a second Stop: the first one is cleaning up
            return True
        try:
            return await self._stop_task(task_id)
        finally:
            if done := self.__dict__.get("_stopping", {}).pop(task_id, None):
                done.set()

    async def _stop_task(self, task_id: str) -> bool:  # noqa: PLR0912 - one per backend
        logger = logging.getLogger(__name__)
        from .delegation_runner import (  # noqa: PLC0415
            discard_stopped_job_plan,
            discard_stopped_run_plan,
            drop_delegation,
        )

        pending = drop_delegation(task_id)  # stopped: nothing is posted (#2422)
        # A Stop during a hand-off (#2523). Marked before any wait, so nothing new
        # starts; a start already under way is let finish, then stopped below.
        handoff = self._handoff_run(task_id)
        if handoff is not None:
            handoff.stopped_by_user = True
            # No new Start until the by-id clean-up below is done.
            self.__dict__.setdefault("_stopping", {})[task_id] = asyncio.Event()
            for started in list(self.__dict__.get("_starting", {}).get(task_id, ())):
                await started.wait()
        if task_id not in self.running_tasks:
            # RFC-0016 #668: a task can be parked in the admission queue rather
            # than running. Stopping it just removes it (no process to kill).
            try:
                if await self.remove_queued(task_id):
                    return True
            except Exception:  # noqa: BLE001 - never break stop on a store hiccup
                logger.warning(
                    "[AgentService] durable remove_queued failed for %s",
                    sanitize_log(task_id),
                    exc_info=True,
                )
        # Checked again: a drain may have started it while we waited (#2434).
        if task_id not in self.running_tasks:
            # RFC-0016 #671: a build may run as a k8s Job (no in-pod process to
            # signal). Stopping it deletes the Job + frees the durable slot.
            if self._kubejob_backend_enabled():
                stopped = await self._stop_kubejob_build(task_id)
                if pending:  # a planning Job was out: its plan is partial (#2555)
                    discard_stopped_job_plan(task_id, pending)
                if stopped:
                    return True
            if handoff is None:
                logger.info(
                    "[AgentService] Task %s not in running_tasks "
                    "(already stopped or never started)",
                    sanitize_log(task_id),
                )
                return False

        proc: asyncio.subprocess.Process = self.running_tasks.get(task_id) or handoff
        # The monitor must take no further step for this run (#2494).
        proc.stopped_by_user = True  # type: ignore[attr-defined]  # ad-hoc flag on Process
        await self._stop_process(proc)
        # Before the entry goes: the next Start must not find this plan (#2555).
        discard_stopped_run_plan(proc, self._spec_dirs.get(task_id))

        # Get actual phase and spec info BEFORE cleanup
        actual_phase = self._get_current_phase(task_id)
        spec_dir = self._spec_dirs.get(task_id)

        # Finalize log writers — flush pending text, mark phase as failed
        if task_id in self._task_log_writers:
            log_writer, main_log_writer = self._task_log_writers[task_id]
            # Parse spec_id from task_id (format: "project_id:spec_id")
            spec_id = task_id.split(":", 1)[1] if ":" in task_id else task_id
            log_writer.finalize(spec_id, actual_phase)
            log_writer.set_phase_status(spec_id, actual_phase, "failed")
            main_log_writer.finalize(spec_id, actual_phase)
            main_log_writer.set_phase_status(spec_id, actual_phase, "failed")
            del self._task_log_writers[task_id]
            logger.debug(
                f"[AgentService] Finalized task logs for stopped task {sanitize_log(task_id)}"
            )

        # Persist failed status to implementation_plan.json
        if spec_dir:
            # Derive project_path: spec_dir is .aifactory/specs/XXX, project root is 3 levels up
            project_path = spec_dir.parent.parent.parent
            spec_id = task_id.split(":", 1)[1] if ":" in task_id else task_id
            await self._update_plan_status(project_path, spec_id, "failed", task_id)

        # Epic #44 R1 — reap rmux session if the feature was on. Idempotent
        # so safe even though _monitor_process may also reap on the natural
        # exit path.
        from ..rmux.integration import reap_if_enabled as _rmux_reap

        _reap_spec_id = task_id.split(":", 1)[1] if ":" in task_id else task_id
        try:
            await _rmux_reap(_reap_spec_id)
        except Exception:
            logger.warning(
                "[AgentService] rmux reap hook raised in stop_task (ignored); spec_id=%s",
                sanitize_log(_reap_spec_id),
            )

        # Use pop with default to handle race condition where _monitor_process
        # might have already removed the task
        self.running_tasks.pop(task_id, None)
        await self.end_spec_claim(task_id)  # #2495
        self._task_sequence_numbers.pop(task_id, None)
        self._last_emitted_task_update.pop(task_id, None)
        self._task_start_times.pop(task_id, None)
        self._task_subtask_states.pop(task_id, None)
        self._spec_dirs.pop(task_id, None)
        self._task_current_phases.pop(task_id, None)
        # #670: return the pooled Claude credential AND pop _task_profiles.
        self._release_task_credential(task_id)
        self._task_rate_limits.pop(task_id, None)
        self._task_marker_nonces.pop(task_id, None)
        self._task_user_ids.pop(task_id, None)

        # RFC-0016 #668: free the durable slot for a user-stopped build. The
        # store-terminal write is idempotent, so the exit monitor's own
        # ``_free_durable_slot_on_exit`` after the killed process reaps is a
        # harmless no-op. Best-effort; never breaks the stop path.
        if self._store_enabled:
            try:
                await self._store().mark_terminal(
                    task_id, "failed", error="stopped by user"
                )
            except Exception:  # noqa: BLE001
                logger.warning(
                    "[AgentService] could not free durable slot on stop for %s",
                    sanitize_log(task_id),
                    exc_info=True,
                )

        # Emit human_review with errors reason (not just FAILED phase)
        await self._safe_emit_task_status(task_id, "human_review", "errors")
        await self._emit_progress(
            TaskProgress(
                task_id=task_id,
                phase=TaskPhase.FAILED,
                message="Task stopped by user",
            )
        )

        # The monitor may have drained while this run still held its slot.
        await self._drain_queue()
        return True

    async def wait_for_task(self, task_id: str) -> int:
        """Wait for a task to complete and return exit code."""
        if task_id not in self.running_tasks:
            raise ValueError(f"Task {task_id} is not running")

        proc = self.running_tasks[task_id]
        return_code = await proc.wait()

        del self.running_tasks[task_id]
        self._task_sequence_numbers.pop(task_id, None)
        self._last_emitted_task_update.pop(task_id, None)
        self._task_start_times.pop(task_id, None)
        self._task_subtask_states.pop(task_id, None)
        self._spec_dirs.pop(task_id, None)

        if return_code == 0:
            await self._emit_progress(
                TaskProgress(
                    task_id=task_id,
                    phase=TaskPhase.COMPLETED,
                    message="Task completed successfully",
                )
            )
        else:
            await self._emit_progress(
                TaskProgress(
                    task_id=task_id,
                    phase=TaskPhase.FAILED,
                    message=f"Task failed with exit code {return_code}",
                )
            )

        return return_code

    async def reconcile_on_startup(self) -> dict[str, int]:
        """Reconstruct in-flight admission state after a restart (RFC-0016 #668).

        A fresh control-plane replica calls this on boot so the cap/queue
        reflect Postgres rather than an empty in-memory dict (concurrency
        conventions §1 durability rule). It does NOT re-spawn subprocesses
        here — the build subprocesses live in whichever pod started them; a
        Phase-2 (k8s Job) reaper handles orphans. What it does:

          * surfaces the durable running/queued counts to the log, and
          * drains any queued rows into now-free slots (e.g. the replica that
            owned a running build died, freeing capacity).

        Returns ``{"running": n, "queued": m}`` for observability/tests.
        No-op (returns zeros) in the in-memory fallback mode.
        """
        if not self._store_enabled:
            return {"running": 0, "queued": 0}
        await self.reap_orphaned_subprocess_rows()
        try:
            state = await self._store().reconstruct()
        except Exception:  # noqa: BLE001 - startup must not crash on a store hiccup
            _log.exception("[AgentService] startup reconcile failed")
            return {"running": 0, "queued": 0}
        running = len(state.get("running", []))
        queued = len(state.get("queued", []))
        _log.info(
            "[AgentService] RFC-0016 startup reconcile: %d running, %d queued "
            "(durable store)",
            running,
            queued,
        )
        # Fill any slots freed by a dead replica's running builds.
        await self._drain_queue()
        return {"running": running, "queued": queued}

    async def _fail_orphan_row(
        self, job_id: str, pod: str, boot: str, reason: str
    ) -> bool:
        try:
            return bool(
                await self._store().fail_subprocess_row(job_id, pod, boot, reason)
            )
        except Exception:  # noqa: BLE001 - retried on the next tick
            _log.warning(
                "[AgentService] subprocess row fail failed for %s (#1705)",
                sanitize_log(job_id),
                exc_info=True,
            )
            return False

    async def reap_orphaned_subprocess_rows(self, *, core: Any = None) -> list[str]:
        """Fail only subprocess claims whose stamped owner is confirmed gone (#1705)."""
        if not self._store_enabled:
            return []
        try:
            rows = await self._store().get_running_subprocess_rows()
        except Exception:  # noqa: BLE001 - unknown owners stay live
            _log.warning(
                "[AgentService] subprocess row read failed (#1705)", exc_info=True
            )
            return []

        here, boot_now = job_state_store.POD_NAME, job_state_store.BOOT_ID
        rows = [
            r
            for r in rows
            if r["pod"] and r["boot"] and (r["pod"], r["boot"]) != (here, boot_now)
        ]
        api_client = None
        if core is None and any(r["pod"] != here for r in rows):
            core, api_client = _incluster_core_api()
        reaped: list[str] = []
        try:
            for row in rows:
                job_id, pod, boot = row["job_id"], row["pod"], row["boot"]
                if pod == here:
                    reason = "control plane restarted under the build (#1705)"
                elif core is not None and await _pod_gone(core, pod):
                    reason = f"owning pod {pod} no longer exists (#1705)"
                else:
                    continue
                if await self._fail_orphan_row(job_id, pod, boot, reason):
                    reaped.append(job_id)
        finally:
            if api_client is not None:
                with contextlib.suppress(Exception):
                    await api_client.close()
        if reaped:
            try:
                await self._drain_queue()
            except Exception:  # noqa: BLE001 - the next tick drains again
                _log.warning(
                    "[AgentService] subprocess reaper drain failed", exc_info=True
                )
        return reaped

    def is_running(self, task_id: str) -> bool:
        """Check if a task is currently running, on either build backend.

        ``running_tasks`` holds only in-pod subprocess builds. A kubejob build
        is a k8s Job the reconcile loop tracks, so asking the dict alone
        answered ``False`` for its entire run — which the cockpit renders as
        "Stuck", offering a Recover button that resets the record out from
        under a live Job (#1619).
        """
        return (
            task_id in self.running_tasks
            or task_id in self._active_kubejob_task_ids
            or self._handoff_run(task_id) is not None
            or task_id in self.__dict__.get("_stopping", ())
        )

    def between_runs(self, task_id: str) -> bool:
        """A hand-off or its Stop is under way: nobody else may start (#2523)."""
        if task_id in self.__dict__.get("_stopping", ()):
            return True
        # The hand-off's own start carries HANDOFF_RUN.
        return HANDOFF_RUN.get() is None and self._handoff_run(task_id) is not None

    def _handoff_run(self, task_id: str) -> Any:
        """The exited run whose next process is not registered yet, unless stopped."""
        run = getattr(self, "_handoffs", {}).get(task_id)  # __new__ doubles
        return None if getattr(run, "stopped_by_user", False) is True else run

    def get_running_tasks(self) -> list[str]:
        """Get list of running task IDs."""
        return list(self.running_tasks.keys())

    def get_running_task_ids(self) -> list[str]:
        """Running task IDs on either build backend (#2144).

        ``get_running_tasks`` holds only in-pod subprocess builds; a kubejob
        build lives in ``_active_kubejob_task_ids`` (the set ``is_running`` reads).
        """
        return sorted(set(self.running_tasks) | self._active_kubejob_task_ids)

    def is_queued(self, task_id: str) -> bool:
        """Check if a task is parked in the admission queue (RFC-0016 #668)."""
        return any(q.task_id == task_id for q in self._task_queue)

    def get_queued_tasks(self) -> list[str]:
        """Get queued task IDs in FIFO order (RFC-0016 #668)."""
        return [q.task_id for q in self._task_queue]


# Global service instance
@functools.cache
def get_agent_service() -> AgentService:
    """Get the global agent service instance."""
    return AgentService()
