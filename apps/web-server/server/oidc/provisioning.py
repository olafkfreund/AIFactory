"""JIT user provisioning for OIDC SSO (Epic #26 P3.3).

Maps an IdP's ``userinfo`` claims onto AIFactory's User +
OrganizationMember model. Stable lookup is by ``sub`` (subject
identifier), which is the IdP's permanent ID for the user. An existing
account with the same email is bound only when the IdP says the email is
verified and the account has no conflicting subject (#2261).

Role mapping: env var ``APP_OIDC_GROUP_TO_ROLE`` is a JSON object
mapping IdP group names to internal roles. Highest mapped role wins. If no
group in the user's ``groups`` claim is in the map, the default role
from ``APP_OIDC_DEFAULT_ROLE`` (or "member") is used.

Default organization: env var ``APP_OIDC_DEFAULT_ORG_SLUG`` (default
"default") names the Organization that JIT-provisioned users join.
If the org doesn't exist, it's created with the first JIT user as
owner — useful for fresh installs.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, cast

from sqlalchemy import CursorResult, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from server.database import Organization, OrgMember, Team, TeamMembership, User
from server.services.audit_service import ACTION_MEMBER_ROLE_CHANGE, log_audit_event
from server.utils.roles import ROLE_LEVELS

logger = logging.getLogger(__name__)


class OIDCBindRefused(Exception):  # noqa: N818
    """An existing account cannot be linked to this OIDC sign-in."""


def _slugify(text: str) -> str:
    """Mirror the slug helper from auth_routes.py."""
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text or "").strip("-").lower()
    return slug or "org"


def _role_for_userinfo(userinfo: dict) -> str:
    """Resolve the internal role from the IdP's userinfo claims."""
    default_role = os.environ.get("APP_OIDC_DEFAULT_ROLE", "member")
    if default_role not in ROLE_LEVELS:
        logger.warning("APP_OIDC_DEFAULT_ROLE is invalid; falling back to member")
        default_role = "member"
    mapping_json = os.environ.get("APP_OIDC_GROUP_TO_ROLE", "")
    if not mapping_json:
        return default_role
    try:
        mapping: dict[str, str] = json.loads(mapping_json)
    except json.JSONDecodeError:
        logger.warning(
            "APP_OIDC_GROUP_TO_ROLE is not valid JSON; falling back to default role"
        )
        return default_role
    if not isinstance(mapping, dict):
        return default_role
    groups = userinfo.get("groups") or []
    if isinstance(groups, str):
        groups = [groups]
    if not isinstance(groups, (list, tuple, set, frozenset)):
        return default_role
    roles = [
        mapping[group]
        for group in groups
        if isinstance(group, str) and mapping.get(group) in ROLE_LEVELS
    ]
    return max(roles, key=ROLE_LEVELS.__getitem__) if roles else default_role


async def _get_or_create_default_org(db: AsyncSession, owner: User) -> Organization:
    """Return the Organization JIT users join. Creates it on first call."""
    slug = os.environ.get("APP_OIDC_DEFAULT_ORG_SLUG", "default")
    result = await db.execute(select(Organization).where(Organization.slug == slug))
    org = result.scalar_one_or_none()
    if org is not None:
        return org
    org = Organization(
        name=os.environ.get("APP_OIDC_DEFAULT_ORG_NAME", "Default Organization"),
        slug=slug,
        owner_id=owner.id,
        plan="free",
    )
    db.add(org)
    await db.commit()
    await db.refresh(org)
    logger.info("Auto-created default Organization slug=%s for OIDC users", slug)
    return org


async def _bind_by_email(db: AsyncSession, userinfo: dict[str, Any]) -> User | None:
    """Link the account that has this email to the sign-in, or refuse.

    Returns None when no account has the email.
    """
    sub = userinfo["sub"]
    result = await db.execute(select(User).where(User.email == userinfo["email"]))
    existing = result.scalar_one_or_none()
    if existing is None:
        return None
    if userinfo.get("email_verified") is not True:
        raise OIDCBindRefused("email not verified")
    # One statement checks and writes, so a concurrent bind of another
    # subject cannot be overwritten, and an account whose email changed
    # since the lookup is not bound (#2261).
    bound = cast(
        "CursorResult[Any]",
        await db.execute(
            update(User)
            .where(
                User.id == existing.id,
                User.email == userinfo["email"],
                or_(User.oidc_sub.is_(None), User.oidc_sub == sub),
            )
            .values(oidc_sub=sub, password_hash="")
            .execution_options(synchronize_session=False)
        ),
    )
    if bound.rowcount != 1:
        raise OIDCBindRefused("account already linked")
    await db.refresh(existing)
    logger.info("OIDC bound existing local user to sub=%s", sub)
    return existing


async def jit_provision_user(
    db: AsyncSession,
    userinfo: dict,
) -> User:
    """Find-or-create User + OrganizationMember for an OIDC userinfo dict.

    Lookup precedence:
      1. ``users.oidc_sub == userinfo['sub']``  (stable IdP identifier)
      2. Existing email match: bind only with a verified email and no
         conflicting subject; otherwise raise ``OIDCBindRefused``.
      3. Create a new User when the email has no match.

    Always ensures an OrganizationMember row exists in the configured
    default org with the claim-mapped role. Updates the role on every
    login so IdP-side group changes propagate immediately.
    """
    sub = userinfo["sub"]
    email = userinfo["email"]
    name = userinfo.get("name") or email.split("@")[0]
    role = _role_for_userinfo(userinfo)

    # Lookup by sub first (stable).
    result = await db.execute(select(User).where(User.oidc_sub == sub))
    user = result.scalar_one_or_none()

    if user is None:
        user = await _bind_by_email(db, userinfo)

    if user is None:
        # Genuine new user — JIT-provision.
        user = User(
            email=email,
            name=name,
            password_hash="",  # OIDC users have no local password
            role=role,
            is_active=True,
            oidc_sub=sub,
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
        logger.info(
            "OIDC JIT-provisioned new user: %s (sub=%s role=%s)",
            email,
            sub,
            role,
        )

    # Ensure OrganizationMember row exists with the current role.
    org = await _get_or_create_default_org(db, user)
    changes: list[tuple[str, str, str]] = []
    if user.role != role:
        changes.append(("user", user.role, role))
        user.role = role
    membership = (
        await db.execute(
            select(OrgMember).where(
                OrgMember.org_id == org.id, OrgMember.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    if membership is None:
        membership = OrgMember(org_id=org.id, user_id=user.id, role=role)
        db.add(membership)
        logger.info("OIDC added user %s to org %s with role %s", email, org.slug, role)
    elif membership.role != role:
        # IdP-side role changed; sync.
        changes.append(("org_member", membership.role, role))
        membership.role = role
        logger.info(
            "OIDC updated role for user %s in org %s: %s",
            email,
            org.slug,
            role,
        )

    team = (
        await db.execute(
            select(Team).where(Team.org_id == org.id, Team.is_default.is_(True))
        )
    ).scalar_one_or_none()
    if team is None:
        team = (
            await db.execute(
                select(Team).where(Team.org_id == org.id, Team.slug == "default")
            )
        ).scalar_one_or_none()
        if team is None:
            team = Team(org_id=org.id, name="Default", slug="default", is_default=True)
            db.add(team)
            await db.flush()
        else:
            team.is_default = True
    team_member = (
        await db.execute(
            select(TeamMembership).where(
                TeamMembership.team_id == team.id, TeamMembership.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    if team_member is None:
        db.add(
            TeamMembership(
                team_id=team.id, user_id=user.id, role=role, provenance="sso"
            )
        )
    elif team_member.provenance in ("sso", "backfill") and team_member.role != role:
        changes.append(("team_membership", team_member.role, role))
        team_member.role = role

    for resource_type, old_role, new_role in changes:
        await log_audit_event(
            db,
            user_id=user.id,
            org_id=org.id,
            action=ACTION_MEMBER_ROLE_CHANGE,
            resource_type=resource_type,
            resource_id=user.id,
            details={"old_role": old_role, "new_role": new_role, "source": "oidc"},
        )
    await db.commit()

    return user
