"""The project registry's DB store (#2157, Factory#3857 phase 1).

``project_registry.load_projects()/save_projects()`` keep their dict shape, but
the rows now live in the ``projects`` table, the only store. ``projects.json``
is read exactly once, by :func:`import_projects_json`, and written only by
:func:`export_projects_json` (the rollback path).

The engine is async-only and the ~40 callers are sync (some inside a running
loop), so this module owns a daemon thread with its own event loop and its own
small engine; sync calls block on a future, async callers use the ``a*`` twins.
Always the same loop, so asyncpg connections are never shared across loops.

Row mapping: ``slug``, ``repo_identity``, ``team_id``, ``org_id`` are columns;
everything else in a legacy entry (settings, tokens, queue, unknown keys) is
kept whole as JSON in ``projects.settings_json`` so import/export is lossless.

``save_projects`` is upsert-only and writes only entries that changed since
:func:`load_projects` returned them, so a handler saving a stale copy of a
project it did not touch cannot overwrite a concurrent update. Removal is the
explicit :func:`archive_project`.

``python -m server.project_store export`` and ``import [--overwrite]`` are the
rollback / roll-forward commands for a stopped service.
"""

# ruff: noqa: T201 - the rollback CLI prints its result
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import subprocess
import threading
import uuid
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from sqlalchemy import JSON, cast, delete, event, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from server.config import get_settings
from server.database import engine as _db_engine
from server.database.models import (
    AuditLog,
    Base,
    Organization,
    Project,
    ProjectRepository,
    Team,
    User,
)
from server.db_pool import pool_kwargs
from server.paths import atomic_write_secret_json
from server.project_identity import (
    derive_slug,
    normalize_repo_identity,
    unique_slug,
    validate_slug,
)
from server.repo_ref import RepoRef, parse_repo_ref
from server.tenancy import DEFAULT_ORG_ID
from server.utils.subprocess_env import child_env

logger = logging.getLogger(__name__)

T = TypeVar("T")

# columns, or (``repositories``) rows of their own: never in ``settings_json``
_IDENTITY_KEYS = ("slug", "team_id", "repo_identity", "org_id", "repositories")
_CALL_TIMEOUT = 10  # seconds a sync caller waits for the registry thread
_IMPORTED_SUFFIX = ".imported"
_ATTEMPTS = 3  # commit retries when a concurrent create takes a derived slug
_BACKFILL_LOCK_KEY = 2194_0001  # pg advisory lock: one bulk run at a time
_CONFLICT_ACTION = "project_repo.conflict"
_REPO_IDENTITY_MAX = 512  # projects.repo_identity
_SECONDARY_ROLES = ("service", "lib", "docs", "infra")


class SlugConflictError(ValueError):
    """The requested slug is taken in the org, or is not a valid slug."""

    def __init__(self, message: str, *, invalid: bool = False) -> None:
        super().__init__(message)
        self.invalid = invalid


class RepoClaimConflictError(ValueError):
    """Another project of the org holds the repository."""


@dataclass(frozen=True)
class ProjectScope:
    org_id: str
    team_id: str | None
    tenant_id: str | None
    archived: bool = False


class ProjectScopeChangedError(ValueError):
    """The project no longer matches the authorized scope."""


class RepoRuleError(ValueError):
    """The repository change breaks a rule (primary, duplicate, conflict).

    ``message`` is one of this module's fixed texts, safe to show a caller.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


# --------------------------------------------------------------------------
# Configuration (tests point the store at a temp DB / data dir via configure()
# or the AIFACTORY_REGISTRY_URL / _DATA_DIR / _CREATE_SCHEMA environment)
# --------------------------------------------------------------------------

_cfg: dict[str, Any] = {"url": None, "create_schema": False, "data_dir": None}


def configure(
    url: str | None = None,
    *,
    create_schema: bool = False,
    data_dir: str | Path | None = None,
) -> None:
    """Point the store at ``url`` / ``data_dir`` (default: the app's own)."""
    reset()
    _cfg.update(url=url, create_schema=create_schema, data_dir=data_dir)


def _url() -> str:
    return (
        _cfg["url"]
        or os.environ.get("AIFACTORY_REGISTRY_URL")
        or _db_engine.DATABASE_URL
    )


def _create_schema() -> bool:
    # Tests only: production schema comes from alembic.
    return bool(
        _cfg["create_schema"] or os.environ.get("AIFACTORY_REGISTRY_CREATE_SCHEMA")
    )


def _projects_file() -> Path:
    base = (
        _cfg["data_dir"]
        or os.environ.get("AIFACTORY_REGISTRY_DATA_DIR")
        or get_settings().PROJECTS_DATA_DIR
    )
    return Path(base) / "projects.json"


# --------------------------------------------------------------------------
# The registry thread
# --------------------------------------------------------------------------

_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None
_engine: Any = None
_sessions: async_sessionmaker[AsyncSession] | None = None
_repo_lock_obj: asyncio.Lock | None = None


def _repo_lock() -> asyncio.Lock:
    """One repo change at a time per process; only ever used on the store loop."""
    global _repo_lock_obj  # noqa: PLW0603
    if _repo_lock_obj is None:
        _repo_lock_obj = asyncio.Lock()
    return _repo_lock_obj


def _ensure_loop() -> asyncio.AbstractEventLoop:
    global _loop  # noqa: PLW0603
    with _lock:
        if _loop is None:
            loop = asyncio.new_event_loop()
            threading.Thread(
                target=loop.run_forever, name="project-registry", daemon=True
            ).start()
            _loop = loop
        return _loop


def _submit(coro: Awaitable[T]) -> Any:
    return asyncio.run_coroutine_threadsafe(coro, _ensure_loop())  # type: ignore[arg-type]


def _run(coro: Awaitable[T], timeout: float = _CALL_TIMEOUT) -> T:
    """Run ``coro`` on the registry loop and wait (sync callers).

    On timeout the work is cancelled (its transaction rolls back), so a caller
    that was told "failed" never has the write land afterwards.
    """
    fut = _submit(coro)
    try:
        result: T = fut.result(timeout=timeout)
        return result
    except TimeoutError:
        fut.cancel()
        raise


async def _arun(coro: Awaitable[T]) -> T:
    """Same, without blocking the caller's event loop."""
    return await asyncio.wrap_future(_submit(coro))


async def _get_sessions() -> async_sessionmaker[AsyncSession]:
    global _engine, _sessions
    if _sessions is not None:
        return _sessions
    url = _url()
    kwargs = {} if url.startswith("sqlite") else pool_kwargs(url, "DBREG", 2, 2)
    eng = create_async_engine(
        url,
        pool_pre_ping=True,
        connect_args={"check_same_thread": False} if url.startswith("sqlite") else {},
        **kwargs,
    )
    if eng.dialect.name == "sqlite":
        event.listen(eng.sync_engine, "connect", _db_engine._enable_wal_mode)
    if _create_schema():
        models = (Organization, User, Team, Project, ProjectRepository, AuditLog)
        tables = [t.__table__ for t in models]
        async with eng.begin() as conn:
            await conn.run_sync(
                lambda c: Base.metadata.create_all(c, tables=tables)  # type: ignore[arg-type]
            )
    _engine, _sessions = eng, async_sessionmaker(eng, expire_on_commit=False)
    return _sessions


async def _dispose() -> None:
    global _engine, _sessions
    eng, _engine, _sessions = _engine, None, None
    if eng is not None:
        await eng.dispose()


def reset() -> None:
    """Drop the engine (tests, reconfiguration); the next call rebuilds it."""
    if _loop is not None and _engine is not None:
        with contextlib.suppress(Exception):
            _run(_dispose())


# --------------------------------------------------------------------------
# Row <-> dict
# --------------------------------------------------------------------------


def _dump(entry: dict[str, Any]) -> str:
    return json.dumps(entry, sort_keys=True, default=str)


def _to_dict(row: Project) -> dict[str, Any]:
    entry: dict[str, Any] = json.loads(row.settings_json) if row.settings_json else {}
    entry.setdefault("name", row.name)
    entry.setdefault("path", row.path)
    entry.update(
        org_id=row.org_id,
        slug=row.slug,
        team_id=row.team_id,
        repo_identity=row.repo_identity,
        repositories=list(getattr(row, "_repos", [])),
    )
    return entry


def _repo_dict(repo: ProjectRepository) -> dict[str, Any]:
    return {
        "id": repo.id,
        "provider": repo.provider,
        "instance": repo.instance,
        "namespace": repo.namespace,
        "default_branch": repo.default_branch,
        "role": repo.role,
        "primary": repo.primary_for is not None,
        "status": repo.status,
    }


def _repo_order() -> tuple[Any, ...]:
    """Primary first, then oldest."""
    return (
        ProjectRepository.primary_for.is_(None),
        ProjectRepository.created_at,
        ProjectRepository.id,
    )


async def _attach_repos(
    s: AsyncSession, rows: list[Project], org_id: str | None = None
) -> None:
    by_project: dict[str, list[dict[str, Any]]] = {row.id: [] for row in rows}
    orgs = {row.id: row.org_id for row in rows}
    query = select(ProjectRepository).order_by(*_repo_order())
    if org_id is not None:
        query = query.where(ProjectRepository.org_id == org_id)
    for repo in (await s.execute(query)).scalars():
        # two queries, so a project may move org between them: a row of
        # another org than the project read is never attached to it
        if orgs.get(repo.project_id) == repo.org_id:
            by_project[repo.project_id].append(_repo_dict(repo))
    for row in rows:
        row._repos = by_project[row.id]  # type: ignore[attr-defined]


class _Projects(dict[str, dict[str, Any]]):
    """``load_projects()`` result: remembers what it loaded so saves can diff."""

    _snap: dict[str, tuple[str, bool]]


def _wrap(rows: list[Project]) -> _Projects:
    out = _Projects()
    out._snap = {}
    for row in rows:
        out[row.id] = _to_dict(row)
        out._snap[row.id] = (_dump(out[row.id]), row.archived_at is not None)
    return out


# --------------------------------------------------------------------------
# Writes
# --------------------------------------------------------------------------


async def _ensure_org(s: AsyncSession, org_id: str) -> None:
    """Mirror ``seed_tenant_defaults`` so a project never fails the org FK."""
    if await s.get(Organization, org_id) is not None:
        return
    if await s.get(User, _db_engine.DEFAULT_USER_ID) is None:
        s.add(
            User(
                id=_db_engine.DEFAULT_USER_ID,
                email="default@localhost",
                name="Default User",
                password_hash="disabled",  # noqa: S106 - not a credential, login disabled
                role="user",
                is_active=False,
            )
        )
        await s.flush()
    slug = org_id
    if (
        await s.execute(select(Organization.id).where(Organization.slug == slug))
    ).first():
        slug = f"{org_id}-{uuid.uuid4().hex[:6]}"
    s.add(
        Organization(
            id=org_id,
            name=org_id,
            slug=slug,
            owner_id=_db_engine.DEFAULT_USER_ID,
            plan="free",
        )
    )
    await s.flush()


async def _default_team(s: AsyncSession, org_id: str) -> str:
    team_id = (
        await s.execute(
            select(Team.id).where(Team.org_id == org_id, Team.is_default.is_(True))
        )
    ).scalar()
    if team_id:
        return team_id
    team = Team(org_id=org_id, name="Default", slug="default", is_default=True)
    s.add(team)
    await s.flush()
    return team.id


def _git_remote_url(path: str) -> str | None:
    if not path or not Path(path).is_dir():
        return None
    try:
        out = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "-C", path, "remote", "get-url", "origin"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
            env=child_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return (out.stdout.strip() or None) if out.returncode == 0 else None


def _git_remote_identity(path: str) -> str | None:
    return normalize_repo_identity(_git_remote_url(path))


# --------------------------------------------------------------------------
# Repositories of a project (#2194)
# --------------------------------------------------------------------------


def _identity_of(repo: ProjectRepository) -> str | None:
    return normalize_repo_identity(f"https://{repo.instance}/{repo.namespace}")


async def _open_transaction(s: AsyncSession) -> None:
    """Make the savepoints that follow real ones on SQLite.

    The SQLite driver opens no transaction before a SAVEPOINT, so releasing it
    would commit and an outer rollback undo nothing. A write statement opens
    one (and takes the write lock, SQLite's stand-in for the row lock).
    """
    if s.get_bind().dialect.name == "sqlite":
        await s.execute(text("UPDATE projects SET id = id WHERE 0"))


async def _lock_project(s: AsyncSession, project_id: str) -> Project | None:
    """The project row as it is now, locked until the transaction ends.

    Every write that decides on a project's org or archived state reads it
    through here, so two pods (Postgres row lock) or two connections (SQLite
    write lock, taken first) cannot decide on a state the other is changing.
    """
    await _open_transaction(s)
    query = (
        select(Project)
        .where(Project.id == project_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await s.execute(query)).scalar_one_or_none()


async def _bulk_lock(s: AsyncSession) -> None:
    """One bulk run (overwrite import, backfill) at a time across pods.

    Both lock many project rows, in different orders; without this they could
    deadlock on Postgres.
    """
    if s.get_bind().dialect.name == "postgresql":
        await s.execute(
            text("SELECT pg_advisory_xact_lock(:k)"), {"k": _BACKFILL_LOCK_KEY}
        )


async def _claim_held(s: AsyncSession, org_id: str, match_key: str) -> bool:
    query = select(ProjectRepository.id).where(
        ProjectRepository.org_id == org_id,
        ProjectRepository.active_claim == match_key,
    )
    return (await s.execute(query)).first() is not None


async def _has_primary(s: AsyncSession, project_id: str) -> bool:
    query = select(ProjectRepository.id).where(
        ProjectRepository.primary_for == project_id
    )
    return (await s.execute(query)).first() is not None


async def _project_repos(s: AsyncSession, project_id: str) -> list[ProjectRepository]:
    query = (
        select(ProjectRepository)
        .where(ProjectRepository.project_id == project_id)
        .order_by(*_repo_order())
    )
    return list((await s.execute(query)).scalars().all())


async def _audit_conflict(
    s: AsyncSession, project: Project, repo: ProjectRepository, source: str
) -> None:
    from server.services.audit_service import log_audit_event  # noqa: PLC0415

    logger.warning(
        "Repository %s of project %s is in conflict (%s)",
        repo.match_key,
        project.id,
        source,
    )
    await log_audit_event(
        s,
        org_id=project.org_id,
        action=_CONFLICT_ACTION,
        resource_type="project_repository",
        resource_id=repo.id,
        details={
            "project_id": project.id,
            "match_key": repo.match_key,
            "source": source,
        },
    )


async def _claim_and_insert(  # noqa: PLR0913 - keyword-only facts of one repo row
    s: AsyncSession,
    project: Project,
    ref: RepoRef,
    *,
    role: str | None,
    default_branch: str | None,
    created_by: str | None,
    strict: bool,
    source: str,
) -> ProjectRepository:
    """Add ``ref`` to ``project``; a repo another project holds is a conflict."""
    project_id, org_id = project.id, project.org_id
    archived = project.archived_at is not None

    def new_row(**values: Any) -> ProjectRepository:
        return ProjectRepository(
            id=str(uuid.uuid4()),
            project_id=project_id,
            org_id=org_id,
            provider=ref.provider,
            instance=ref.instance,
            namespace=ref.namespace,
            match_key=ref.match_key,
            default_branch=default_branch,
            created_by=created_by,
            created_at=_now(),
            **values,
        )

    await _open_transaction(s)
    await s.flush()  # keep the savepoints below free of unrelated changes
    held = await _claim_held(s, org_id, ref.match_key)
    primary = not await _has_primary(s, project_id)
    while not held:
        repo = new_row(
            status="unresolved" if ref.provider == "unresolved" else "ok",
            active_claim=None if archived else ref.match_key,
            primary_for=project_id if primary else None,
            role="primary"
            if primary
            else (role if role in _SECONDARY_ROLES else "service"),
        )
        try:
            async with s.begin_nested():
                s.add(repo)
                await s.flush()
            return repo
        except IntegrityError:
            # SQLite reports columns and Postgres the constraint name: ask again
            if await _claim_held(s, org_id, ref.match_key):
                held = True
            elif primary and await _has_primary(s, project_id):
                primary = False
            else:
                raise
    if strict:
        raise RepoClaimConflictError(
            "Repository already belongs to another project in this organization"
        )
    repo = new_row(status="conflict", role="service")
    s.add(repo)
    await s.flush()
    await _audit_conflict(s, project, repo, source)
    return repo


async def _repo_source(
    entry: dict[str, Any], path: str | None, repo_identity: str | None
) -> tuple[RepoRef | None, str | None]:
    """The repo a project entry names and its clone branch.

    The original URL where one exists, because ``repo_identity`` lost the port.
    The folder's git remote is read only when ``path`` is given (a new project).
    """
    source = entry.get("clonedFrom")
    branch = entry.get("clonedBranch") if source else None
    if not source and path:
        source = await asyncio.to_thread(_git_remote_url, path)
    settings = entry.get("settings")
    hint = settings.get("gitProvider") if isinstance(settings, dict) else None
    ref = parse_repo_ref(
        source or repo_identity, provider_hint=hint, allow_userinfo=True
    )
    return ref, (str(branch)[:255] if branch else None)


async def _release_claims(s: AsyncSession, project_id: str) -> None:
    await s.execute(
        update(ProjectRepository)
        .where(ProjectRepository.project_id == project_id)
        .values(active_claim=None)
    )


async def _reclaim(s: AsyncSession, project: Project, source: str) -> None:
    """Re-claim a project's repos in its current org (reactivation, org move)."""
    await _open_transaction(s)
    repos = await _project_repos(s, project.id)
    for repo in repos:
        repo.org_id, repo.active_claim = project.org_id, None
    await s.flush()
    if project.archived_at is not None:
        return
    for repo in repos:  # primary first
        if repo.status == "conflict":
            continue
        claimed = not await _claim_held(s, project.org_id, repo.match_key)
        if claimed:
            try:
                async with s.begin_nested():
                    repo.active_claim = repo.match_key
                    await s.flush()
            except IntegrityError:
                claimed = False
                await s.refresh(repo)  # the rollback expired it
        if not claimed:
            repo.status, repo.active_claim = "conflict", None
            if repo.primary_for is not None:
                repo.primary_for, repo.role = None, "service"
            await s.flush()
            await _audit_conflict(s, project, repo, source)
    usable = [r for r in repos if r.status != "conflict"]
    if usable and not any(r.primary_for for r in usable):
        usable[0].primary_for, usable[0].role = project.id, "primary"
        project.repo_identity = _identity_of(usable[0])
        await s.flush()


def _row_scope(row: Project) -> ProjectScope:
    return ProjectScope(
        row.org_id,
        row.team_id,
        _to_dict(row).get("tenant_id"),
        row.archived_at is not None,
    )


async def _upsert(  # noqa: PLR0912, PLR0913, PLR0915 - one flow: identity, row, then repos
    s: AsyncSession,
    pid: str,
    entry: dict[str, Any],
    *,
    reactivate: bool = False,
    strict_repo_claim: bool = False,
    source: str = "create",
    loaded_scope: ProjectScope | None = None,
    authorized_scope: ProjectScope | None = None,
) -> None:
    """Insert or update one project; writes identity values back into ``entry``."""
    row = await _lock_project(s, pid)
    if loaded_scope is not None or authorized_scope is not None:
        current_scope = _row_scope(row) if row is not None else None
        if any(
            scope is not None and scope != current_scope
            for scope in (loaded_scope, authorized_scope)
        ):
            raise ProjectScopeChangedError(pid)
    new = row is None
    old_org = row.org_id if row else None
    was_archived = row is not None and row.archived_at is not None
    org_id = entry.get("org_id") or (row.org_id if row else None) or DEFAULT_ORG_ID
    await _ensure_org(s, org_id)

    wanted = entry.get("slug")
    if wanted is not None and (row is None or wanted != row.slug):
        if not validate_slug(wanted):
            raise SlugConflictError(f"Invalid slug {wanted!r}", invalid=True)
        taken = await s.execute(
            select(Project.id).where(
                Project.org_id == org_id, Project.slug == wanted, Project.id != pid
            )
        )
        if taken.first():
            raise SlugConflictError(
                f"Slug {wanted!r} is already used in this organization"
            )
        slug = wanted
    elif row is not None and row.slug:
        slug = row.slug
    else:
        used = set(
            (await s.execute(select(Project.slug).where(Project.org_id == org_id)))
            .scalars()
            .all()
        )
        base = derive_slug(entry.get("name") or Path(entry.get("path") or "").name)
        slug = unique_slug(base, {u for u in used if u})

    path = str(entry.get("path") or "")
    if row is not None and row.repos_backfilled_at is not None:
        # only repo operations change it now: an older copy of the project
        # must not put a former primary's identity back
        repo = row.repo_identity
    elif "repo_identity" in entry:
        repo = entry["repo_identity"]
    elif row is not None:
        repo = row.repo_identity
    else:
        repo = normalize_repo_identity(entry.get("clonedFrom")) or (
            await asyncio.to_thread(_git_remote_identity, path)
        )
    if repo and len(repo) > _REPO_IDENTITY_MAX:
        repo = None  # wider than the column: no identity rather than a failed save
    team_id = entry.get("team_id") or (row.team_id if row else None)
    # an exported id may name a team that no longer exists (schema rollback)
    if not team_id or await s.get(Team, team_id) is None:
        team_id = await _default_team(s, org_id)

    entry.update(org_id=org_id, slug=slug, repo_identity=repo, team_id=team_id)
    blob = _dump({k: v for k, v in entry.items() if k not in _IDENTITY_KEYS})
    name = str(entry.get("name") or Path(path).name or pid)
    if row is None:
        row = Project(id=pid, path=path[:1024], name=name[:255])
        s.add(row)
    row.org_id, row.name, row.path = org_id, name[:255], path[:1024]
    row.slug, row.repo_identity, row.team_id = slug, repo, team_id
    row.settings_json = blob
    if reactivate:
        row.archived_at = None
    if new:
        row.repos_backfilled_at = _now()
    await s.flush()

    if new:
        ref, branch = await _repo_source(entry, path, repo)
        entry["repositories"] = []
        if ref is not None:
            added = await _claim_and_insert(
                s,
                row,
                ref,
                role=None,
                default_branch=branch,
                created_by=None,
                strict=strict_repo_claim,
                source=source,
            )
            entry["repositories"] = [_repo_dict(added)]
    elif was_archived and reactivate:
        await _reclaim(s, row, "reactivate")
    elif old_org != org_id:
        await _reclaim(s, row, source)


async def _save(
    projects: dict[str, dict[str, Any]],
    *,
    strict_repo_claim: bool = False,
    authorized: dict[str, ProjectScope] | None = None,
) -> None:
    await _import_pending()
    sessions = await _get_sessions()
    snap = projects._snap if isinstance(projects, _Projects) else None
    # identity values are written back into the entries; a retry must derive them
    # again (the rolled-back team row, a taken slug), not treat them as requested
    original = {
        pid: {k: e[k] for k in _IDENTITY_KEYS if k in e}
        for pid, e in projects.items()
        if isinstance(e, dict)
    }
    for attempt in range(_ATTEMPTS):
        try:
            async with _repo_lock(), sessions() as s, s.begin():
                for pid, entry in projects.items():
                    if not isinstance(entry, dict):
                        continue
                    loaded_scope = None
                    if snap is not None and pid in snap:
                        saved, archived = snap[pid]
                        if saved == _dump(entry):
                            continue
                        previous = json.loads(saved)
                        loaded_scope = ProjectScope(
                            previous["org_id"],
                            previous["team_id"],
                            previous.get("tenant_id"),
                            archived,
                        )
                    elif snap is None:
                        row = await s.get(Project, pid)
                        # repo rows are not saved from here: leave them out
                        if row is not None and _dump(
                            {**_to_dict(row), "repositories": None}
                        ) == _dump({**entry, "repositories": None}):
                            continue
                    await _upsert(
                        s,
                        pid,
                        entry,
                        strict_repo_claim=strict_repo_claim,
                        loaded_scope=loaded_scope,
                        authorized_scope=authorized.get(pid) if authorized else None,
                    )
            return
        except IntegrityError:
            # a concurrent create took the derived slug: re-derive and retry
            if attempt == _ATTEMPTS - 1:
                raise
            for pid, keys in original.items():
                entry = projects[pid]
                for k in _IDENTITY_KEYS:
                    entry.pop(k, None)
                entry.update(keys)


async def _load(include_archived: bool = False) -> list[Project]:
    await _import_pending()
    sessions = await _get_sessions()
    async with sessions() as s:
        query = select(Project)
        if not include_archived:
            query = query.where(Project.archived_at.is_(None))
        rows = list((await s.execute(query)).scalars().all())
        await _attach_repos(s, rows)
        return rows


# --------------------------------------------------------------------------
# Import / export (projects.json is a one-off input and a rollback output)
# --------------------------------------------------------------------------


async def _import_file(file: Path, *, overwrite: bool = False) -> int:
    try:
        data = json.loads(file.read_text())
    except (OSError, ValueError):
        logger.warning("projects.json unreadable, not imported", exc_info=True)
        return 0
    if not isinstance(data, dict):
        logger.warning("projects.json is not an object, not imported")
        return 0
    sessions = await _get_sessions()
    count = 0
    async with _repo_lock(), sessions() as s, s.begin():
        await _bulk_lock(s)
        if overwrite:
            # first, so a project that replaces the holder of a repo can claim it
            await _open_transaction(s)
            stale = (
                (
                    await s.execute(
                        select(Project)
                        .where(Project.archived_at.is_(None))
                        .with_for_update()
                    )
                )
                .scalars()
                .all()
            )
            for row in stale:
                if row.id not in data:
                    row.archived_at = _now()
                    await _release_claims(s, row.id)
        for pid, entry in data.items():
            if not isinstance(entry, dict):
                continue
            if await s.get(Project, pid) is not None and not overwrite:
                continue
            await _upsert(s, pid, dict(entry), reactivate=overwrite, source="import")
            count += 1
    with contextlib.suppress(OSError):
        file.replace(file.with_name(file.name + _IMPORTED_SUFFIX))
    if count:
        logger.info("Imported %d project(s) from %s into the registry DB", count, file)
    return count


async def _import_pending() -> None:
    file = _projects_file()
    if file.exists():
        await _import_file(file)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def import_projects_json(
    path: str | Path | None = None, overwrite: bool = False
) -> int:
    """Import ``projects.json``: new ids only, unless ``overwrite`` (roll forward)."""
    # bulk command: every new project may probe its git remote
    return _run(
        _import_file(Path(path) if path else _projects_file(), overwrite=overwrite),
        timeout=600,
    )


async def aimport_pending() -> None:
    """Startup hook: import a leftover ``projects.json`` before serving."""
    await _arun(_import_pending())


def export_projects_json(path: str | Path | None = None) -> int:
    """Write the active projects to ``projects.json`` (rollback to the old release)."""
    target = Path(path) if path else _projects_file()
    projects = {pid: dict(p) for pid, p in load_projects().items()}
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_secret_json(target, projects)
    return len(projects)


async def _all_repositories() -> dict[str, list[dict[str, Any]]]:
    sessions = await _get_sessions()
    out: dict[str, list[dict[str, Any]]] = {}
    async with sessions() as s:
        query = select(ProjectRepository).order_by(
            ProjectRepository.project_id, *_repo_order()
        )
        for repo in (await s.execute(query)).scalars():
            row = {c.name: getattr(repo, c.name) for c in ProjectRepository.__table__.c}
            out.setdefault(repo.project_id, []).append(row)
    return out


def export_repositories_json(path: str | Path) -> int:
    """Write every repo row, of active and archived projects (rollback step 1)."""
    target = Path(path)
    data = json.loads(json.dumps(_run(_all_repositories()), default=str))
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_secret_json(target, data)
    return len(data)


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------


def load_projects() -> dict[str, dict[str, Any]]:
    """Active projects as ``{id: entry}`` (the legacy ``projects.json`` shape)."""
    return _wrap(_run(_load()))


async def aload_projects() -> dict[str, dict[str, Any]]:
    return _wrap(await _arun(_load()))


def save_projects(
    projects: dict[str, dict[str, Any]],
    *,
    strict_repo_claim: bool = False,
    authorized: dict[str, ProjectScope] | None = None,
) -> None:
    """Upsert the entries changed since they were loaded. Never removes."""
    _run(_save(projects, strict_repo_claim=strict_repo_claim, authorized=authorized))


async def asave_projects(
    projects: dict[str, dict[str, Any]],
    *,
    strict_repo_claim: bool = False,
    authorized: dict[str, ProjectScope] | None = None,
) -> None:
    await _arun(
        _save(projects, strict_repo_claim=strict_repo_claim, authorized=authorized)
    )


async def _archive(project_id: str, scope: ProjectScope) -> bool:
    sessions = await _get_sessions()
    async with _repo_lock(), sessions() as s, s.begin():
        row = await _lock_project(s, project_id)
        if row is None or row.archived_at is not None or _row_scope(row) != scope:
            raise ProjectScopeChangedError(project_id)
        row.archived_at = _now()
        await _release_claims(s, project_id)
        return True


def archive_project(project_id: str, *, scope: ProjectScope) -> bool:
    """Hide a project from every list and lookup. Row, id and slug stay."""
    return _run(_archive(project_id, scope))


async def aarchive_project(project_id: str, *, scope: ProjectScope) -> bool:
    return await _arun(_archive(project_id, scope))


# -- repositories: every change is one transaction on the store's loop --------


async def _locked_project(
    s: AsyncSession, project_id: str, scope: ProjectScope
) -> Project:
    """The active project, locked, in the caller's authorized scope."""
    row = await _lock_project(s, project_id)
    if row is None:
        raise LookupError(project_id)
    if (
        row.org_id != scope.org_id
        or row.team_id != scope.team_id
        or row.archived_at is not None
        or _to_dict(row).get("tenant_id") != scope.tenant_id
    ):
        raise ProjectScopeChangedError(project_id)
    return row


async def _repo_of(s: AsyncSession, project_id: str, repo_id: str) -> ProjectRepository:
    repo = await s.get(ProjectRepository, repo_id)
    if repo is None or repo.project_id != project_id:
        raise LookupError(repo_id)
    return repo


def _op_result(repo: ProjectRepository) -> dict[str, Any]:
    # match_key is for the caller's audit event, not for API responses
    return {**_repo_dict(repo), "match_key": repo.match_key}


async def _repo_claimed(org_id: str, match_key: str) -> bool:
    sessions = await _get_sessions()
    async with sessions() as s:
        return await _claim_held(s, org_id, match_key)


async def arepo_claimed(org_id: str, match_key: str) -> bool:
    """Whether an active project of the org holds the repository."""
    return await _arun(_repo_claimed(org_id, match_key))


async def _list_repositories(
    project_id: str, scope: ProjectScope
) -> list[dict[str, Any]]:
    sessions = await _get_sessions()
    async with sessions() as s:
        # The tenant stamp lives in a text column. SQLite's JSON functions
        # accept text directly, while PostgreSQL needs a cast.
        tenant_id = (
            func.json_extract(Project.settings_json, "$.tenant_id")
            if s.get_bind().dialect.name == "sqlite"
            else cast(Project.settings_json, JSON)["tenant_id"].as_string()
        )
        query = (
            select(ProjectRepository)
            .join(Project, Project.id == ProjectRepository.project_id)
            .where(
                Project.id == project_id,
                Project.org_id == scope.org_id,
                Project.team_id == scope.team_id,
                tenant_id == scope.tenant_id,
                Project.archived_at.is_(None),
                ProjectRepository.org_id == scope.org_id,
            )
            .order_by(*_repo_order())
        )
        return [_repo_dict(r) for r in (await s.execute(query)).scalars()]


async def alist_repositories(
    project_id: str, *, scope: ProjectScope
) -> list[dict[str, Any]]:
    """The project's repositories while it remains active in the authorized scope."""
    return await _arun(_list_repositories(project_id, scope))


async def _add_repository(  # noqa: PLR0913 - keyword-only facts of one repo row
    project_id: str,
    ref: RepoRef,
    *,
    scope: ProjectScope,
    role: str | None,
    default_branch: str | None,
    created_by: str | None,
) -> dict[str, Any]:
    sessions = await _get_sessions()
    async with _repo_lock(), sessions() as s, s.begin():
        project = await _locked_project(s, project_id, scope)
        if any(
            r.match_key == ref.match_key for r in await _project_repos(s, project_id)
        ):
            raise RepoRuleError("Repository is already in this project")
        repo = await _claim_and_insert(
            s,
            project,
            ref,
            role=role,
            default_branch=default_branch,
            created_by=created_by,
            strict=True,
            source="create",
        )
        if repo.primary_for is not None:
            project.repo_identity = _identity_of(repo)
        return _op_result(repo)


async def aadd_repository(  # noqa: PLR0913 - keyword-only facts of one repo row
    project_id: str,
    ref: RepoRef,
    *,
    scope: ProjectScope,
    role: str | None = None,
    default_branch: str | None = None,
    created_by: str | None = None,
) -> dict[str, Any]:
    return await _arun(
        _add_repository(
            project_id,
            ref,
            scope=scope,
            role=role,
            default_branch=default_branch,
            created_by=created_by,
        )
    )


async def _update_repository(  # noqa: PLR0913 - keyword-only, each optional
    project_id: str,
    repo_id: str,
    *,
    scope: ProjectScope,
    role: str | None,
    default_branch: str | None,
    provider: str | None,
) -> dict[str, Any]:
    sessions = await _get_sessions()
    async with _repo_lock(), sessions() as s, s.begin():
        await _locked_project(s, project_id, scope)
        repo = await _repo_of(s, project_id, repo_id)
        if role is not None and role != repo.role:
            if role not in _SECONDARY_ROLES:
                raise RepoRuleError("Use the primary operation to change the primary")
            if repo.primary_for is not None:
                raise RepoRuleError("Promote another repository first")
            repo.role = role
        if default_branch is not None:
            repo.default_branch = default_branch
        if provider is not None:
            repo.provider = provider
            if repo.status == "unresolved":
                repo.status = "ok"
        return _op_result(repo)


async def aupdate_repository(  # noqa: PLR0913 - keyword-only, each optional
    project_id: str,
    repo_id: str,
    *,
    scope: ProjectScope,
    role: str | None = None,
    default_branch: str | None = None,
    provider: str | None = None,
) -> dict[str, Any]:
    return await _arun(
        _update_repository(
            project_id,
            repo_id,
            scope=scope,
            role=role,
            default_branch=default_branch,
            provider=provider,
        )
    )


async def _set_primary_repository(
    project_id: str, repo_id: str, *, scope: ProjectScope
) -> dict[str, Any]:
    sessions = await _get_sessions()
    async with _repo_lock(), sessions() as s, s.begin():
        project = await _locked_project(s, project_id, scope)
        repo = await _repo_of(s, project_id, repo_id)
        if repo.status == "conflict":
            raise RepoRuleError("A repository in conflict cannot be primary")
        if repo.primary_for is None:
            for other in await _project_repos(s, project_id):
                if other.primary_for is not None:
                    other.primary_for, other.role = None, "service"
            await s.flush()  # the old primary lets go before the new one takes it
            repo.primary_for, repo.role = project_id, "primary"
            project.repo_identity = _identity_of(repo)
        return _op_result(repo)


async def aset_primary_repository(
    project_id: str, repo_id: str, *, scope: ProjectScope
) -> dict[str, Any]:
    return await _arun(_set_primary_repository(project_id, repo_id, scope=scope))


async def _remove_repository(
    project_id: str, repo_id: str, *, scope: ProjectScope
) -> dict[str, Any]:
    sessions = await _get_sessions()
    async with _repo_lock(), sessions() as s, s.begin():
        project = await _locked_project(s, project_id, scope)
        repo = await _repo_of(s, project_id, repo_id)
        others = [r for r in await _project_repos(s, project_id) if r.id != repo_id]
        if repo.primary_for is not None and any(r.status != "conflict" for r in others):
            raise RepoRuleError("Promote another repository first")
        result = _op_result(repo)
        was_primary = repo.primary_for is not None
        await s.execute(
            delete(ProjectRepository).where(ProjectRepository.id == repo_id)
        )
        if was_primary or not others:
            project.repo_identity = None
        return result


async def aremove_repository(
    project_id: str, repo_id: str, *, scope: ProjectScope
) -> dict[str, Any]:
    return await _arun(_remove_repository(project_id, repo_id, scope=scope))


async def _registry(org_id: str, include_archived: bool) -> list[dict[str, Any]]:
    sessions = await _get_sessions()
    async with sessions() as s:
        query = (
            select(Project, ProjectRepository)
            .outerjoin(
                ProjectRepository,
                (ProjectRepository.project_id == Project.id)
                & (ProjectRepository.org_id == Project.org_id),
            )
            .where(Project.org_id == org_id)
            .order_by(Project.slug, *_repo_order())
        )
        if not include_archived:
            query = query.where(Project.archived_at.is_(None))
        rows = (await s.execute(query)).all()
    projects: dict[str, dict[str, Any]] = {}
    for row, repo in rows:
        if row.id not in projects:
            projects[row.id] = {
                "id": row.id,
                "name": row.name,
                "slug": row.slug,
                "team_id": row.team_id,
                "archived": row.archived_at is not None,
                "tenant_id": _to_dict(row).get("tenant_id"),
                "repositories": [],
            }
        if repo is not None:
            projects[row.id]["repositories"].append(_repo_dict(repo))
    return list(projects.values())


async def aregistry(
    org_id: str, include_archived: bool = False
) -> list[dict[str, Any]]:
    """Every project of the org, all teams, with its repositories; by slug."""
    return await _arun(_registry(org_id, include_archived))


async def _registry_conflicts(org_id: str) -> list[dict[str, Any]]:
    sessions = await _get_sessions()
    async with sessions() as s:
        query = (
            select(ProjectRepository, Project)
            .join(
                Project,
                (Project.id == ProjectRepository.project_id)
                & (Project.org_id == ProjectRepository.org_id),
            )
            .where(
                ProjectRepository.org_id == org_id,
                ProjectRepository.status.in_(("conflict", "unresolved")),
            )
            .order_by(ProjectRepository.project_id, *_repo_order())
        )
        return [
            {
                **_repo_dict(repo),
                "project_id": project.id,
                "tenant_id": _to_dict(project).get("tenant_id"),
            }
            for repo, project in await s.execute(query)
        ]


async def aregistry_conflicts(org_id: str) -> list[dict[str, Any]]:
    """Repo rows of the org an admin has to fix (conflict, unknown provider)."""
    return await _arun(_registry_conflicts(org_id))


async def _backfill_repositories() -> dict[str, int]:
    counts = {"created": 0, "conflict": 0, "skipped": 0}
    sessions = await _get_sessions()
    async with _repo_lock(), sessions() as s, s.begin():
        await _bulk_lock(s)
        await _open_transaction(s)
        ids = (
            (
                await s.execute(
                    select(Project.id)
                    .where(Project.repos_backfilled_at.is_(None))
                    .order_by(
                        Project.archived_at.isnot(None), Project.created_at, Project.id
                    )
                )
            )
            .scalars()
            .all()
        )
        for pid in ids:
            outcome = "skipped"
            try:
                async with s.begin_nested():
                    project = await _lock_project(s, pid)
                    if project is None or project.repos_backfilled_at is not None:
                        continue  # gone, or another pod was first
                    project.repos_backfilled_at = _now()
                    if not await _project_repos(s, pid):
                        ref, branch = await _repo_source(
                            _to_dict(project), None, project.repo_identity
                        )
                        if ref is not None:
                            repo = await _claim_and_insert(
                                s,
                                project,
                                ref,
                                role=None,
                                default_branch=branch,
                                created_by=None,
                                strict=False,
                                source="backfill",
                            )
                            outcome = (
                                "conflict" if repo.status == "conflict" else "created"
                            )
            except Exception:
                # one bad project must not stop the rest; it is retried next start
                logger.exception("Repository backfill failed for project %s", pid)
                continue
            counts[outcome] += 1
    return counts


async def abackfill_repositories() -> dict[str, int]:
    """Startup hook: give each project not yet handled its repo row, once."""
    return await _arun(_backfill_repositories())


_Identity = tuple[str, str, str, str]  # provider, instance, namespace, match key


def _stored_identity(repo: Any) -> _Identity:
    return repo.provider, repo.instance, repo.namespace, repo.match_key


def _current_identity(repo: Any) -> _Identity | None:
    """What the parser makes of a stored row today; ``None`` when it does not parse."""
    # a stored port is never its scheme's default: use the scheme that keeps it
    scheme = "ssh://git@" if repo.instance.endswith(":443") else "https://"
    ref = parse_repo_ref(
        f"{scheme}{repo.instance}/{repo.namespace}", provider_hint=repo.provider
    )
    if ref is None:
        return None
    # a provider an admin set stays
    provider = ref.provider if repo.provider == "unresolved" else repo.provider
    return provider, ref.instance, ref.namespace, ref.match_key


async def _rekey_project(s: AsyncSession, pid: str) -> tuple[int, int]:
    """Re-key one project's rows; ``(rows re-keyed, rows now in conflict)``."""
    project = await _lock_project(s, pid)
    if project is None:
        return 0, 0
    repos = await _project_repos(s, pid)  # read under the lock, primary first
    was_conflict = {r.id for r in repos if r.status == "conflict"}
    keys = {r.match_key for r in repos}
    rekeyed, wrote = 0, False
    for repo in repos:
        new = _current_identity(repo)
        if new is None or new == _stored_identity(repo):
            continue
        if new[3] != repo.match_key and new[3] in keys:
            # one match key per project (uq_project_repos_project_match): the
            # row that has it keeps it, this one keeps its stored identity
            if repo.status != "conflict":
                repo.status, repo.active_claim = "conflict", None
                if repo.primary_for is not None:
                    repo.primary_for, repo.role = None, "service"
                await s.flush()
                await _audit_conflict(s, project, repo, "rekey")
                wrote = True
            continue
        keys.discard(repo.match_key)
        keys.add(new[3])
        if repo.status == "unresolved" and new[0] != "unresolved":
            repo.status = "ok"
        # the claim is not written here: _reclaim below takes it again
        repo.provider, repo.instance, repo.namespace, repo.match_key = new
        rekeyed, wrote = rekeyed + 1, True
    if not wrote:
        return 0, 0
    await s.flush()
    await _reclaim(s, project, "rekey")
    # No primary left (every row in conflict): keep the value, as reactivation does (#2194).
    # Only an explicit removal of the primary clears it (_remove_repository).
    primary = next((r for r in repos if r.primary_for is not None), None)
    if primary is not None:
        project.repo_identity = _identity_of(primary)
    conflicts = [
        r for r in repos if r.status == "conflict" and r.id not in was_conflict
    ]
    return rekeyed, len(conflicts)


async def _rekey_repositories() -> dict[str, int]:
    counts = {"rekeyed": 0, "conflict": 0}
    sessions = await _get_sessions()
    async with _repo_lock(), sessions() as s, s.begin():
        await _bulk_lock(s)
        await _open_transaction(s)
        # columns, not rows: this scan only picks projects, each is read again
        # under its own lock
        scan = await s.execute(
            select(
                ProjectRepository.project_id,
                ProjectRepository.provider,
                ProjectRepository.instance,
                ProjectRepository.namespace,
                ProjectRepository.match_key,
            )
            .join(Project, Project.id == ProjectRepository.project_id)
            .order_by(Project.archived_at.isnot(None), Project.created_at, Project.id)
        )
        ids = dict.fromkeys(
            row.project_id
            for row in scan
            if _current_identity(row) not in (None, _stored_identity(row))
        )
        for pid in ids:
            try:
                async with s.begin_nested():
                    rekeyed, conflicts = await _rekey_project(s, pid)
            except Exception:
                # one bad project must not stop the rest; it is retried next start
                logger.exception("Repository re-key failed for project %s", pid)
                continue
            counts["rekeyed"] += rekeyed
            counts["conflict"] += conflicts
    return counts


async def arekey_repositories() -> dict[str, int]:
    """Startup hook: give stored rows the identity the parser gives them today (#2332)."""
    return await _arun(_rekey_repositories())


def get_project(
    project_id: str, include_archived: bool = False
) -> dict[str, Any] | None:
    for row in _run(_load(include_archived=include_archived)):
        if row.id == project_id:
            return _to_dict(row)
    return None


def find_by_slug(
    slug: str, org_ids: set[str] | None = None
) -> list[tuple[str, dict[str, Any]]]:
    """Active projects with ``slug`` (in ``org_ids`` when given; ``None`` = all orgs)."""
    return [
        (pid, p)
        for pid, p in load_projects().items()
        if p.get("slug") == slug and (org_ids is None or p.get("org_id") in org_ids)
    ]


def _main() -> None:
    parser = argparse.ArgumentParser(prog="python -m server.project_store")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("export", help="write the registry to projects.json (rollback)")
    imp = sub.add_parser("import", help="import projects.json")
    imp.add_argument("--overwrite", action="store_true")
    repos = sub.add_parser(
        "export-repositories", help="write every repository row to a file (rollback)"
    )
    repos.add_argument("path")
    args = parser.parse_args()
    if args.cmd == "export":
        print(f"exported {export_projects_json()} project(s) to {_projects_file()}")
    elif args.cmd == "export-repositories":
        count = export_repositories_json(args.path)
        print(f"exported the repositories of {count} project(s) to {args.path}")
    else:
        file = _projects_file()
        if not file.exists():
            # never guess a snapshot: a stale backup would archive newer projects
            raise SystemExit(f"{file} not found; nothing imported")
        print(f"imported {import_projects_json(overwrite=args.overwrite)} project(s)")


if __name__ == "__main__":
    _main()
