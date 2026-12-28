"""
Organization CRUD and member management routes.

Provides:
- POST   /api/orgs                          - Create organization
- GET    /api/orgs                          - List user's organizations
- GET    /api/orgs/{org_id}                 - Organization details
- PUT    /api/orgs/{org_id}                 - Update organization
- DELETE /api/orgs/{org_id}                 - Delete organization (owner only)
- POST   /api/orgs/{org_id}/members/invite  - Invite member by email
- GET    /api/orgs/{org_id}/members         - List members
- PUT    /api/orgs/{org_id}/members/{user_id} - Change member role
- DELETE /api/orgs/{org_id}/members/{user_id} - Remove member
- POST   /api/orgs/{org_id}/service-keys    - Mint a service key (#2194)
- GET    /api/orgs/{org_id}/service-keys    - List service keys
- DELETE /api/orgs/{org_id}/service-keys/{key_id} - Revoke a service key
- GET    /api/orgs/{org_id}/registry        - Projects and repositories, for a service key
- POST   /api/orgs/{org_id}/grants          - One user's project grants, for a service key
- GET    /api/orgs/{org_id}/registry/conflicts - Repository rows an admin has to fix
"""

import hashlib
import logging
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from factory_common.logsafe import sanitize_log
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from server import project_store
from server.database import ApiKey
from server.mcp_remote.auth import SERVICE_SCOPES, is_service_key, parse_scopes
from server.services.audit_service import (
    ACTION_GRANTS_READ,
    ACTION_REGISTRY_READ,
    ACTION_SERVICE_KEY_CREATE,
    ACTION_SERVICE_KEY_REVOKE,
    log_audit_event,
)
from server.tenancy import (
    TENANT_HEADER,
    multi_tenant_enabled,
    project_in_tenant,
    resolve_tenant,
    tenant_matches,
)
from server.utils.roles import ROLE_LEVELS, _role_level

from ..database import Organization, OrgMember, User
from ..database.engine import get_db
from ..utils.slug import slugify
from .auth_routes import get_current_user
from .project_authz import _team_grants, key_org_id, refuse_low_key

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/orgs", tags=["Organizations"])

# ---------------------------------------------------------------------------
# Role hierarchy
# ---------------------------------------------------------------------------

VALID_ROLES = set(ROLE_LEVELS.keys())


# ---------------------------------------------------------------------------
# Slug helpers
# ---------------------------------------------------------------------------


async def _ensure_unique_slug(
    db: AsyncSession, slug: str, exclude_org_id: str | None = None
) -> str:
    """Return a unique slug, appending a numeric suffix if necessary.

    If ``exclude_org_id`` is provided, the slug belonging to that org is
    excluded from the uniqueness check (used during updates).
    """
    candidate = slug
    counter = 1

    while True:
        query = select(Organization).where(Organization.slug == candidate)
        if exclude_org_id is not None:
            query = query.where(Organization.id != exclude_org_id)

        result = await db.execute(query)
        if result.scalar_one_or_none() is None:
            return candidate

        candidate = f"{slug}-{counter}"
        counter += 1

        # Safety valve to prevent infinite loops
        if counter > 100:
            import uuid as _uuid

            return f"{slug}-{_uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------------------
# Request / Response schemas
# ---------------------------------------------------------------------------


class CreateOrgRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    slug: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        description="URL-friendly slug. Auto-generated from name if omitted.",
    )


class UpdateOrgRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    slug: str | None = Field(default=None, min_length=1, max_length=255)
    plan: str | None = Field(default=None, max_length=50)
    settings_json: str | None = None


class InviteMemberRequest(BaseModel):
    email: EmailStr
    role: str = Field(default="member", description="Role: viewer, member, admin")


class UpdateMemberRoleRequest(BaseModel):
    role: str = Field(..., description="New role: viewer, member, admin, owner")


class OrgResponse(BaseModel):
    id: str
    name: str
    slug: str
    owner_id: str
    plan: str
    created_at: datetime
    member_count: int
    user_role: str

    class Config:
        from_attributes = True


class OrgMemberResponse(BaseModel):
    id: str
    user_id: str
    email: str
    name: str
    avatar_url: str | None
    role: str
    joined_at: datetime

    class Config:
        from_attributes = True


def _refuse_key_caller(request: Request) -> None:
    """Keys do not manage keys: an org admin's user key would otherwise pass."""
    principal = getattr(request.state, "user", None)
    if isinstance(principal, dict) and principal.get("api_key_id"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Service keys are managed by signed-in users only",
        )


# ---------------------------------------------------------------------------
# Dependency: require_org_role
# ---------------------------------------------------------------------------


class OrgRoleChecker:
    """Callable dependency that verifies the current user has at least the
    specified role within the organization identified by the ``org_id``
    path parameter.

    Usage::

        @router.get("/api/orgs/{org_id}/something")
        async def endpoint(
            membership: OrgMember = Depends(require_org_role("member")),
        ):
            ...
    """

    def __init__(self, minimum_role: str) -> None:
        if minimum_role not in VALID_ROLES:
            raise ValueError(
                f"Invalid minimum_role {minimum_role!r}. Must be one of {VALID_ROLES}"
            )
        self.minimum_role = minimum_role
        self.minimum_level = _role_level(minimum_role)

    async def __call__(
        self,
        org_id: str,
        request: Request,
        current_user: User = Depends(get_current_user),
        db: AsyncSession = Depends(get_db),
    ) -> OrgMember:
        if request.method not in ("GET", "HEAD"):
            refuse_low_key(request)
        principal = getattr(request.state, "user", None)
        if (
            isinstance(principal, dict)
            and principal.get("api_key_id")
            and principal.get("org_id") != org_id
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This API key is scoped to another organization",
            )
        # Verify the organization exists
        result = await db.execute(select(Organization).where(Organization.id == org_id))
        org = result.scalar_one_or_none()
        if org is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Organization not found",
            )

        # Verify user membership
        result = await db.execute(
            select(OrgMember).where(
                OrgMember.org_id == org_id,
                OrgMember.user_id == current_user.id,
            )
        )
        membership = result.scalar_one_or_none()
        if membership is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You are not a member of this organization",
            )

        # Verify role level
        if _role_level(membership.role) < self.minimum_level:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"This action requires at least '{self.minimum_role}' role. "
                    f"Your role is '{membership.role}'."
                ),
            )

        return membership


def require_org_role(minimum_role: str) -> OrgRoleChecker:
    """Factory that returns a FastAPI dependency for org-level role checking."""
    return OrgRoleChecker(minimum_role)


# ---------------------------------------------------------------------------
# Organization CRUD routes
# ---------------------------------------------------------------------------


@router.post(
    "",
    dependencies=[Depends(_refuse_key_caller)],
    response_model=OrgResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new organization",
)
async def create_organization(
    body: CreateOrgRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Create a new organization and add the current user as owner."""

    # Generate or validate slug
    raw_slug = slugify(body.slug) if body.slug else slugify(body.name)
    if not raw_slug:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unable to generate a valid slug from the provided name.",
        )

    slug = await _ensure_unique_slug(db, raw_slug)

    # Create the organization
    org = Organization(
        name=body.name,
        slug=slug,
        owner_id=current_user.id,
        plan="free",
    )
    db.add(org)
    await db.flush()

    # Add the creator as owner member
    membership = OrgMember(
        org_id=org.id,
        user_id=current_user.id,
        role="owner",
    )
    db.add(membership)
    await db.commit()
    await db.refresh(org)

    logger.info(
        f"Organization created: {org.name} (slug={org.slug}, "
        f"id={org.id}) by user {current_user.id}"
    )

    return OrgResponse(
        id=org.id,
        name=org.name,
        slug=org.slug,
        owner_id=org.owner_id,
        plan=org.plan,
        created_at=org.created_at,
        member_count=1,
        user_role="owner",
    )


@router.get(
    "",
    response_model=list[OrgResponse],
    summary="List organizations the current user belongs to",
)
async def list_organizations(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Return all organizations where the current user is a member.

    Each entry includes the member count and the user's role in that org.
    """

    # Subquery: member count per org
    member_count_sq = (
        select(
            OrgMember.org_id,
            func.count(OrgMember.id).label("member_count"),
        )
        .group_by(OrgMember.org_id)
        .subquery()
    )

    # Main query: join org with user's membership and the member count
    query = (
        select(
            Organization,
            OrgMember.role.label("user_role"),
            func.coalesce(member_count_sq.c.member_count, 0).label("member_count"),
        )
        .join(OrgMember, OrgMember.org_id == Organization.id)
        .outerjoin(member_count_sq, member_count_sq.c.org_id == Organization.id)
        .where(OrgMember.user_id == current_user.id)
        .order_by(Organization.name)
    )
    if (bound := key_org_id(request)) is not None:
        query = query.where(Organization.id == bound)

    result = await db.execute(query)
    rows = result.all()

    return [
        OrgResponse(
            id=org.id,
            name=org.name,
            slug=org.slug,
            owner_id=org.owner_id,
            plan=org.plan,
            created_at=org.created_at,
            member_count=member_count,
            user_role=user_role,
        )
        for org, user_role, member_count in rows
    ]


@router.get(
    "/{org_id}",
    response_model=OrgResponse,
    summary="Get organization details",
)
async def get_organization(
    org_id: str,
    membership: OrgMember = Depends(require_org_role("viewer")),
    db: AsyncSession = Depends(get_db),
):
    """Return details for a single organization. Requires membership."""

    # Fetch the org
    result = await db.execute(select(Organization).where(Organization.id == org_id))
    org = result.scalar_one_or_none()
    if org is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found",
        )

    # Count members
    count_result = await db.execute(
        select(func.count(OrgMember.id)).where(OrgMember.org_id == org_id)
    )
    member_count = count_result.scalar() or 0

    return OrgResponse(
        id=org.id,
        name=org.name,
        slug=org.slug,
        owner_id=org.owner_id,
        plan=org.plan,
        created_at=org.created_at,
        member_count=member_count,
        user_role=membership.role,
    )


@router.put(
    "/{org_id}",
    response_model=OrgResponse,
    summary="Update organization",
)
async def update_organization(
    org_id: str,
    body: UpdateOrgRequest,
    membership: OrgMember = Depends(require_org_role("admin")),
    db: AsyncSession = Depends(get_db),
):
    """Update organization fields. Requires admin or owner role."""

    # Fetch the org
    result = await db.execute(select(Organization).where(Organization.id == org_id))
    org = result.scalar_one_or_none()
    if org is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found",
        )

    # Apply updates
    if body.name is not None:
        org.name = body.name

    if body.slug is not None:
        new_slug = slugify(body.slug)
        if not new_slug:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid slug value.",
            )
        # Check uniqueness (excluding current org)
        slug_check = await db.execute(
            select(Organization).where(
                Organization.slug == new_slug,
                Organization.id != org_id,
            )
        )
        if slug_check.scalar_one_or_none() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"The slug '{new_slug}' is already in use.",
            )
        org.slug = new_slug

    if body.plan is not None:
        org.plan = body.plan

    if body.settings_json is not None:
        org.settings_json = body.settings_json

    await db.commit()
    await db.refresh(org)

    # Count members for response
    count_result = await db.execute(
        select(func.count(OrgMember.id)).where(OrgMember.org_id == org_id)
    )
    member_count = count_result.scalar() or 0

    logger.info(
        f"Organization updated: {sanitize_log(org.slug)} (id={sanitize_log(org.id)})"
    )

    return OrgResponse(
        id=org.id,
        name=org.name,
        slug=org.slug,
        owner_id=org.owner_id,
        plan=org.plan,
        created_at=org.created_at,
        member_count=member_count,
        user_role=membership.role,
    )


@router.delete(
    "/{org_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete organization (owner only)",
)
async def delete_organization(
    org_id: str,
    membership: OrgMember = Depends(require_org_role("owner")),
    db: AsyncSession = Depends(get_db),
):
    """Delete an organization and all its members. Requires owner role.

    This cascade-deletes OrgMember rows but does NOT delete the User
    accounts that were members.
    """

    # Fetch the org
    result = await db.execute(select(Organization).where(Organization.id == org_id))
    org = result.scalar_one_or_none()
    if org is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found",
        )

    # Delete all memberships first
    await db.execute(delete(OrgMember).where(OrgMember.org_id == org_id))

    # Delete the organization
    await db.delete(org)
    await db.commit()

    logger.info(f"Organization deleted: {org.slug} (id={org.id})")

    return None


# ---------------------------------------------------------------------------
# Member management routes
# ---------------------------------------------------------------------------


@router.post(
    "/{org_id}/members/invite",
    response_model=OrgMemberResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Invite a user to the organization by email",
)
async def invite_member(
    org_id: str,
    body: InviteMemberRequest,
    membership: OrgMember = Depends(require_org_role("admin")),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Invite a user to join the organization by their email address.

    Requires admin or owner role. The invited user must already have an
    account. The ``role`` field cannot be set to ``owner`` -- ownership
    transfer must be done through the role change endpoint.
    """

    # Validate the requested role
    if body.role not in VALID_ROLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid role '{body.role}'. Must be one of: {', '.join(sorted(VALID_ROLES))}",
        )

    if body.role == "owner":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot invite a user directly as owner. Use the role change endpoint instead.",
        )

    # Inviters can only assign roles at or below their own level
    if _role_level(body.role) > _role_level(membership.role):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You cannot assign a role higher than your own.",
        )

    # Look up the user by email
    result = await db.execute(select(User).where(User.email == body.email))
    target_user = result.scalar_one_or_none()
    if target_user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No user found with email '{body.email}'.",
        )

    # Check if user is already a member
    result = await db.execute(
        select(OrgMember).where(
            OrgMember.org_id == org_id,
            OrgMember.user_id == target_user.id,
        )
    )
    existing = result.scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This user is already a member of the organization.",
        )

    # Create the membership
    new_member = OrgMember(
        org_id=org_id,
        user_id=target_user.id,
        role=body.role,
        invited_by=current_user.id,
    )
    db.add(new_member)
    await db.commit()
    await db.refresh(new_member)

    logger.info(
        f"User {sanitize_log(target_user.email)} invited to org {sanitize_log(org_id)} "
        f"with role '{sanitize_log(body.role)}' by {sanitize_log(current_user.id)}"
    )

    return OrgMemberResponse(
        id=new_member.id,
        user_id=target_user.id,
        email=target_user.email,
        name=target_user.name,
        avatar_url=target_user.avatar_url,
        role=new_member.role,
        joined_at=new_member.joined_at,
    )


@router.get(
    "/{org_id}/members",
    response_model=list[OrgMemberResponse],
    summary="List organization members",
)
async def list_members(
    org_id: str,
    membership: OrgMember = Depends(require_org_role("viewer")),
    db: AsyncSession = Depends(get_db),
):
    """Return all members of the organization with user details.

    Requires at least viewer-level membership.
    """

    result = await db.execute(
        select(OrgMember, User)
        .join(User, User.id == OrgMember.user_id)
        .where(OrgMember.org_id == org_id)
        .order_by(OrgMember.joined_at)
    )
    rows = result.all()

    return [
        OrgMemberResponse(
            id=member.id,
            user_id=user.id,
            email=user.email,
            name=user.name,
            avatar_url=user.avatar_url,
            role=member.role,
            joined_at=member.joined_at,
        )
        for member, user in rows
    ]


@router.put(
    "/{org_id}/members/{user_id}",
    response_model=OrgMemberResponse,
    summary="Change a member's role",
)
async def update_member_role(
    org_id: str,
    user_id: str,
    body: UpdateMemberRoleRequest,
    membership: OrgMember = Depends(require_org_role("owner")),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Change the role of an organization member. Requires owner role.

    Constraints:
    - An owner cannot change their own role (must transfer ownership first).
    - If assigning the ``owner`` role to another user, ownership is
      transferred: the current owner is demoted to ``admin``.
    - There must always be at least one owner in the organization.
    """

    # Validate role
    if body.role not in VALID_ROLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid role '{body.role}'. Must be one of: {', '.join(sorted(VALID_ROLES))}",
        )

    # Cannot change own role
    if user_id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot change your own role. Transfer ownership to another member first.",
        )

    # Find the target membership
    result = await db.execute(
        select(OrgMember).where(
            OrgMember.org_id == org_id,
            OrgMember.user_id == user_id,
        )
    )
    target_membership = result.scalar_one_or_none()
    if target_membership is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Member not found in this organization.",
        )

    old_role = target_membership.role

    # If demoting an owner, ensure at least one owner remains
    if old_role == "owner" and body.role != "owner":
        owner_count_result = await db.execute(
            select(func.count(OrgMember.id)).where(
                OrgMember.org_id == org_id,
                OrgMember.role == "owner",
            )
        )
        owner_count = owner_count_result.scalar() or 0
        if owner_count <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot demote the last owner. Transfer ownership to another member first.",
            )

    # If promoting to owner, demote the current owner to admin
    if body.role == "owner":
        membership.role = "admin"

        # Also update the org's owner_id
        org_result = await db.execute(
            select(Organization).where(Organization.id == org_id)
        )
        org = org_result.scalar_one_or_none()
        if org is not None:
            org.owner_id = user_id

    target_membership.role = body.role
    await db.commit()
    await db.refresh(target_membership)

    # Load the user info for the response
    user_result = await db.execute(select(User).where(User.id == user_id))
    target_user = user_result.scalar_one_or_none()

    logger.info(
        "Member %s role changed from '%s' to '%s' in org %s by %s",
        sanitize_log(user_id),
        sanitize_log(old_role),
        sanitize_log(body.role),
        sanitize_log(org_id),
        sanitize_log(current_user.id),
    )

    return OrgMemberResponse(
        id=target_membership.id,
        user_id=target_membership.user_id,
        email=target_user.email if target_user else "",
        name=target_user.name if target_user else "",
        avatar_url=target_user.avatar_url if target_user else None,
        role=target_membership.role,
        joined_at=target_membership.joined_at,
    )


@router.delete(
    "/{org_id}/members/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a member from the organization",
)
async def remove_member(
    org_id: str,
    user_id: str,
    membership: OrgMember = Depends(require_org_role("viewer")),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Remove a member from the organization.

    Rules:
    - Owners and admins can remove any non-owner member.
    - Any member can remove themselves (self-leave), except owners.
    - Owners cannot remove themselves -- they must transfer ownership first.
    - Viewers and members can only remove themselves.
    """

    is_self_remove = user_id == current_user.id

    # Owner cannot self-remove
    if is_self_remove and membership.role == "owner":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Owners cannot remove themselves. Transfer ownership first.",
        )

    # Non-admin/owner users can only remove themselves
    if not is_self_remove and _role_level(membership.role) < _role_level("admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to remove other members.",
        )

    # Find the target membership
    result = await db.execute(
        select(OrgMember).where(
            OrgMember.org_id == org_id,
            OrgMember.user_id == user_id,
        )
    )
    target_membership = result.scalar_one_or_none()
    if target_membership is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Member not found in this organization.",
        )

    # Admins cannot remove owners
    if target_membership.role == "owner" and membership.role != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner can remove another owner.",
        )

    # Prevent removing the last owner (even by another owner)
    if target_membership.role == "owner":
        owner_count_result = await db.execute(
            select(func.count(OrgMember.id)).where(
                OrgMember.org_id == org_id,
                OrgMember.role == "owner",
            )
        )
        owner_count = owner_count_result.scalar() or 0
        if owner_count <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot remove the last owner. Transfer ownership first.",
            )

    await db.delete(target_membership)
    await db.commit()

    action = "left" if is_self_remove else "removed from"
    logger.info(
        "User %s %s org %s by %s",
        sanitize_log(user_id),
        sanitize_log(action),
        sanitize_log(org_id),
        sanitize_log(current_user.id),
    )

    return None


# ---------------------------------------------------------------------------
# Service keys (#2194): ownerless keys of one org, limited to SERVICE_SCOPES
# ---------------------------------------------------------------------------

_DB = Depends(get_db)
_ORG_ADMIN = Depends(require_org_role("admin"))


class ServiceKeyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255)
    scopes: list[str] = Field(min_length=1)
    expires_in_days: int = Field(ge=1, le=365)

    @field_validator("scopes")
    @classmethod
    def _only_service_scopes(cls, scopes: list[str]) -> list[str]:
        if not set(scopes) <= SERVICE_SCOPES:
            raise ValueError(f"Allowed scopes: {', '.join(sorted(SERVICE_SCOPES))}")
        return sorted(set(scopes))


def _service_key_view(key: ApiKey) -> dict[str, Any]:
    from server.routes.api_keys import _extract_preview  # noqa: PLC0415 - import cycle

    return {
        "id": key.id,
        "name": key.name,
        "scopes": sorted(parse_scopes(key.scopes)),
        "key_preview": _extract_preview(key.key_hash),
        "created_by": key.created_by,
        "created_at": key.created_at,
        "expires_at": key.expires_at,
        "last_used_at": key.last_used_at,
    }


@router.post("/{org_id}/service-keys", status_code=status.HTTP_201_CREATED)
async def create_service_key(
    org_id: str,
    body: ServiceKeyCreate,
    request: Request,
    membership: OrgMember = _ORG_ADMIN,
    db: AsyncSession = _DB,
) -> dict[str, Any]:
    """Mint a service key. The raw key is in this response and nowhere else."""
    _refuse_key_caller(request)
    tenant_id = None
    if multi_tenant_enabled():
        if not request.headers.get(TENANT_HEADER, "").strip():
            raise HTTPException(status_code=422, detail="Tenant required")
        tenant_id = resolve_tenant(request)
    from server.routes.api_keys import (  # noqa: PLC0415 - import cycle
        KEY_PREFIX,
        _store_key_hash,
    )

    raw_key = f"{KEY_PREFIX}{secrets.token_urlsafe(32)}"
    key = ApiKey(
        user_id=None,
        created_by=membership.user_id,
        org_id=org_id,
        tenant_id=tenant_id,
        key_hash=_store_key_hash(raw_key),
        name=body.name,
        scopes=",".join(body.scopes),
        # Naive UTC: the column is a naive DateTime and asyncpg rejects aware values.
        expires_at=(datetime.now(UTC) + timedelta(days=body.expires_in_days)).replace(
            tzinfo=None
        ),
    )
    db.add(key)
    await db.flush()
    await log_audit_event(
        db,
        user_id=membership.user_id,
        org_id=org_id,
        action=ACTION_SERVICE_KEY_CREATE,
        resource_type="api_key",
        resource_id=key.id,
        details={"scopes": body.scopes},
    )
    await db.commit()
    await db.refresh(key)
    return {**_service_key_view(key), "key": raw_key}


async def _service_keys(db: AsyncSession, org_id: str, tenant_id: str) -> list[ApiKey]:
    query = (
        select(ApiKey)
        .where(ApiKey.org_id == org_id, ApiKey.user_id.is_(None))
        .order_by(ApiKey.created_at.desc())
    )
    if multi_tenant_enabled():
        query = query.where(ApiKey.tenant_id == tenant_id)
    rows = await db.execute(query)
    # ownerless keys with other scopes (such as `api`) are not service keys
    return [
        k for k in rows.scalars() if is_service_key(k.user_id, parse_scopes(k.scopes))
    ]


@router.get("/{org_id}/service-keys")
async def list_service_keys(
    org_id: str,
    request: Request,
    _membership: OrgMember = _ORG_ADMIN,
    db: AsyncSession = _DB,
) -> list[dict[str, Any]]:
    _refuse_key_caller(request)
    return [
        _service_key_view(k)
        for k in await _service_keys(db, org_id, resolve_tenant(request))
    ]


@router.delete(
    "/{org_id}/service-keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def revoke_service_key(
    org_id: str,
    key_id: str,
    request: Request,
    membership: OrgMember = _ORG_ADMIN,
    db: AsyncSession = _DB,
) -> None:
    _refuse_key_caller(request)
    keys = await _service_keys(db, org_id, resolve_tenant(request))
    key = next((k for k in keys if k.id == key_id), None)
    if key is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Service key not found"
        )
    scopes = sorted(parse_scopes(key.scopes))
    await db.delete(key)
    await log_audit_event(
        db,
        user_id=membership.user_id,
        org_id=org_id,
        action=ACTION_SERVICE_KEY_REVOKE,
        resource_type="api_key",
        resource_id=key_id,
        details={"scopes": scopes},
    )
    await db.commit()


# ---------------------------------------------------------------------------
# Registry read (#2194): the projects of an org and their repositories
# ---------------------------------------------------------------------------

REGISTRY_SCOPE = "registry:read"
GRANTS_SCOPE = "grants:read"


async def _service_key(
    request: Request,
    org_id: str,
    db: AsyncSession,
    scope: str = REGISTRY_SCOPE,
    action: str = ACTION_REGISTRY_READ,
) -> ApiKey:
    """The calling service key of ``org_id`` holding ``scope``; the same 404 for everyone else.

    No ``get_current_user`` and no role check: users, user keys, the legacy
    token and dev-mode callers all get the answer an unknown org gets.
    """
    state_user = getattr(request.state, "user", None)
    principal: dict[str, Any] = state_user if isinstance(state_user, dict) else {}
    key_id = principal.get("api_key_id")
    key: ApiKey | None = None
    if (
        key_id
        and principal.get("scoped_service")
        and is_service_key(principal.get("id"), principal.get("scopes"))
        and scope in (principal.get("scopes") or ())
        and principal.get("org_id") == org_id
    ):
        key = await db.get(ApiKey, key_id)
        # the tenant comes from the key, never from a header the caller controls
        if key is not None and multi_tenant_enabled() and not key.tenant_id:
            key = None
    if key is None:
        if key_id:
            # org_id stays NULL: an unknown org id would break the FK
            await log_audit_event(
                db,
                action=action,
                resource_type="organization",
                details={
                    "api_key_id": key_id,
                    "org_id": org_id[:64],
                    "outcome": "denied",
                },
            )
            await db.commit()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return key


@router.get("/{org_id}/registry")
async def read_registry(
    org_id: str,
    request: Request,
    include_archived: str = "false",
    db: AsyncSession = _DB,
) -> dict[str, Any]:
    """Every project of the org with its repositories. No paths, no settings."""
    # the query value is read as text and only after the caller is accepted:
    # a typed parameter would answer 422 before the uniform 404
    key = await _service_key(request, org_id, db)
    projects = await project_store.aregistry(
        org_id, include_archived.strip().lower() in ("1", "true", "yes", "on")
    )
    projects = [p for p in projects if tenant_matches(p["tenant_id"], key.tenant_id)]
    for project in projects:
        del project["tenant_id"]

    now = datetime.now(UTC).replace(tzinfo=None)
    await db.execute(
        update(ApiKey)
        .where(
            ApiKey.id == key.id,
            or_(
                ApiKey.last_used_at.is_(None),
                ApiKey.last_used_at < now - timedelta(seconds=60),
            ),
        )
        .values(last_used_at=now)
    )
    await log_audit_event(
        db,
        org_id=org_id,
        action=ACTION_REGISTRY_READ,
        resource_type="organization",
        resource_id=org_id,
        details={
            "api_key_id": key.id,
            "project_count": len(projects),
            "outcome": "ok",
        },
    )
    await db.commit()
    return {"org_id": org_id, "projects": projects}


class GrantsLookup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)


@router.post(
    "/{org_id}/grants",
    responses={
        422: {
            "description": "Invalid request",
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "properties": {"detail": {"const": "Invalid request"}},
                        "required": ["detail"],
                    },
                },
            },
        },
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {"schema": GrantsLookup.model_json_schema()}
            },
        }
    },
)
async def read_grants(
    org_id: str,
    request: Request,
    db: AsyncSession = _DB,
) -> dict[str, Any]:
    """Read one user's project roles in the service key's org and tenant."""
    key = await _service_key(request, org_id, db, GRANTS_SCOPE, ACTION_GRANTS_READ)
    try:
        email = GrantsLookup.model_validate(await request.json()).email
    except (ValueError, RecursionError):
        await log_audit_event(
            db,
            org_id=org_id,
            action=ACTION_GRANTS_READ,
            resource_type="organization",
            resource_id=org_id,
            details={
                "api_key_id": key.id,
                "project_count": 0,
                "org_admin": False,
                "outcome": "invalid_request",
            },
        )
        await db.commit()
        raise HTTPException(status_code=422, detail="Invalid request") from None

    membership = (
        await db.execute(
            select(User.id, OrgMember.role)
            .join(OrgMember, OrgMember.user_id == User.id)
            .where(
                User.email == email,
                User.is_active.is_(True),
                OrgMember.org_id == org_id,
            )
        )
    ).one_or_none()
    org_admin = False
    projects: list[dict[str, str]] = []
    if membership is not None:
        user_id, org_role = membership
        org_admin = org_role in ("admin", "owner")
        listed: dict[str, dict[str, object]] = {
            project["id"]: {"org_id": org_id, "team_id": project["team_id"]}
            for project in await project_store.aregistry(org_id, include_archived=False)
            if tenant_matches(project["tenant_id"], key.tenant_id)
        }
        # One batched read for every project, not one per project (#2337).
        grants = await _team_grants({"id": user_id, "org_id": org_id}, listed, db)
        projects = sorted(
            (
                {"id": project_id, "role": role}
                for project_id, (role, _) in grants.items()
                if role is not None and _role_level(role) >= ROLE_LEVELS["viewer"]
            ),
            key=lambda project: project["id"],
        )

    now = datetime.now(UTC).replace(tzinfo=None)
    await db.execute(
        update(ApiKey)
        .where(
            ApiKey.id == key.id,
            or_(
                ApiKey.last_used_at.is_(None),
                ApiKey.last_used_at < now - timedelta(seconds=60),
            ),
        )
        .values(last_used_at=now)
    )
    await log_audit_event(
        db,
        org_id=org_id,
        action=ACTION_GRANTS_READ,
        resource_type="organization",
        resource_id=org_id,
        details={
            "api_key_id": key.id,
            "project_count": len(projects),
            "org_admin": org_admin,
            "subject": hashlib.sha256(email.lower().encode()).hexdigest()[:16],
            "outcome": "ok",
        },
    )
    await db.commit()
    return {"org_id": org_id, "org_admin": org_admin, "projects": projects}


@router.get("/{org_id}/registry/conflicts")
async def list_registry_conflicts(
    org_id: str,
    request: Request,
    _membership: OrgMember = _ORG_ADMIN,
) -> list[dict[str, Any]]:
    """Repository rows in conflict or with an unknown provider."""
    conflicts = await project_store.aregistry_conflicts(org_id)
    return [
        row for row in conflicts if project_in_tenant(row.pop("tenant_id"), request)
    ]
