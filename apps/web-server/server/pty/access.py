"""Who may use a terminal session (#3740).

A session is bound to its creating user and project. The service principal
(legacy token, auth-disabled dev user) keeps full access; everyone else needs
to own the session and still hold its project. Every check fails closed.
"""

from typing import Any

from server.config import get_settings
from server.database import engine
from server.routes.project_authz import (
    authorize_project_for_user,
    is_deployment_admin,
    project_guard,
    project_matches_request_tenant,
)
from server.specpath import path_in_project, project_id_for_path
from server.tenancy import current_request_tenant, tenant_matches

__all__ = ["may_use", "path_in_project", "project_id_for_path", "project_ok"]


async def project_ok(
    user: dict[str, Any] | None, project_id: str | None, role: str = "viewer"
) -> bool:
    """Strict project authorization; denial or lookup failure is False."""
    try:
        async with engine.async_session_factory() as db:
            await authorize_project_for_user(user, project_id, db, role)
    except Exception:  # noqa: BLE001 - denial or lookup failure fails closed
        return False
    return True


async def _deployment_admin(user: dict[str, Any] | None) -> bool:
    try:
        async with engine.async_session_factory() as db:
            return await is_deployment_admin(user, db)
    except Exception:  # noqa: BLE001 - lookup failure fails closed
        return False


async def signed_in_admin(user: dict[str, Any] | None) -> bool:
    """A deployment administrator by sign-in; auth-disabled keeps its own rules."""
    return not get_settings().DISABLE_AUTH and await _deployment_admin(user)


@project_guard
async def may_use(
    user: dict[str, Any] | None, session: Any, role: str = "viewer"
) -> bool:
    # Driving a shell reaches the deployment's secrets; the socket rechecks this.
    administers = role == "admin"
    if (administers and not await _deployment_admin(user)) or (
        session.project_id is None
        and not tenant_matches(
            getattr(session, "tenant_id", None), current_request_tenant()
        )
    ):
        return False
    if (
        user
        and user.get("id") == "default"
        and user.get("is_service")
        and get_settings().DISABLE_AUTH
    ) or (
        user
        and user.get("is_legacy_shared_token")
        and get_settings().LEGACY_SHARED_TOKEN_FULL_ACCESS
    ):
        return session.project_id is None or await project_matches_request_tenant(
            session.project_id
        )
    if not isinstance(user, dict) or (
        not user.get("id") and not user.get("scoped_service")
    ):
        return False
    if session.owner_id is not None and user.get("id") != session.owner_id:
        return False
    if session.owner_id is None:
        role = "admin"
    if session.project_id is None:
        # The CLI login terminal: `administers` was checked above. Others may
        # only read an old project-less session of their own.
        return administers or role == "viewer"
    return await project_ok(user, session.project_id, role)
