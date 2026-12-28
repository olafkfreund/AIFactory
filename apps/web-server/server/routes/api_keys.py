"""
API key management routes for programmatic access.

Provides:
- POST   /api/keys           - Generate a new API key
- GET    /api/keys           - List current user's API keys
- DELETE /api/keys/{key_id}  - Revoke (delete) an API key
"""

import hashlib
import logging
import secrets
from datetime import UTC, datetime, timedelta
from typing import Literal

from factory_common.logsafe import sanitize_log
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from server.mcp_remote.auth import MCP_READ_SCOPE, parse_scopes

from ..database import ApiKey, OrgMember, User
from ..database.engine import get_db
from .auth_routes import get_current_user
from .organizations import _role_level
from .project_authz import (
    ACCOUNT_CHANGE,
    ADMIN_SCOPE,
    key_org_id,
    require_admin_principal,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/keys", tags=["API Keys"])

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

KEY_PREFIX = "acw_"
KEY_PREVIEW_LENGTH = 8  # Number of chars from the raw key to show as preview

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _hash_key(raw_key: str) -> str:
    """Return the SHA-256 hex digest of a raw API key."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _store_key_hash(raw_key: str) -> str:
    """Build the stored value: ``prefix$sha256hex``.

    The first *KEY_PREVIEW_LENGTH* characters of the raw key are preserved
    so that the list endpoint can show a short preview without ever storing
    the full key in plaintext.
    """
    preview = raw_key[:KEY_PREVIEW_LENGTH]
    digest = _hash_key(raw_key)
    return f"{preview}${digest}"


def _extract_preview(stored_hash: str) -> str:
    """Extract the key preview from the stored hash value.

    Returns the prefix portion before the ``$`` separator.  Falls back to
    ``acw_****`` if the stored value uses an older format without a preview.
    """
    if "$" in stored_hash:
        return stored_hash.split("$", 1)[0]
    return "acw_****"


def _extract_digest(stored_hash: str) -> str:
    """Extract the raw SHA-256 digest from the stored hash value."""
    if "$" in stored_hash:
        return stored_hash.split("$", 1)[1]
    return stored_hash


# ---------------------------------------------------------------------------
# Request / Response schemas
# ---------------------------------------------------------------------------


class CreateApiKeyRequest(BaseModel):
    name: str = Field(
        ..., min_length=1, max_length=255, description="Human-readable name for the key"
    )
    org_id: str = Field(..., description="Organization ID this key is scoped to")
    scopes: list[str] | None = Field(
        default=None,
        description="Optional list of permission scopes (e.g. ['read', 'write'])",
    )
    expires_in_days: int | None = Field(
        default=None,
        gt=0,
        le=365,
        description="Optional expiration in days from now (max 365)",
    )
    autonomy_ceiling: Literal["low", "medium", "hard"] | None = Field(
        default=None,
        description="Optional most autonomous tier this key's agent may act at",
    )


class ApiKeyResponse(BaseModel):
    id: str
    name: str
    org_id: str
    scopes: list[str] | None
    key_preview: str
    last_used_at: datetime | None
    expires_at: datetime | None
    created_at: datetime
    autonomy_ceiling: str | None = None
    agent_identity: str | None = None

    class Config:
        from_attributes = True


class CreateApiKeyResponse(ApiKeyResponse):
    """Returned only on key creation. Contains the raw key which cannot be
    retrieved again after this response."""

    raw_key: str = Field(
        ...,
        description="The full API key. Store it securely -- it cannot be retrieved again.",
    )


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.post(
    "",
    response_model=CreateApiKeyResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Generate a new API key",
)
async def create_api_key(
    body: CreateApiKeyRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Generate a new API key for the current user within an organization.

    The raw key is returned **only** in this response and is never stored in
    plaintext.  Only a SHA-256 hash (plus a short preview prefix) is persisted.
    """

    # Verify user is a member of the specified organization
    result = await db.execute(
        select(OrgMember).where(
            OrgMember.org_id == body.org_id,
            OrgMember.user_id == current_user.id,
        )
    )
    membership = result.scalar_one_or_none()
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a member of this organization",
        )

    # Keys cannot mint keys: otherwise a key holder could issue itself a new
    # key without the ceiling its own key carries (Factory#1960).
    principal = getattr(request.state, "user", None)
    if isinstance(principal, dict) and principal.get("api_key_id"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API keys cannot be created with an API key",
        )

    # A viewer may only read; remote MCP gates write tools on the key's scope
    # alone, so a viewer must not mint a write scope (#1908, Factory#312).
    if _role_level(membership.role) < _role_level("member") and set(
        body.scopes or ()
    ) - {MCP_READ_SCOPE}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Scopes beyond 'mcp:read' require the 'member' org role",
        )

    # Setting a ceiling is an org-admin decision. No ceiling stays open to
    # members for backward compatibility; slice 2 must close that before the
    # ceiling gates merges (see the #1960 spec).
    if body.autonomy_ceiling is not None and _role_level(membership.role) < _role_level(
        "admin"
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Setting an autonomy ceiling requires the 'admin' org role",
        )

    # The `admin` scope opens deployment secrets and host actions. Parsed as the
    # stored string is, so "api,admin" in one entry does not slip through.
    if ADMIN_SCOPE in parse_scopes(",".join(body.scopes or ())):
        await require_admin_principal(principal, db)

    # Generate a secure random key with the acw_ prefix
    raw_key = f"{KEY_PREFIX}{secrets.token_urlsafe(32)}"

    # Compute expiration if requested
    expires_at: datetime | None = None
    if body.expires_in_days is not None:
        # Naive UTC: the column is a naive DateTime and asyncpg rejects aware values.
        expires_at = (datetime.now(UTC) + timedelta(days=body.expires_in_days)).replace(
            tzinfo=None
        )

    # Serialize scopes as comma-separated string for storage
    scopes_str: str | None = None
    if body.scopes is not None:
        scopes_str = ",".join(body.scopes)

    # Create the API key record
    api_key = ApiKey(
        user_id=current_user.id,
        org_id=body.org_id,
        key_hash=_store_key_hash(raw_key),
        name=body.name,
        scopes=scopes_str,
        expires_at=expires_at,
        autonomy_ceiling=body.autonomy_ceiling,
    )
    db.add(api_key)
    await db.commit()
    await db.refresh(api_key)

    logger.info(
        f"API key created: {sanitize_log(api_key.name)} (id={sanitize_log(api_key.id)}) "
        f"for user {sanitize_log(current_user.id)} in org {sanitize_log(body.org_id)}"
    )

    return CreateApiKeyResponse(
        id=api_key.id,
        name=api_key.name,
        org_id=api_key.org_id,
        scopes=body.scopes,
        key_preview=raw_key[:KEY_PREVIEW_LENGTH],
        last_used_at=api_key.last_used_at,
        expires_at=api_key.expires_at,
        created_at=api_key.created_at,
        autonomy_ceiling=api_key.autonomy_ceiling,
        agent_identity=api_key.agent_identity,
        raw_key=raw_key,
    )


@router.get(
    "",
    response_model=list[ApiKeyResponse],
    summary="List current user's API keys",
)
async def list_api_keys(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Return all API keys belonging to the current user.

    The response includes metadata and a short preview of each key but
    never the full key or its hash.
    """

    query = select(ApiKey).where(ApiKey.user_id == current_user.id)
    if (bound := key_org_id(request)) is not None:
        query = query.where(ApiKey.org_id == bound)
    result = await db.execute(query.order_by(ApiKey.created_at.desc()))
    keys = result.scalars().all()

    return [
        ApiKeyResponse(
            id=key.id,
            name=key.name,
            org_id=key.org_id,
            scopes=key.scopes.split(",") if key.scopes else None,
            key_preview=_extract_preview(key.key_hash),
            last_used_at=key.last_used_at,
            expires_at=key.expires_at,
            created_at=key.created_at,
            autonomy_ceiling=key.autonomy_ceiling,
            agent_identity=key.agent_identity,
        )
        for key in keys
    ]


@router.delete(
    "/{key_id}",
    dependencies=ACCOUNT_CHANGE,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke (delete) an API key",
)
async def revoke_api_key(
    key_id: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Revoke an API key by deleting it.

    Only the owner of the key (the user who created it) can revoke it.
    """

    # Verify the key exists and belongs to the current user
    query = select(ApiKey).where(
        ApiKey.id == key_id,
        ApiKey.user_id == current_user.id,
    )
    if (bound := key_org_id(request)) is not None:
        query = query.where(ApiKey.org_id == bound)
    result = await db.execute(query)
    api_key = result.scalar_one_or_none()
    if api_key is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="API key not found or does not belong to you",
        )

    key_name = api_key.name
    await db.delete(api_key)
    await db.commit()

    logger.info(
        "API key revoked: %s (id=%s) by user %s",
        sanitize_log(key_name),
        sanitize_log(key_id),
        sanitize_log(current_user.id),
    )

    return None
