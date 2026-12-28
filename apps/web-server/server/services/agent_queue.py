"""Task queue draining + durable admission — QueueMixin (#703).

The queue/admission methods (_mark_task_queued, _drain_queue,
_drain_queue_durable), lifted out of the AgentService god-class into a mixin
(see #703 / #704 for the pattern). AgentService inherits this mixin; methods run
as bound methods via the MRO.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from factory_common.logsafe import sanitize_log

from server.project_registry import load_projects
from server.specpath import spec_dir_for

from ..websockets.events import emit_task_status
from . import task_control
from .fixer_claim import TTL_SECONDS, FixerClaim
from .tfactory_route import coder_allowed

if TYPE_CHECKING:
    from collections.abc import Callable

_log = logging.getLogger(__name__)

_START_FAILED = "The queued build could not be started. Press Start to try again."


def _store_queued(project_path: Path, spec_id: str) -> None:
    """Store ``queued`` for a build that no drain can see yet (#668, #2476).

    Raises when the card cannot be written: then nothing may be parked.
    """
    task_control.write_control(
        spec_dir_for(project_path, spec_id),
        status="queued",
        clear_review_reason=True,
        updated_by="web_server",
    )


def _settle_queued(
    task_id: str,
    project_path: Path,
    spec_id: str,
    status: str,
    review_reason: str | None = None,
) -> bool:
    """Replace a stored ``queued`` with ``status`` (#2476).

    A failure also replaces ``in_progress``: nothing runs under it. False when
    the card says anything else: a start or a user wrote that later.
    """
    replaces = ("queued",) if status == "in_progress" else ("queued", "in_progress")
    try:
        spec_dir = spec_dir_for(project_path, spec_id)
        if task_control.read_control(spec_dir).get("status") not in replaces:
            return False
        task_control.write_control(
            spec_dir,
            status=status,
            review_reason=review_reason,
            review_detail=_START_FAILED if review_reason else None,
            updated_by="web_server",
        )
    except Exception as e:  # noqa: BLE001 - never breaks the queue
        _log.warning(
            "[AgentService] could not persist %s status for %s: %s",
            status,
            sanitize_log(task_id),
            sanitize_log(e),
        )
        return False
    return True


def _only_left_queue(project_path: Path, spec_id: str, planning: bool) -> bool:
    """A failed queued start that only goes back to Backlog (#2476).

    A delegated planner, which ``continue_delegation`` picks up, and a spec that
    belongs to TFactory (#2474).
    """
    with contextlib.suppress(Exception):
        return planning or not coder_allowed(spec_dir_for(project_path, spec_id))
    return planning


def _unmark_task_queued(task_id: str) -> None:
    """Move a dequeued task's ``queued`` board status back to ``backlog``."""
    project_id, _, spec_id = task_id.partition(":")
    try:
        project = load_projects().get(project_id)
        if not project or not spec_id:
            return
        spec_dir = spec_dir_for(Path(project["path"]), spec_id)
        if task_control.read_control(spec_dir).get("status") == "queued":
            task_control.write_control(spec_dir, status="backlog")
    except Exception as e:  # noqa: BLE001
        # The task is already out of the queue: only the label stays stale.
        _log.warning(
            "[AgentService] could not clear queued status for %s: %s",
            sanitize_log(task_id),
            sanitize_log(e),
        )


class QueueMixin:
    """Task queue draining + durable admission methods for AgentService."""

    async def prior_build(self, task_id: str) -> str | None:
        """``"live"`` (runs or waits), ``"ended"``, or None: never started (#2496).

        A row whose start itself failed is None. A failed store read raises:
        the caller must not guess.
        """
        if task_id in self.running_tasks or self.is_queued(task_id):
            return "live"
        if not self._store_enabled:
            return None
        row = await self._store().get_state(task_id)
        if row is None or (
            row["lifecycle_state"] == "failed"
            and row["error"] == "spawn failed during admission"
        ):
            return None
        return "live" if row["lifecycle_state"] in ("queued", "running") else "ended"

    async def claim_fixer(self, task_id: str) -> FixerClaim | None:
        """Claim the task for a fixer; None when a build or a fixer has it (#2489).

        A store failure is None too: refuse rather than start a second agent.
        """
        if not self._store_enabled:
            async with self._admission_lock:
                if (
                    task_id in self._fixers
                    or task_id in self.running_tasks
                    or any(q.task_id == task_id for q in self._task_queue)
                ):
                    return None
                self._fixers.add(task_id)

            async def drop() -> None:
                self._fixers.discard(task_id)

            return FixerClaim(drop)

        if task_id in self.running_tasks:
            return None
        token = uuid4().hex
        try:
            held = await self._store().claim_fixer(task_id, token, TTL_SECONDS)
        except Exception:  # noqa: BLE001
            _log.warning("[AgentService] fixer claim failed", exc_info=True)
            return None
        if not held:
            return None
        return FixerClaim(
            lambda: self._store().release_fixer(task_id, token),
            lambda: self._store().renew_fixer(task_id, token, TTL_SECONDS),
        )

    async def fixer_works(self, task_id: str) -> bool:
        """True while a fixer holds the task. A failed store read reads as True.

        A spec this server writes holds the same claim but is not a fixer here once
        its process is in ``running_tasks``: Recover must still work then. While
        it is being spawned the claim is all there is, so it reads True (#2495).
        """
        if task_id in self._spec_claims and task_id in self.running_tasks:
            return False
        if not self._store_enabled:
            return task_id in self._fixers
        try:
            return bool(await self._store().fixer_claimed(task_id))
        except Exception:  # noqa: BLE001
            _log.warning("[AgentService] fixer claim read failed", exc_info=True)
            return True

    if TYPE_CHECKING:
        # Attributes/methods provided by the concrete host (AgentService) and
        # sibling mixins; declared so mypy resolves the self.* refs (#703 pattern).
        _admission_lock: Any
        _fixers: set[str]
        _spec_claims: dict[str, FixerClaim]
        running_tasks: dict[str, Any]
        _store_enabled: bool
        _task_queue: Any
        _concurrency_cap: Callable[..., Any]
        is_queued: Callable[[str], bool]
        _spawn_task_execution: Callable[..., Any]
        _start_build_unit: Callable[..., Any]
        _store: Callable[..., Any]

    async def _mark_task_queued(
        self, task_id: str, project_path: Path, spec_id: str
    ) -> None:
        """Announce a parked build; ``_store_queued`` has stored it (#668).

        Announces what the card reads now: a drain may have settled it (#2476).
        """
        status, reason = "queued", None
        with contextlib.suppress(Exception):
            control = task_control.read_control(spec_dir_for(project_path, spec_id))
            status = control.get("status") or status
            reason = control.get("reviewReason")
        await self._announce(task_id, status, *([reason] if reason else []))

    async def _show_started(
        self, task_id: str, project_path: Path, spec_id: str
    ) -> None:
        """Store and announce that a queued build started (#2476)."""
        _settle_queued(task_id, project_path, spec_id, "in_progress")
        await self._announce(task_id, "in_progress")

    async def _show_start_failed(
        self, task_id: str, project_path: Path, spec_id: str, to_backlog: bool
    ) -> None:
        """Store and announce that a queued build could not start (#2476)."""
        if task_id in self.running_tasks:
            return  # refused because it runs already: nothing failed
        status = "backlog" if to_backlog else "human_review"
        reason = () if to_backlog else ("errors",)
        if _settle_queued(
            task_id,
            project_path,
            spec_id,
            status,
            review_reason=None if to_backlog else "errors",
        ):
            await self._announce(task_id, status, *reason)

    async def _announce(self, task_id: str, status: str, *reason: str) -> None:
        """Tell open pages; a failed emit never breaks the queue."""
        try:
            await emit_task_status(task_id, status, *reason)
        except Exception:  # noqa: BLE001 - see the docstring
            _log.debug(
                "[AgentService] %s status emit raised (ignored)", status, exc_info=True
            )

    async def is_queued_anywhere(self, task_id: str, strict: bool = False) -> bool:
        """True when a build is parked here or in a queued store row (#2434).

        Takes the admission lock, so a drain that is mid-spawn finishes first and
        the task then reads as running. Ask this BEFORE ``is_running_anywhere``:
        a task only moves from queued to running. A store read failure reads as
        queued, so Stop reaches ``stop_task`` and reports the failure. ``strict``
        raises instead, for a caller that must not guess (#2442).
        """
        async with self._admission_lock:
            if any(q.task_id == task_id for q in self._task_queue):
                return True
        if not self._store_enabled:
            return False
        try:
            state = await self._store().get_state(task_id)
        except Exception:
            if strict:
                raise
            _log.warning(
                "[AgentService] job-state read failed for %s; reading as queued",
                sanitize_log(task_id),
            )
            return True
        return state is not None and state.get("lifecycle_state") == "queued"

    async def queued_task_ids(self) -> set[str]:
        """Every task parked here or in a queued store row. A failure raises."""
        ids = {q.task_id for q in self._task_queue}
        if self._store_enabled:
            ids.update(await self._store().get_queued_job_ids())
        return ids

    async def admitted_task_ids(self) -> set[str]:
        """Every task parked here, or queued or running in the store. A failure raises.

        Queued rows are read first: a drain on any replica only moves them to running.
        """
        async with self._admission_lock:
            ids = {q.task_id for q in self._task_queue}
        if self._store_enabled:
            ids.update(await self._store().get_queued_job_ids())
            ids.update(await self._store().get_running_job_ids())
        return ids

    async def remove_finished_run(self, task_id: str) -> None:
        """Forget how the last run ended (#2500). A store failure raises."""
        if self._store_enabled:
            await self._store().remove_finished(task_id)

    async def remove_queued(self, task_id: str) -> bool:
        """Take a task out of the admission queue so it never starts (#2434).

        True only when a queued entry was removed. A store failure raises.
        """
        removed = bool(
            self._store_enabled and await self._store().remove_queued(task_id)
        )
        async with self._admission_lock:
            if any(q.task_id == task_id for q in self._task_queue):
                self._task_queue = deque(
                    q for q in self._task_queue if q.task_id != task_id
                )
                removed = True
        if removed:
            _log.info(
                "[AgentService] Removed queued task %s from admission queue",
                sanitize_log(task_id),
            )
            # Registry read and fsync block: keep them off the event loop.
            await asyncio.to_thread(_unmark_task_queued, task_id)
        return removed

    async def _drain_queue(self) -> None:
        """Start queued builds FIFO while there is free capacity (#668).

        Called from the subprocess-exit monitor after a build finishes so a
        freed slot pulls the next queued task. Guarded by the admission lock so
        it can never race with ``start_task_execution`` on the same slot. Each
        spawn happens under the lock, keeping ``running_tasks`` counting exact;
        a failed spawn drops that task and moves on (no busy-wait, no requeue
        loop). Never raises — it runs in the monitor's teardown path.
        """
        if self._store_enabled:
            await self._drain_queue_durable()
            return

        async with self._admission_lock:
            cap = self._concurrency_cap()
            while self._task_queue and (cap <= 0 or len(self.running_tasks) < cap):
                qt = self._task_queue.popleft()
                # Skip a task that was started/stopped out of band while queued.
                if qt.task_id in self.running_tasks:
                    continue
                try:
                    await self._start_build_unit(
                        task_id=qt.task_id,
                        project_path=qt.project_path,
                        spec_id=qt.spec_id,
                        auto_continue=qt.auto_continue,
                        base_branch=qt.base_branch,
                        mode=qt.mode,
                        force=qt.force,
                        user_id=qt.user_id,
                        stop_after_planning=qt.stop_after_planning,
                        parallel=qt.parallel,
                        workers=qt.workers,
                    )
                    await self._show_started(qt.task_id, qt.project_path, qt.spec_id)
                    _log.info(
                        "[AgentService] Dequeued + started %s (%d running, %d queued)",
                        qt.task_id,
                        len(self.running_tasks),
                        len(self._task_queue),
                    )
                except Exception:  # noqa: BLE001 - one bad spawn must not stall the queue
                    _log.exception(
                        "[AgentService] failed to start queued task %s — dropping",
                        qt.task_id,
                    )
                    await self._show_start_failed(
                        qt.task_id,
                        qt.project_path,
                        qt.spec_id,
                        _only_left_queue(qt.project_path, qt.spec_id, False),
                    )

    async def _drain_queue_durable(self) -> None:
        """Promote queued builds into freed slots via the durable store (#668).

        The store's ``drain`` runs the same SELECT ... FOR UPDATE + advisory
        lock as ``admit``, so a finishing build in this replica and a fresh
        admit in another can't both claim the freed slot. Each promoted row
        comes back already flipped to ``running`` in Postgres; we then spawn the
        local subprocess. A spawn failure frees the durable slot (marks the row
        failed) so a slot is never leaked. Never raises (monitor teardown path).
        """
        cap = self._concurrency_cap()
        try:
            promoted = await self._store().drain(cap)
        except Exception:  # noqa: BLE001 - drain must not break the exit monitor
            _log.exception("[AgentService] durable drain failed")
            return

        for task_id, spawn_args in promoted:
            # Skip a row we already run locally (a restart-recovery row, or a
            # task started out of band) — the store flipped it to running but
            # this replica owns the live subprocess.
            if task_id in self.running_tasks:
                continue
            try:
                await self._start_build_unit(
                    task_id=task_id,
                    project_path=Path(spawn_args.project_path),
                    spec_id=spawn_args.spec_id,
                    auto_continue=spawn_args.auto_continue,
                    base_branch=spawn_args.base_branch,
                    mode=spawn_args.mode,
                    force=spawn_args.force,
                    user_id=spawn_args.user_id,
                    stop_after_planning=spawn_args.stop_after_planning,
                    parallel=spawn_args.parallel,
                    workers=spawn_args.workers,
                )
                await self._show_started(
                    task_id, Path(spawn_args.project_path), spawn_args.spec_id
                )
                _log.info(
                    "[AgentService] Dequeued + started %s (durable store)",
                    task_id,
                )
            except Exception:  # noqa: BLE001 - one bad spawn must not stall the queue
                _log.exception(
                    "[AgentService] failed to start queued task %s — "
                    "freeing durable slot",
                    task_id,
                )
                to_backlog = _only_left_queue(
                    Path(spawn_args.project_path),
                    spawn_args.spec_id,
                    spawn_args.stop_after_planning,
                )
                try:
                    # The board overlay shows a ``failed`` row as errors, also
                    # over a Backlog card; ``stuck`` it leaves alone (#2476).
                    await self._store().mark_terminal(
                        task_id,
                        "stuck" if to_backlog else "failed",
                        error="spawn failed on dequeue",
                    )
                except Exception:  # noqa: BLE001
                    _log.exception(
                        "[AgentService] could not free durable slot for %s",
                        task_id,
                    )
                await self._show_start_failed(
                    task_id,
                    Path(spawn_args.project_path),
                    spawn_args.spec_id,
                    to_backlog,
                )
                # A planner that could not start counts as a failed one (#2422).
                from .delegation_runner import continue_delegation  # noqa: PLC0415

                await continue_delegation(
                    task_id, failed="the planner could not be started"
                )
