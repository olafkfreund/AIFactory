"""Task queue draining + durable admission — QueueMixin (#703).

The queue/admission methods (_mark_task_queued, _drain_queue,
_drain_queue_durable), lifted out of the AgentService god-class into a mixin
(see #703 / #704 for the pattern). AgentService inherits this mixin; methods run
as bound methods via the MRO.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Any

from factory_common.logsafe import sanitize_log

from server.project_registry import load_projects
from server.specpath import spec_dir_for

from ..websockets.events import emit_task_status
from . import task_control

if TYPE_CHECKING:
    from collections.abc import Callable

_log = logging.getLogger(__name__)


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

    if TYPE_CHECKING:
        # Attributes/methods provided by the concrete host (AgentService) and
        # sibling mixins; declared so mypy resolves the self.* refs (#703 pattern).
        _admission_lock: Any
        running_tasks: dict[str, Any]
        _store_enabled: bool
        _task_queue: Any
        _concurrency_cap: Callable[..., Any]
        _spawn_task_execution: Callable[..., Any]
        _start_build_unit: Callable[..., Any]
        _store: Callable[..., Any]

    async def _mark_task_queued(
        self, task_id: str, project_path: Path, spec_id: str
    ) -> None:
        """Persist + emit the ``queued`` status for a parked build (#668)."""
        spec_dir = spec_dir_for(project_path, spec_id)
        try:
            task_control.write_control(
                spec_dir,
                status="queued",
                clear_review_reason=True,
                updated_by="web_server",
            )
        except OSError as e:
            _log.warning(
                "[AgentService] could not persist queued status for %s: %s",
                sanitize_log(task_id),
                sanitize_log(e),
            )
        await self._announce(task_id, "queued")

    async def _announce(self, task_id: str, status: str) -> None:
        """Tell open pages; a failed emit never breaks the queue."""
        try:
            await emit_task_status(task_id, status)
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
                    await self._announce(qt.task_id, "in_progress")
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
                await self._announce(task_id, "in_progress")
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
                try:
                    await self._store().mark_terminal(
                        task_id, "failed", error="spawn failed on dequeue"
                    )
                except Exception:  # noqa: BLE001
                    _log.exception(
                        "[AgentService] could not free durable slot for %s",
                        task_id,
                    )
                # A planner that could not start counts as a failed one (#2422).
                from .delegation_runner import continue_delegation  # noqa: PLC0415

                await continue_delegation(task_id)
