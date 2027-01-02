"""Durable, multi-replica-safe job-state store (RFC-0016 #668).

Backs AIFactory's admission cap + FIFO queue + running set with Postgres so
they survive a web-server restart and stay consistent across control-plane
replicas, conforming to ``apis/job-state.schema.json`` (``service="aifactory"``,
``kind="build"``) and ``apis/concurrency-conventions.md`` in the Factory hub.

The two operations that must not race across replicas — granting a slot
(``admit``) and filling a freed slot (``drain``) — run inside a single
transaction that takes a ``SELECT ... FOR UPDATE`` over this service's active
(``queued``/``running``) rows. On Postgres an additional per-service
transaction advisory lock (``pg_advisory_xact_lock``) serialises admissions so
two replicas inserting *brand-new* ``job_id`` rows can't both observe the same
free slot before either row exists. The result: the live ``running`` count is
read under the lock, so concurrent admits can never exceed ``MAX_CONCURRENT_TASKS``
and the ``job_id`` primary key prevents double-starting the same job.

Fallback: when ``DATABASE_URL`` is unset the caller keeps its in-memory
cap/queue (single-pod dev) and logs that it is not multi-replica safe — this
store is never constructed in that mode (see ``store_enabled``).
"""

from __future__ import annotations

import asyncio
import os
import socket
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, text

SERVICE = "aifactory"
KIND = "build"
# #1705: on Kubernetes HOSTNAME is the pod name; BOOT_ID changes on every container restart.
POD_NAME = os.environ.get("HOSTNAME", "").strip() or socket.gethostname()
BOOT_ID = uuid.uuid4().hex

# Canonical lifecycle states (subset AIFactory uses) from status-taxonomy.json.
# #1606: the worker_ref ``kind`` a granted-but-unclaimed slot carries. ``admit``
# runs before any backend is chosen, so it must not name one: it used to stamp
# "subprocess", which is indistinguishable from a live subprocess build, so a
# dispatch that crashed before ``set_worker_ref`` left a ``running`` row that no
# reaper could safely touch and that held its concurrency slot forever.
# ``mark_running`` still writes "subprocess" — that is the subprocess path
# declaring ITSELF — and the kubejob backend writes "k8s-job". Only "pending"
# means "nobody has claimed this yet", which is what makes it reapable.
_KIND_PENDING = "pending"

ACTIVE_STATES = ("queued", "running")

# #2489: a fixer's claim on a task is a row of its own. The other ``service``
# keeps it out of the cap, the queue, the reapers and the restart rebuild.
_FIXER_SERVICE = "aifactory-fixer"

# Stable 64-bit key for the per-service admission advisory lock (Postgres).
# Arbitrary constant — only its uniqueness within the deployment matters.
_ADVISORY_LOCK_KEY = 0x0A1FAC700668  # "AIFAC...668"


def store_enabled() -> bool:
    """True when a real shared Postgres is configured via ``DATABASE_URL``.

    Per the concurrency conventions the durable store is used only when
    ``DATABASE_URL`` is set. An unset (or whitespace-only) value means
    single-pod dev → in-memory fallback. The default SQLite dev DB does NOT
    enable the store because it is pod-local and not multi-replica safe.
    """
    return bool(os.environ.get("DATABASE_URL", "").strip())


def _fixer_id(job_id: str) -> str:
    return f"fixer:{job_id}"


def _claim_live(row: Any) -> bool:
    """True while the claim's holder still renews it."""
    if row is None:
        return False
    until = (row.admission or {}).get("expires_at", "")
    return bool(until > (_iso(_now()) or ""))


def _now() -> datetime:
    # Naive UTC to match the rest of the schema's DateTime columns (the tables
    # use ``TIMESTAMP WITHOUT TIME ZONE`` + ``func.now()``); asyncpg rejects a
    # tz-aware value bound to a naive column. ISO strings in the ``admission``
    # JSON still carry the UTC instant.
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(dt: datetime | None) -> str | None:
    # Emit an explicit-UTC ISO 8601 string for the admission JSON timestamps
    # (the column value stays naive; this is just the JSON representation).
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC).isoformat()


@dataclass
class SpawnArgs:
    """The args needed to (re)spawn a build — persisted in ``spawn_args``.

    Mirrors the queued-build payload so a row promoted from ``queued`` (on
    drain) or reconstructed after a restart spawns identically to one admitted
    immediately. ``project_path`` is stored as a string for JSON portability.
    """

    project_path: str
    spec_id: str
    auto_continue: bool = True
    base_branch: str | None = None
    mode: str | None = "full"
    force: bool = False
    user_id: str = ""
    stop_after_planning: bool = False
    parallel: bool | None = None
    workers: int | None = None

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> SpawnArgs:
        fields = {
            "project_path",
            "spec_id",
            "auto_continue",
            "base_branch",
            "mode",
            "force",
            "user_id",
            "stop_after_planning",
            "parallel",
            "workers",
        }
        return cls(**{k: v for k, v in data.items() if k in fields})


class JobStateStore:
    """Postgres-backed admission/queue/running store for AIFactory builds."""

    def __init__(self, session_factory: Any = None) -> None:
        if session_factory is None:
            # Lazy import keeps non-DB code paths (CLI, in-memory tests) clean.
            from ..database.engine import async_session_factory

            session_factory = async_session_factory
        self._session_factory = session_factory

    # -- internal helpers ---------------------------------------------------

    async def _maybe_advisory_lock(self, session: Any) -> None:
        """Take the per-service admission advisory lock on Postgres.

        No-op on SQLite (tests / dev) where there are no advisory locks and a
        single connection already serialises writers. The lock is released
        automatically at transaction end (``pg_advisory_xact_lock``).
        """
        if session.bind.dialect.name == "postgresql":
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:k)"),
                {"k": _ADVISORY_LOCK_KEY},
            )

    async def _lock_active_rows(self, session: Any) -> None:
        """``SELECT ... FOR UPDATE`` this service's active rows.

        Locks every ``queued``/``running`` row so a concurrent admit/drain in
        another replica blocks until this transaction commits — the live count
        we read next is therefore authoritative. ``FOR UPDATE`` is skipped on
        SQLite (unsupported), which is fine: SQLite is single-writer.
        """
        from ..database.models import JobState

        stmt = (
            select(JobState.job_id)
            .where(
                JobState.service == SERVICE,
                JobState.lifecycle_state.in_(ACTIVE_STATES),
            )
            .order_by(JobState.created_at)
        )
        if session.bind.dialect.name != "sqlite":
            stmt = stmt.with_for_update()
        await session.execute(stmt)

    async def _count_running(self, session: Any) -> int:
        from ..database.models import JobState

        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(JobState)
                    .where(
                        JobState.service == SERVICE,
                        JobState.lifecycle_state == "running",
                    )
                )
            ).scalar_one()
        )

    async def _queue_size(self, session: Any) -> int:
        from ..database.models import JobState

        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(JobState)
                    .where(
                        JobState.service == SERVICE,
                        JobState.lifecycle_state == "queued",
                    )
                )
            ).scalar_one()
        )

    # -- public API ---------------------------------------------------------

    async def admit(
        self,
        job_id: str,
        spawn_args: SpawnArgs,
        cap: int,
        correlation_key: str | None = None,
        on_park: Callable[[], None] | None = None,
    ) -> str:
        """Grant a slot or queue the job — atomic across replicas.

        Returns ``"started"`` (a slot was granted; the row is ``running``) or
        ``"queued"`` (at the cap; the row is ``queued`` FIFO). Raises
        ``ValueError`` if the same ``job_id`` is already active (→ HTTP 409),
        preserving the per-task guard.

        ``cap <= 0`` means unlimited (back-compat). The decision uses the live
        ``running`` count read under the advisory lock + ``FOR UPDATE``.

        ``on_park`` runs for a queued row before the commit, so no drain or stop
        can see the row yet (#2476). It raising rolls the admission back.
        """
        from ..database.models import JobState

        async with self._session_factory() as session:
            async with session.begin():
                await self._maybe_advisory_lock(session)
                await self._lock_active_rows(session)

                existing = await session.get(JobState, job_id)
                if existing is not None and existing.lifecycle_state in ACTIVE_STATES:
                    raise ValueError(
                        f"Task {job_id} is already {existing.lifecycle_state}"
                    )

                if _claim_live(await session.get(JobState, _fixer_id(job_id))):
                    raise ValueError(f"Task {job_id} has a fixer working")

                running = await self._count_running(session)
                grant = cap <= 0 or running < cap
                now = _now()

                if grant:
                    admission = {
                        "enqueued_at": None,
                        "queue_position": None,
                        "started_at": _iso(now),
                    }
                    lifecycle = "running"
                else:
                    admission = {
                        "enqueued_at": _iso(now),
                        "queue_position": await self._queue_size(session),
                        "started_at": None,
                    }
                    lifecycle = "queued"

                if existing is None:
                    session.add(
                        JobState(
                            job_id=job_id,
                            correlation_key=correlation_key,
                            service=SERVICE,
                            kind=KIND,
                            lifecycle_state=lifecycle,
                            phase="coding" if grant else None,
                            attempt=1,
                            admission=admission,
                            worker_ref={"kind": _KIND_PENDING} if grant else None,
                            spawn_args=spawn_args.to_json(),
                        )
                    )
                else:
                    # Re-admit a previously-terminal job_id (e.g. a manual
                    # restart of a finished/failed build): reset it cleanly.
                    existing.correlation_key = (
                        correlation_key or existing.correlation_key
                    )
                    existing.lifecycle_state = lifecycle
                    existing.phase = "coding" if grant else None
                    existing.admission = admission
                    existing.worker_ref = {"kind": _KIND_PENDING} if grant else None
                    existing.spawn_args = spawn_args.to_json()
                    existing.result = None
                    existing.error = None
                    existing.ended_at = None

                if not grant and on_park:
                    await asyncio.to_thread(on_park)

                return "started" if grant else "queued"

    async def claim_fixer(self, job_id: str, token: str, ttl: float) -> bool:
        """Claim ``job_id``'s worktree for a fixer, atomic against ``admit``.

        False when a build is queued or running, or another claim is live.
        """
        from server.database.models import JobState  # noqa: PLC0415

        async with self._session_factory() as session, session.begin():
            await self._maybe_advisory_lock(session)
            await self._lock_active_rows(session)
            build = await session.get(JobState, job_id)
            if build is not None and build.lifecycle_state in ACTIVE_STATES:
                return False
            row = await session.get(JobState, _fixer_id(job_id))
            if _claim_live(row):
                return False
            if row is None:
                row = JobState(
                    job_id=_fixer_id(job_id),
                    service=_FIXER_SERVICE,
                    kind="fixer",
                    lifecycle_state="running",
                    attempt=1,
                )
                session.add(row)
            expires = _iso(_now() + timedelta(seconds=ttl))
            row.admission = {"token": token, "expires_at": expires}
            return True

    async def renew_fixer(self, job_id: str, token: str, ttl: float) -> bool:
        """Push the claim's expiry out. False when it is no longer ours."""
        from server.database.models import JobState  # noqa: PLC0415

        async with self._session_factory() as session, session.begin():
            row = await session.get(JobState, _fixer_id(job_id), with_for_update=True)
            if row is None or (row.admission or {}).get("token") != token:
                return False
            expires = _iso(_now() + timedelta(seconds=ttl))
            row.admission = {"token": token, "expires_at": expires}
            return True

    async def release_fixer(self, job_id: str, token: str) -> None:
        from server.database.models import JobState  # noqa: PLC0415

        async with self._session_factory() as session, session.begin():
            row = await session.get(JobState, _fixer_id(job_id), with_for_update=True)
            if row is not None and (row.admission or {}).get("token") == token:
                await session.delete(row)

    async def fixer_claimed(self, job_id: str) -> bool:
        from server.database.models import JobState  # noqa: PLC0415

        async with self._session_factory() as session:
            return _claim_live(await session.get(JobState, _fixer_id(job_id)))

    async def mark_running(self, job_id: str) -> None:
        """Claim a still-running slot for this pod's subprocess build.

        Deliberately the one place that stamps ``subprocess``: this is the
        subprocess path declaring itself, which is what distinguishes it from a
        slot nobody has claimed (``_KIND_PENDING``) — see that constant (#1606).
        """
        from ..database.models import JobState

        async with self._session_factory() as session:
            async with session.begin():
                row = await session.get(JobState, job_id, with_for_update=True)
                if row is None or row.lifecycle_state != "running":
                    return
                row.lifecycle_state = "running"
                row.phase = "coding"
                row.worker_ref = {
                    "kind": "subprocess",
                    "pod": POD_NAME,
                    "boot": BOOT_ID,
                }
                adm = dict(row.admission or {})
                adm.setdefault("started_at", _iso(_now()))
                row.admission = adm

    async def drain(self, cap: int) -> list[tuple[str, SpawnArgs]]:
        """Promote queued jobs FIFO into freed slots — atomic across replicas.

        Returns ``(job_id, SpawnArgs)`` for each job promoted to ``running``,
        in FIFO order, so the caller can spawn them. Runs under the same
        advisory lock + ``FOR UPDATE`` as ``admit`` so a finishing build in one
        replica and a fresh admit in another can't both claim the same slot.
        """
        from ..database.models import JobState

        promoted: list[tuple[str, SpawnArgs]] = []
        async with self._session_factory() as session:
            async with session.begin():
                await self._maybe_advisory_lock(session)
                await self._lock_active_rows(session)

                running = await self._count_running(session)
                free = (cap - running) if cap > 0 else 1_000_000
                if free <= 0:
                    return []

                queued = (
                    (
                        await session.execute(
                            select(JobState)
                            .where(
                                JobState.service == SERVICE,
                                JobState.lifecycle_state == "queued",
                            )
                            .order_by(JobState.created_at)
                            .limit(free)
                        )
                    )
                    .scalars()
                    .all()
                )
                for row in queued:
                    row.lifecycle_state = "running"
                    row.phase = "coding"
                    row.worker_ref = {"kind": _KIND_PENDING}
                    adm = dict(row.admission or {})
                    adm["started_at"] = _iso(_now())
                    adm["queue_position"] = None
                    row.admission = adm
                    promoted.append(
                        (row.job_id, SpawnArgs.from_json(row.spawn_args or {}))
                    )
        return promoted

    async def mark_terminal(
        self,
        job_id: str,
        lifecycle_state: str,
        *,
        result: dict[str, Any] | None = None,
        error: str | None = None,
        usage: dict[str, Any] | None = None,
        service_status: str | None = None,
        run_id: str | None = None,
    ) -> bool:
        """Record a terminal transition (done/failed/stuck/review).

        With ``run_id`` only a row that still runs that run's Job is changed
        (#2666): another server may have ended it, and a new start taken the row.
        False when nothing was written.

        Frees the slot by moving the row out of ``running``. Idempotent: a
        second terminal write for the same job_id is harmless. Enforces the
        never-overclaim rule — ``failed``/``stuck`` carry an ``error``.
        """
        from ..database.models import JobState

        if lifecycle_state in ("failed", "stuck") and not error:
            error = "build failed (no detail captured)"

        async with self._session_factory() as session:
            async with session.begin():
                # Row lock: remove_finished may delete it under us (#2500).
                row = await session.get(JobState, job_id, with_for_update=True)
                if row is None:
                    return False
                ref = row.worker_ref or {}
                if run_id and (
                    row.lifecycle_state != "running"
                    or ref.get("kind") != "k8s-job"
                    or ref.get("run_id", run_id) != run_id
                ):
                    return False
                row.lifecycle_state = lifecycle_state
                if result is not None:
                    row.result = result
                if error is not None:
                    row.error = error
                if usage is not None:
                    row.usage = usage
                if service_status is not None:
                    row.service_status = service_status
                if lifecycle_state in ("done", "failed", "stuck"):
                    row.ended_at = _now()
                return True

    async def set_worker_ref(self, job_id: str, worker_ref: dict[str, Any]) -> None:
        """Record the execution-unit reference for a job (RFC-0016 #671).

        Used by the kubejob build backend after it creates the k8s Job, so the
        reconcile-by-poll + reaper loops can find the Job (namespace + job_name)
        for a ``running`` row. No-op when the row is gone.
        """
        from ..database.models import JobState

        async with self._session_factory() as session:
            async with session.begin():
                # Row lock: remove_finished may delete it under us (#2500).
                row = await session.get(JobState, job_id, with_for_update=True)
                if row is not None:
                    row.worker_ref = worker_ref
                    # #1628: a row carrying a live k8s-job ref is running, and
                    # saying so here is what keeps the two facts from
                    # disagreeing. On the /start path the spec-creation
                    # subprocess exits and marks the task terminal, then the
                    # build dispatches its Job and lands here — so without this
                    # the row ends up with a live Job reference AND `done`.
                    # `get_active_kubejobs` selects on `running`, so that build
                    # was invisible to reconcile, the reaper, the #1249 review
                    # re-drive, streamer cancellation and credential release for
                    # its whole life. Measured: Job active, row done, for 10+
                    # minutes.
                    #
                    # _KIND_PENDING is deliberately excluded: that stamp means a
                    # granted slot nobody has claimed (#1606), not a running one.
                    if worker_ref.get("kind") == "k8s-job":
                        row.lifecycle_state = "running"
                        row.ended_at = None

    async def get_state(self, job_id: str) -> dict[str, Any] | None:
        """Read a job-state row's salient fields (reconcile-by-poll, #671).

        Returns ``None`` when the row is absent. Used by the kubejob backend's
        polling reconcile to detect a terminal transition the Job wrote (so a
        missed completion event never strands the control plane).
        """
        from ..database.models import JobState

        async with self._session_factory() as session:
            row = await session.get(JobState, job_id)
            if row is None:
                return None
            return {
                "job_id": row.job_id,
                "lifecycle_state": row.lifecycle_state,
                "worker_ref": dict(row.worker_ref or {}),
                "result": row.result,
                "error": row.error,
                "updated_at": row.updated_at,
            }

    async def get_active_kubejobs(self) -> list[dict[str, Any]]:
        """Active (``running``) rows the k8s-Job reaper owns (#671, #1606).

        Returns ``{job_id, job_name, namespace, updated_at}`` for each running
        build executed as a k8s Job, so the reaper can check whether the Job
        still exists / has exceeded its deadline and, if it vanished without a
        terminal write, mark the row failed (never strand a build).

        Rows stamped ``_KIND_PENDING`` are included too, with ``job_name`` and
        ``namespace`` as ``None``. Dispatch creates the Job and only then writes
        the ref, so a crash between the two leaves a granted slot nobody claimed.
        Such a row was skipped here, the reaper never saw it, and every other
        reaper read its ``running`` state as proof of life — a permanent, silent
        loss of capacity (#1606). The reaper rebuilds the deterministic Job name
        and asks the API rather than assuming the Job is absent.

        ``subprocess`` rows are still skipped: that stamp means the subprocess
        path claimed the slot, and reaping a live build is the one outcome worse
        than leaking one.
        """
        from ..database.models import JobState

        out: list[dict[str, Any]] = []
        async with self._session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(JobState).where(
                            JobState.service == SERVICE,
                            JobState.lifecycle_state == "running",
                        )
                    )
                )
                .scalars()
                .all()
            )
            for row in rows:
                ref = dict(row.worker_ref or {})
                if ref.get("kind") not in ("k8s-job", _KIND_PENDING):
                    continue
                out.append(
                    {
                        "job_id": row.job_id,
                        "job_name": ref.get("job_name"),
                        "namespace": ref.get("namespace"),
                        "updated_at": row.updated_at,
                    }
                )
        return out

    async def get_running_subprocess_rows(self) -> list[dict[str, Any]]:
        """Return running subprocess claims, including legacy unstamped owners."""
        from ..database.models import JobState  # noqa: TID252, PLC0415

        out: list[dict[str, Any]] = []
        async with self._session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(JobState).where(
                            JobState.service == SERVICE,
                            JobState.lifecycle_state == "running",
                        )
                    )
                )
                .scalars()
                .all()
            )
            for row in rows:
                ref = row.worker_ref or {}
                if ref.get("kind") == "subprocess":
                    out.append(
                        {
                            "job_id": row.job_id,
                            "pod": ref.get("pod"),
                            "boot": ref.get("boot"),
                        }
                    )
        return out

    async def fail_subprocess_row(
        self, job_id: str, pod: str, boot: str, error: str
    ) -> bool:
        """Fail a subprocess claim only while its exact owner still holds it."""
        from ..database.models import JobState  # noqa: TID252, PLC0415

        async with self._session_factory() as session, session.begin():
            row = await session.get(JobState, job_id, with_for_update=True)
            if row is None or row.lifecycle_state != "running":
                return False
            ref = row.worker_ref or {}
            if (
                ref.get("kind") != "subprocess"
                or ref.get("pod") != pod
                or ref.get("boot") != boot
            ):
                return False
            row.lifecycle_state = "failed"
            row.error = error
            row.ended_at = _now()
            return True

    async def increment_attempt(self, job_id: str) -> None:
        """Bump the RFC-0008 failover/restart attempt counter."""
        from ..database.models import JobState

        async with self._session_factory() as session:
            async with session.begin():
                row = await session.get(JobState, job_id)
                if row is not None:
                    row.attempt = (row.attempt or 1) + 1

    async def remove_queued(self, job_id: str) -> bool:
        """Remove a parked (queued) job so it never auto-starts. Returns True
        when a queued row was removed (the stop-a-queued-task path)."""
        from ..database.models import JobState

        # One conditional statement: a drain promoting the row at the same
        # moment must not have its running row deleted (#2434).
        async with self._session_factory() as session, session.begin():
            deleted = await session.execute(
                delete(JobState)
                .where(
                    JobState.job_id == job_id,
                    JobState.lifecycle_state == "queued",
                )
                .returning(JobState.job_id)
            )
            return deleted.first() is not None

    async def remove_finished(self, job_id: str) -> bool:
        """Drop the row of a finished run, so the task list stops reading it
        (#2500). A queued or running row is never touched."""
        from ..database.models import JobState  # noqa: PLC0415, TID252 - as siblings

        async with self._session_factory() as session, session.begin():
            # admit() reads this row without a row lock and then updates it.
            await self._maybe_advisory_lock(session)
            deleted = await session.execute(
                delete(JobState)
                .where(
                    JobState.job_id == job_id,
                    JobState.lifecycle_state.in_(("done", "failed")),
                )
                .returning(JobState.job_id)
            )
            return deleted.first() is not None

    async def is_running(self, job_id: str) -> bool:
        return await self._has_state(job_id, "running")

    async def is_queued(self, job_id: str) -> bool:
        return await self._has_state(job_id, "queued")

    async def _has_state(self, job_id: str, state: str) -> bool:
        from ..database.models import JobState

        async with self._session_factory() as session:
            row = await session.get(JobState, job_id)
            return row is not None and row.lifecycle_state == state

    async def get_running_job_ids(self) -> list[str]:
        return await self._job_ids_in("running")

    async def get_queued_job_ids(self) -> list[str]:
        """Queued job_ids in FIFO (enqueue) order."""
        return await self._job_ids_in("queued")

    async def _job_ids_in(self, state: str) -> list[str]:
        from ..database.models import JobState

        async with self._session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(JobState.job_id)
                        .where(
                            JobState.service == SERVICE,
                            JobState.lifecycle_state == state,
                        )
                        .order_by(JobState.created_at)
                    )
                )
                .scalars()
                .all()
            )
            return list(rows)

    async def reconstruct(self) -> dict[str, list[tuple[str, SpawnArgs]]]:
        """Rebuild in-flight state after a control-plane restart.

        Returns ``{"running": [...], "queued": [...]}`` of ``(job_id,
        SpawnArgs)`` for this service's active rows, FIFO. A fresh replica calls
        this on boot so the admission cap/queue reflect Postgres rather than an
        empty in-memory dict (concurrency conventions §1 durability rule).
        """
        from ..database.models import JobState

        out: dict[str, list[tuple[str, SpawnArgs]]] = {
            "running": [],
            "queued": [],
        }
        async with self._session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(JobState)
                        .where(
                            JobState.service == SERVICE,
                            JobState.lifecycle_state.in_(ACTIVE_STATES),
                        )
                        .order_by(JobState.created_at)
                    )
                )
                .scalars()
                .all()
            )
            for row in rows:
                out[row.lifecycle_state].append(
                    (row.job_id, SpawnArgs.from_json(row.spawn_args or {}))
                )
        return out
