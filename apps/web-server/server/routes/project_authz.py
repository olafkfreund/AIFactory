"""Project authorization from team membership and token scope ceilings."""

from __future__ import annotations

import contextlib
import logging
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, TypeVar, cast

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from server import project_registry
from server.config import get_settings
from server.database.engine import get_db
from server.database.models import OrgMember, Team, TeamMembership, User
from server.tenancy import (
    current_request_tenant,
    multi_tenant_enabled,
    resolve_tenant,
    tenant_matches,
)
from server.utils.roles import ROLE_LEVELS

logger = logging.getLogger(__name__)

__all__ = [
    "ProjectAccessChecker",
    "require_project_access",
    "is_service_principal",
    "authorize_project_for_user",
    "require_project_role",
    "accessible_project_ids",
    "visible_project_roles",
    "scope_ceiling",
]


@dataclass(frozen=True)
class ProjectAccess:
    project_id: str
    org_id: str
    team_id: str | None
    role: str
    principal: dict[str, object] = field(
        default_factory=dict, compare=False, hash=False, repr=False
    )
    stored_team_id: str | None = None
    tenant_id: str | None = None
    archived: bool = False


_T = TypeVar("_T")

# Registry read by the route-table authz test (#2183); nothing here runs on a request.
_PROJECT_GUARDS: weakref.WeakKeyDictionary[object, frozenset[str]] = (
    weakref.WeakKeyDictionary()
)
ENDPOINT_GUARDS: dict[object, tuple[object, ...]] = {}


def project_guard(obj: _T, *, path_params: tuple[str, ...] = ()) -> _T:
    """Register a project-access guard (function, class or dependency closure)."""
    _PROJECT_GUARDS[obj] = frozenset(path_params)
    return obj


def project_guard_for(*path_params: str) -> Callable[[_T], _T]:
    """Register a dependency for the route parameters it authorizes."""

    def register(obj: _T) -> _T:
        return project_guard(obj, path_params=path_params)

    return register


def dependency_guard_params(obj: object) -> frozenset[str]:
    """A class dependency constructs a checker without running its check."""
    if not isinstance(obj, type):
        for guard, params in _PROJECT_GUARDS.items():
            if obj is guard:
                return params
        for cls in type(obj).__mro__:
            if cls in _PROJECT_GUARDS:
                return _PROJECT_GUARDS[cls]
    return frozenset()


def is_project_guard(obj: object) -> bool:
    return any(
        obj is guard or (isinstance(guard, type) and isinstance(obj, guard))
        for guard in _PROJECT_GUARDS
    )


def guarded_by(*guards: object) -> Callable[[_T], _T]:
    """Declare the registered guard(s) a route handler calls in its body, or runs as
    a dependency the route-table test cannot credit (it reads the raw Request)."""
    if not guards or not all(is_project_guard(g) for g in guards):
        raise ValueError("guarded_by needs registered project guards")

    def mark(endpoint: _T) -> _T:
        ENDPOINT_GUARDS[endpoint] = guards
        return endpoint

    return mark


def scope_ceiling(scopes: object) -> str | None:
    """Highest project role permitted by a token's scopes."""
    if scopes is None:
        return "owner"
    if not isinstance(scopes, (list, set, tuple, frozenset)):
        return None
    scopes = set(scopes)
    if scopes & {"task:merge", "project:admin", "*:admin", "admin"}:
        return "admin"
    if scopes & {"project:write", "task:write", "plan:write", "mcp:write", "api"}:
        return "member"
    if scopes & {"mcp:read", "project:read", "task:read", "*:read"}:
        return "viewer"
    return None


def _auth_disabled() -> bool:
    """Whether global auth is off (dev mode). Mirrors TokenAuthMiddleware so the
    authz dependency also no-ops under DISABLE_AUTH — including in tests/apps
    that mount routers without the middleware."""
    try:
        from ..config import get_settings

        return bool(get_settings().DISABLE_AUTH)
    except Exception:
        return False


def is_service_principal(user: dict | None) -> bool:
    """Legacy identity predicate for callers migrating to project grants."""
    if not isinstance(user, dict):
        return False
    return bool(user.get("is_service"))


async def _team_grant(
    principal: dict[str, object], project: dict[str, object], db: AsyncSession
) -> tuple[str | None, str | None]:
    # Keep in step with _team_grants, the batched form the lists use.
    org_id = project.get("org_id")
    if not org_id or (principal.get("org_id") and principal["org_id"] != org_id):
        return None, None

    team_id = project.get("team_id")
    if team_id is None:
        team_id = (
            await db.execute(
                select(Team.id).where(Team.org_id == org_id, Team.is_default.is_(True))
            )
        ).scalar_one_or_none()
    if not team_id:
        return None, None
    default_team = (
        await db.execute(
            select(Team.is_default).where(Team.id == team_id, Team.org_id == org_id)
        )
    ).scalar_one_or_none()
    if default_team is None:
        return None, None

    if (
        principal.get("scoped_service")
        and principal.get("org_id") == org_id
        and default_team
        # a key without a project scope (a registry service key) gets no role
        and scope_ceiling(principal.get("scopes")) is not None
    ):
        return "admin", team_id

    user_id = principal.get("id")
    if not user_id:
        return None, team_id
    role = (
        await db.execute(
            select(TeamMembership.role).where(
                TeamMembership.team_id == team_id,
                TeamMembership.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if role is None and default_team:
        role = (
            await db.execute(
                select(OrgMember.role).where(
                    OrgMember.org_id == org_id, OrgMember.user_id == user_id
                )
            )
        ).scalar_one_or_none()
    return role, team_id


async def _resolved_teams(
    in_scope: dict[str, tuple[Any, Any]], db: AsyncSession
) -> dict[str, tuple[Any, Any, bool]]:
    """(org_id, team_id, team is default) per project, from one teams query."""
    org_ids = {org_id for org_id, _ in in_scope.values()}
    teams: dict[Any, tuple[Any, bool]] = {}
    defaults: dict[Any, list[Any]] = {}
    rows = await db.execute(
        select(Team.id, Team.org_id, Team.is_default).where(Team.org_id.in_(org_ids))
    )
    for team_id, org_id, is_default in rows:
        teams[team_id] = (org_id, bool(is_default))
        if is_default:
            defaults.setdefault(org_id, []).append(team_id)
    for org_id, ids in defaults.items():
        if len(ids) > 1:
            logger.warning(
                "org %s has %d default teams; its projects without a team get no grant",
                org_id,
                len(ids),
            )

    resolved: dict[str, tuple[Any, Any, bool]] = {}
    for project_id, (project_org, stored_team_id) in in_scope.items():
        chosen: Any = stored_team_id
        if chosen is None:
            ids = defaults.get(project_org, [])
            chosen = ids[0] if len(ids) == 1 else None
        team = teams.get(chosen) if chosen else None
        if team is not None and team[0] == project_org:
            resolved[project_id] = (project_org, chosen, team[1])
    return resolved


async def _team_grants(
    principal: dict[str, object],
    projects: dict[str, dict[str, object]],
    db: AsyncSession,
) -> dict[str, tuple[str | None, str | None]]:
    """_team_grant for many projects in at most three queries (#2336).

    Keep in step with _team_grant. One intended difference: an org with more
    than one default team gives a project without a team_id no grant here,
    where _team_grant raises.
    """
    grants: dict[str, tuple[str | None, str | None]] = dict.fromkeys(
        projects, (None, None)
    )
    bound = principal.get("org_id")
    in_scope: dict[str, tuple[Any, Any]] = {}
    for project_id, project in projects.items():
        org_id = project.get("org_id")
        if org_id and not (bound and bound != org_id):
            in_scope[project_id] = (org_id, project.get("team_id"))
    if not in_scope:
        return grants

    resolved = await _resolved_teams(in_scope, db)
    user_id = principal.get("id")
    memberships: dict[Any, Any] = {}
    org_roles: dict[Any, Any] = {}
    if user_id and resolved:
        team_ids = {team_id for _, team_id, _ in resolved.values()}
        rows = await db.execute(
            select(TeamMembership.team_id, TeamMembership.role).where(
                TeamMembership.user_id == user_id,
                TeamMembership.team_id.in_(team_ids),
            )
        )
        memberships = dict(rows.tuples().all())
        if any(
            default_team and memberships.get(team_id) is None
            for _, team_id, default_team in resolved.values()
        ):
            org_ids = {org_id for org_id, _, _ in resolved.values()}
            rows = await db.execute(
                select(OrgMember.org_id, OrgMember.role).where(
                    OrgMember.user_id == user_id, OrgMember.org_id.in_(org_ids)
                )
            )
            org_roles = dict(rows.tuples().all())

    service_admin = (
        principal.get("scoped_service")
        # a key without a project scope (a registry service key) gets no role
        and scope_ceiling(principal.get("scopes")) is not None
    )
    for project_id, (org_id, team_id, default_team) in resolved.items():
        if service_admin and bound == org_id and default_team:
            grants[project_id] = ("admin", team_id)
        elif not user_id:
            grants[project_id] = (None, team_id)
        else:
            role = memberships.get(team_id)
            if role is None and default_team:
                role = org_roles.get(org_id)
            grants[project_id] = (role, team_id)
    return grants


async def _effective_role(
    principal: dict[str, object], project: dict[str, object], db: AsyncSession
) -> tuple[str | None, str | None]:
    if _auth_disabled() or (
        principal.get("is_legacy_shared_token")
        and get_settings().LEGACY_SHARED_TOKEN_FULL_ACCESS
    ):
        team_id = project.get("team_id")
        return "owner", team_id if isinstance(team_id, str) else None
    if principal.get("is_legacy_shared_token"):
        return None, None
    role, team_id = await _team_grant(principal, project, db)
    scopes = principal.get("scopes")
    ceiling = scope_ceiling(scopes)
    if role in ROLE_LEVELS and ceiling is not None:
        return min((role, ceiling), key=lambda r: ROLE_LEVELS[r]), team_id
    return None, team_id


# The scope an API key needs to act as deployment administrator. REST also
# asks for ``api`` (``authenticate_rest``).
ADMIN_SCOPE = "admin"


async def is_deployment_admin(
    principal: dict[str, object] | None, db: AsyncSession
) -> bool:
    """Who may read deployment secrets, change settings and run host actions.

    Local mode; the full-access shared token; an active account whose own
    ``users.role`` is admin or owner. Org roles do not count: every
    self-registered user owns an org. That account's API key counts only with
    the ``admin`` scope.
    """
    if _auth_disabled():
        return True
    principal = principal or {}
    # The shared token names user "default"; never resolve it to that account.
    if principal.get("is_legacy_shared_token"):
        return bool(get_settings().LEGACY_SHARED_TOKEN_FULL_ACCESS)
    user_id = principal.get("id")
    if not user_id:
        return False
    scopes = cast("Any", principal.get("scopes") or ())
    if "api_key_id" in principal and ADMIN_SCOPE not in scopes:
        return False
    # Read the row, not the token claim, so a demotion applies at once.
    user = await db.get(User, user_id)
    return bool(
        user
        and user.is_active
        and ROLE_LEVELS.get(user.role, -1) >= ROLE_LEVELS["admin"]
    )


async def require_admin_principal(
    principal: dict[str, object] | None, db: AsyncSession
) -> None:
    """``require_deployment_admin`` for a handler that already has the principal."""
    if not await is_deployment_admin(principal, db):
        raise HTTPException(status_code=403, detail="Administrator role required")


async def require_deployment_admin(
    request: Request, db: Annotated[AsyncSession, Depends(get_db)]
) -> None:
    """403 unless the caller is a deployment administrator."""
    await require_admin_principal(getattr(request.state, "user", None), db)


ADMIN_ONLY = [Depends(require_deployment_admin)]


def refuse_low_key(request: Request) -> None:
    """A personal key without ``admin`` changes no account, member, role or key."""
    principal = getattr(request.state, "user", None) or {}
    if principal.get("api_key_id") and ADMIN_SCOPE not in principal.get("scopes", ()):
        raise HTTPException(
            status_code=403,
            detail="This API key needs the admin scope",
        )


ACCOUNT_CHANGE = [Depends(refuse_low_key)]


def key_org_id(request: Request) -> str | None:
    """The org an API-key caller is bound to; None for every other caller."""
    principal = getattr(request.state, "user", None) or {}
    return principal.get("org_id") if principal.get("api_key_id") else None


@project_guard
async def require_admin_for_host_path(
    request: Request, db: Annotated[AsyncSession, Depends(get_db)]
) -> None:
    """A body naming a local ``path`` points a project at the host filesystem."""
    with contextlib.suppress(ValueError, UnicodeDecodeError):
        body = await request.json()
        if isinstance(body, dict) and body.get("path"):
            await require_deployment_admin(request, db)


@project_guard
async def require_project_role(
    principal: dict[str, object] | None,
    project_id: str | None,
    min_role: str = "viewer",
    db: AsyncSession | None = None,
    *,
    tenant: str | None = None,
) -> ProjectAccess:
    """Resolve the team grant and token ceiling for one registered project."""
    if db is None:
        raise ValueError("db is required")
    if min_role not in ROLE_LEVELS:
        raise ValueError(f"Unknown project role {min_role!r}")
    if not principal and _auth_disabled():
        principal = {"id": "default"}
    if not principal:
        raise HTTPException(status_code=401, detail="Authentication required")

    if tenant is None and multi_tenant_enabled():
        tenant = current_request_tenant()
    project = (
        (await project_registry.aload_projects()).get(project_id)
        if project_id
        else None
    )
    if project is None or (
        tenant is not None and not tenant_matches(project.get("tenant_id"), tenant)
    ):
        raise HTTPException(status_code=404, detail="Project not found")
    org_id = str(project.get("org_id") or "")
    try:
        role, team_id = await _effective_role(principal, project, db)
        if role is None or ROLE_LEVELS.get(role, -1) < ROLE_LEVELS["viewer"]:
            raise HTTPException(status_code=404, detail="Project not found")
        if ROLE_LEVELS[role] < ROLE_LEVELS[min_role]:
            await db.rollback()
            from server.services.audit_service import ACTION_GATE_REJECTED

            await _audit_authz_denial(
                ACTION_GATE_REJECTED,
                principal,
                project_id,
                org_id,
                min_role,
                f"This action requires at least '{min_role}' role",
            )
            raise HTTPException(status_code=403, detail="Forbidden")
        return ProjectAccess(
            str(project_id),
            org_id,
            team_id,
            role,
            principal,
            stored_team_id=project.get("team_id"),
            tenant_id=project.get("tenant_id"),
            archived=bool(project.get("archived")),
        )
    finally:
        if db.in_transaction():
            await db.rollback()


@project_guard
async def authorize_project_for_user(
    user: dict | None,
    project_id: str | None,
    db: AsyncSession,
    minimum_role: str = "viewer",
) -> str | None:
    """Compatibility entry point for WebSocket and MCP callers."""
    return (await require_project_role(user, project_id, minimum_role, db)).org_id


async def project_matches_request_tenant(project_id: str | None) -> bool:
    """Check tenant ownership for callers that bypass project roles."""
    if not multi_tenant_enabled():
        return True
    if project_id is None:
        return False
    try:
        project = (await project_registry.aload_projects()).get(project_id)
    except Exception:  # noqa: BLE001 - registry failure denies access
        return False
    return project is not None and tenant_matches(
        project.get("tenant_id"), current_request_tenant()
    )


@project_guard
async def authorize_host_path(
    request: Request, db: AsyncSession, path: Path, role: str = "member"
) -> str:
    """Authorize a checkout, including registered projects below its directory."""
    from server.specpath import project_id_for_path

    target = path.resolve()
    principal = getattr(request.state, "user", None)
    pid = project_id_for_path(str(target))
    if pid:
        return (await require_project_role(principal, pid, role, db)).org_id
    # A host folder outside every project.
    await require_admin_principal(principal, db)
    org_id = await resolve_owner_org_id(request, db)
    team_id = None
    for child_id, project in (await project_registry.aload_projects()).items():
        if project.get("path") and target in Path(project["path"]).resolve().parents:
            access = await require_project_role(principal, child_id, "member", db)
            if access.org_id != org_id or (team_id and team_id != access.team_id):
                raise HTTPException(status_code=404, detail="Project not found")
            team_id = access.team_id
    return org_id


@project_guard
async def visible_project_roles(request: Request, db: AsyncSession) -> dict[str, str]:
    """Registered projects the caller may see, each with the role
    require_project_role enforces, from one batched grant read (#2336)."""
    principal = getattr(request.state, "user", None)
    projects = await project_registry.aload_projects()
    tenant = current_request_tenant()
    if tenant is not None and multi_tenant_enabled():
        projects = {
            project_id: project
            for project_id, project in projects.items()
            if tenant_matches(project.get("tenant_id"), tenant)
        }
    if not isinstance(principal, dict) and _auth_disabled():
        principal = {"id": "default"}
    if not isinstance(principal, dict):
        return {}
    if _auth_disabled() or (
        principal.get("is_legacy_shared_token")
        and get_settings().LEGACY_SHARED_TOKEN_FULL_ACCESS
    ):
        return dict.fromkeys(projects, "owner")
    if principal.get("is_legacy_shared_token"):
        return {}
    ceiling = scope_ceiling(principal.get("scopes"))
    if ceiling is None:
        return {}
    try:
        grants = await _team_grants(principal, projects, db)
        return {
            project_id: min((role, ceiling), key=lambda r: ROLE_LEVELS[r])
            for project_id, (role, _) in grants.items()
            if role in ROLE_LEVELS
        }
    finally:
        if db.in_transaction():
            await db.rollback()


@project_guard
async def accessible_project_ids(
    request: Request, db: AsyncSession, minimum_role: str = "viewer"
) -> set[str]:
    """Registered projects visible to the caller at the requested role."""
    floor = ROLE_LEVELS[minimum_role]
    roles = await visible_project_roles(request, db)
    return {pid for pid, role in roles.items() if ROLE_LEVELS[role] >= floor}


async def _audit_authz_denial(
    action: str,
    user: dict | None,
    project_id: str | None,
    org_id: str | None,
    minimum_role: str,
    detail: object,
) -> None:
    """Write a chained authz-denial audit row on its own committed session.

    Not the request-scoped session: nothing commits it after a 403, so the row
    was rolled back with it (#1919). A denial has no business transaction to
    share.

    Fail-safe: ``log_audit_event_bg`` already swallows its own errors, but the
    whole emit is additionally guarded so a denial is always re-raised
    unchanged even if audit wiring breaks.
    """
    try:
        from ..services.audit_service import log_audit_event_bg

        await log_audit_event_bg(
            action=action,
            resource_type="project",
            resource_id=project_id,
            user_id=user.get("id") if isinstance(user, dict) else None,
            org_id=org_id,
            details={"detail": str(detail), "minimum_role": minimum_role},
        )
    except Exception:  # pragma: no cover - defensive
        pass


@project_guard_for("project_id", "projectId")
class ProjectAccessChecker:
    """FastAPI dependency for a project ID in a path parameter."""

    def __init__(
        self, minimum_role: str = "viewer", *, tenant_scoped: bool = False
    ) -> None:
        self.minimum_role = minimum_role
        self.tenant_scoped = tenant_scoped

    async def _authorize(
        self, project_id: str, request: Request, db: AsyncSession
    ) -> ProjectAccess:
        """Shared rule used by the project- and task-scoped variants."""
        user = getattr(request.state, "user", None)
        if user is None and _auth_disabled():
            user = {"id": "default", "role": "admin", "is_service": True}
        if self.tenant_scoped and multi_tenant_enabled():
            return await require_project_role(
                user, project_id, self.minimum_role, db, tenant=resolve_tenant(request)
            )
        return await require_project_role(user, project_id, self.minimum_role, db)

    async def __call__(
        self,
        request: Request,
        db: AsyncSession = Depends(get_db),
    ) -> ProjectAccess:
        pid = (
            request.path_params.get("project_id")
            or request.path_params.get("projectId")
            or request.query_params.get("project_id")
            or ""
        )
        return await self._authorize(pid, request, db)


@project_guard_for("task_id")
class TaskAccessChecker(ProjectAccessChecker):
    """Like :class:`ProjectAccessChecker` but keyed on a ``task_id`` path param
    of the form ``project_id:spec_id`` (the form task/execution routes use)."""

    async def __call__(
        self,
        task_id: str,
        request: Request,
        db: AsyncSession = Depends(get_db),
    ) -> ProjectAccess:
        if ":" not in task_id:
            raise HTTPException(status_code=400, detail="Invalid task ID")
        project_id = task_id.partition(":")[0]
        return await self._authorize(project_id, request, db)


def require_project_access(
    minimum_role: str = "viewer", *, tenant_scoped: bool = False
) -> ProjectAccessChecker:
    """Factory for the project-scoped access dependency (``project_id`` param)."""
    return ProjectAccessChecker(minimum_role, tenant_scoped=tenant_scoped)


def require_task_access(minimum_role: str = "viewer") -> TaskAccessChecker:
    """Factory for the task-scoped access dependency (``task_id`` param)."""
    return TaskAccessChecker(minimum_role)


# Stable id of the deployment "default" org (mirrors database.engine).
DEFAULT_ORG_ID = "default"


def _roles_at_or_above(minimum_role: str) -> list[str]:
    """Every ``ROLE_LEVELS`` name whose level is >= ``minimum_role``'s.

    Pure function pulled out of ``accessible_org_ids`` so the role-floor
    logic (#1554 finding 2) is unit-testable without a database session.
    An unrecognised ``minimum_role`` floors at level 0 (``viewer``).
    """
    threshold = ROLE_LEVELS.get(minimum_role, 0)
    return [role for role, level in ROLE_LEVELS.items() if level >= threshold]


@project_guard
async def accessible_org_ids(
    request: Request, db: AsyncSession, minimum_role: str = "viewer"
) -> set[str] | None:
    """Org ids the caller may see, or ``None`` meaning "all" (#319 list filter).

    - Service principal → ``None`` (sees every project; local UI + M2M).
    - Human JWT user → the set of orgs where their role is at least
      ``minimum_role`` (default ``"viewer"`` — any membership, unchanged
      behaviour for every existing caller).
    - No identity → empty set.

    ``minimum_role`` exists for fleet-wide WRITE endpoints that have no single
    ``project_id``/``task_id`` to hang ``require_project_access``/
    ``require_task_access`` off of (e.g. the merger's PR-opening sweep, #1554
    finding 2) — those still need "more than viewer" the same way the
    per-task PR endpoint does, just applied across every org at once instead
    of one project's membership row.
    """
    user = getattr(request.state, "user", None)
    if _auth_disabled() or (
        isinstance(user, dict)
        and user.get("is_legacy_shared_token")
        and get_settings().LEGACY_SHARED_TOKEN_FULL_ACCESS
    ):
        return None
    if isinstance(user, dict) and user.get("is_legacy_shared_token"):
        return set()
    if isinstance(user, dict) and user.get("scoped_service"):
        ceiling = scope_ceiling(user.get("scopes"))
        return (
            {str(user["org_id"])}
            if user.get("org_id")
            and ceiling
            and ROLE_LEVELS[ceiling] >= ROLE_LEVELS[minimum_role]
            else set()
        )
    if not isinstance(user, dict) or not user.get("id"):
        return set()
    query = select(OrgMember.org_id).where(OrgMember.user_id == user["id"])
    if minimum_role != "viewer":
        query = query.where(OrgMember.role.in_(_roles_at_or_above(minimum_role)))
    result = await db.execute(query)
    org_ids = set(result.scalars().all())
    if user.get("api_key_id"):  # a key is bound to its own org (#1913)
        org_ids &= {user.get("org_id")}
    return org_ids


async def resolve_owner_org_id(request: Request, db: AsyncSession) -> str:
    """Pick the org a newly-created project should belong to (#319).

    - Service principal (legacy token / dev) → the deployment ``default`` org.
    - Human JWT user → their first org membership (their Personal org).
    - Fallback → ``default`` org (never fails the create path).
    """
    user = getattr(request.state, "user", None)
    if _auth_disabled():
        return DEFAULT_ORG_ID
    if not isinstance(user, dict):
        raise HTTPException(status_code=401, detail="Authentication required")
    if user.get("is_legacy_shared_token"):
        if get_settings().LEGACY_SHARED_TOKEN_FULL_ACCESS:
            return DEFAULT_ORG_ID
        raise HTTPException(status_code=403, detail="Forbidden")
    ceiling = scope_ceiling(user.get("scopes"))
    if ceiling is None or ROLE_LEVELS[ceiling] < ROLE_LEVELS["member"]:
        raise HTTPException(status_code=403, detail="Forbidden")
    if user.get("scoped_service") and user.get("org_id"):
        return str(user["org_id"])
    if not user.get("id"):
        raise HTTPException(status_code=401, detail="Authentication required")
    query = select(OrgMember.org_id).where(
        OrgMember.user_id == user["id"],
        OrgMember.role.in_(_roles_at_or_above("member")),
    )
    if user.get("org_id"):
        query = query.where(OrgMember.org_id == user["org_id"])
    org_id = (await db.execute(query)).scalars().first()
    if not org_id:
        # A deployment administrator needs no organisation membership.
        if await is_deployment_admin(user, db):
            return DEFAULT_ORG_ID
        raise HTTPException(status_code=403, detail="Forbidden")
    return str(org_id)
