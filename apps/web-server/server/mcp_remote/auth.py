"""Auth adapter for the Remote HTTP+SSE MCP server.

``TokenAuthMiddleware`` (the web-server's main bearer-token gate) validates
JWTs + the legacy ``settings.API_TOKEN``. It does NOT validate the
``acw_<urlsafe32>`` API keys minted via ``routes/api_keys.py``.

Per issue #83's design, the MCP control plane uses ``acw_`` keys — not the
admin-grade legacy token — so it can be scope-gated (``mcp:read`` /
``mcp:write``). This module bridges that gap with a thin DB-backed
validator.

Why not extend ``TokenAuthMiddleware`` instead?
- The legacy middleware sees every API route, including non-MCP ones. We
  don't want a key with only ``mcp:read`` to be able to GET ``/api/tasks``
  on the regular REST surface — that's the legacy bearer's job.
- Keeping the scope check local to the MCP module means the regular REST
  middleware stays exactly as-is; nothing about the v1.0 pilot's auth
  posture changes.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from server.database.engine import get_db
from server.database.models import ApiKey, Organization, OrgMember, User
from server.error_ref import InputRejectedError
from server.utils.roles import _role_level

MCP_READ_SCOPE = "mcp:read"
MCP_WRITE_SCOPE = "mcp:write"
API_SCOPE = "api"
# Scopes of a service key (#2194): an ownerless key whose scopes are all in
# this set. It may call the registry read (#2194) and the user grants read
# (#2315), each only with its own scope, and nothing else.
SERVICE_SCOPES = frozenset({"registry:read", "grants:read"})


def is_service_key(user_id: object, scopes: object) -> bool:
    """The one definition of a service key: ownerless, scopes inside the set."""
    found = frozenset(scopes or ())  # type: ignore[call-overload]
    return user_id is None and bool(found) and found <= SERVICE_SCOPES


def parse_scopes(raw: str | None) -> frozenset[str]:
    """Scopes from the comma-separated ``api_keys.scopes`` column."""
    return frozenset(s.strip() for s in (raw or "").split(",") if s.strip())


@dataclass(frozen=True)
class AuthenticatedKey:
    """Result of a successful ``acw_`` key validation."""

    key_id: str
    """API-key row id — recorded in audit logs."""

    scopes: frozenset[str]
    """Scopes attached to this key, parsed from the comma-separated DB column."""

    user_id: str | None
    """Resolved user id for audit attribution. May be None for legacy keys."""

    org_id: str | None = None
    raw_token: str = field(default="", repr=False)
    """Resolved org id from the ApiKey row. Used to scope audit log
    entries to the right organization (Epic #50 acceptance criterion #2)."""

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes

    @property
    def is_service_key(self) -> bool:
        return is_service_key(self.user_id, self.scopes)


class MCPAuthError(InputRejectedError):
    """Raised on auth failures; the SSE/JSON-RPC layer maps to HTTP 401/403."""


class ServiceKeyRefusedError(MCPAuthError):
    """A valid service key (#2194) where none is accepted.

    Carries the key so ``authenticate_rest_or_service_key`` can hand it to the
    one caller that accepts it without a second lookup.
    """

    def __init__(self, key: AuthenticatedKey) -> None:
        super().__init__("API key is not valid for this endpoint")
        self.key = key


def _hash_key(raw_key: str) -> str:
    """Same SHA-256 hex digest as ``routes/api_keys.py::_hash_key``.

    Re-implemented here (rather than imported) to avoid a circular-import
    risk when the MCP module mounts during ``main.py`` startup before
    ``routes/api_keys.py`` is fully imported. The hash is a 2-line
    function and unlikely to drift.
    """
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _strip_bearer(authorization: str | None) -> str | None:
    """Extract the raw token from ``Authorization: Bearer <token>``."""
    if not authorization:
        return None
    if not authorization.startswith("Bearer "):
        return None
    return authorization[7:].strip()


async def authenticate(authorization_header: str | None) -> AuthenticatedKey:
    """Validate an ``acw_`` API key from the request header.

    Raises ``MCPAuthError`` with a single-line message on:
    - Missing ``Authorization`` header
    - Non-Bearer scheme
    - Unknown key (hash doesn't match any row)
    - Key whose owner is missing or deactivated
    - Key whose organization is missing or deleted
    - Key with no scopes left after capping by the owner's current role
    - Expired key (``expires_at`` in the past)
    - A service key (#2194): refused on every entry point except the REST
      middleware, which calls ``authenticate_rest_or_service_key``

    Scope enforcement is the CALLER's job — this function only proves
    the key exists and is enabled. Use ``require_scope()`` after to
    gate specific tools.
    """
    raw = _strip_bearer(authorization_header)
    if not raw:
        raise MCPAuthError(
            "Missing or malformed Authorization header (expected 'Bearer <token>')"
        )

    digest = _hash_key(raw)

    async for session in get_db():
        key = replace(await _lookup_by_digest(session, digest), raw_token=raw)
        if key.is_service_key:
            raise ServiceKeyRefusedError(key)
        return key
    # get_db yields exactly once; if we got here, the dependency didn't
    # run — surface as an auth error rather than a silent pass.
    # Deliberately not "database session not available": that is our internal
    # state, and this raise is reachable by an unauthenticated caller
    # (Factory#718). Every other message in this module describes the caller's
    # own credential and stays verbatim.
    raise MCPAuthError("Authentication is temporarily unavailable")


async def authenticate_rest(authorization_header: str | None) -> AuthenticatedKey:
    """``authenticate`` plus the explicit ``api`` scope REST access needs (#1913).

    Refuses a service key (#2194), as ``authenticate`` does.

    MCP-only keys (``mcp:read`` etc.) must not act as their owner on REST.
    Service (M2M) keys have no owner and keep their pre-#1913 REST behaviour
    (Factory#312 scoped service tokens).
    """
    key = await authenticate(authorization_header)
    if key.user_id is not None and API_SCOPE not in key.scopes:
        raise MCPAuthError("API key lacks the 'api' scope")
    return key


async def authenticate_rest_or_service_key(
    authorization_header: str | None,
) -> AuthenticatedKey:
    """``authenticate_rest`` that also returns a service key (#2194).

    For the REST middleware only, which then limits a service key to the
    registry read. Every other caller refuses it.
    """
    try:
        return await authenticate_rest(authorization_header)
    except ServiceKeyRefusedError as refused:
        return refused.key


async def _lookup_by_digest(session: AsyncSession, digest: str) -> AuthenticatedKey:
    """DB query helper — separated for unit-test stubbing."""
    # ApiKey stores hashes as ``<8-char-preview>$<sha256-hex>`` (see
    # routes/api_keys.py::_store_key_hash). The digest we want to match
    # against is the part AFTER the ``$`` separator.
    stmt = select(ApiKey).where(ApiKey.key_hash.like(f"%${digest}"))
    result = await session.execute(stmt)
    row = result.scalar_one_or_none()
    if row is None:
        raise MCPAuthError("Invalid API key")
    # Revoke hard-deletes the row (no is_active on ApiKey); a SCIM-deprovisioned
    # owner is soft-deleted instead, so their keys must stop here (#1913).
    if row.user_id:
        owner = await session.get(User, row.user_id)
        if owner is None or not owner.is_active:
            raise MCPAuthError("API key owner is deactivated")
    if row.org_id:
        org = await session.get(Organization, row.org_id)
        if org is None or org.deleted_at is not None:
            raise MCPAuthError("API key organization is deleted")
    # SQLite hands back naive datetimes; they are stored as UTC.
    if row.expires_at is not None and row.expires_at.replace(
        tzinfo=row.expires_at.tzinfo or UTC
    ) <= datetime.now(UTC):
        raise MCPAuthError("API key has expired")

    scopes = parse_scopes(row.scopes)
    if row.user_id:
        scopes = await _cap_by_owner_role(session, row, scopes)
        if not scopes:
            raise MCPAuthError("API key has no scopes for its owner's current role")
    return AuthenticatedKey(
        key_id=str(row.id),
        scopes=scopes,
        user_id=str(row.user_id) if row.user_id else None,
        org_id=str(row.org_id) if row.org_id else None,
    )


async def _cap_by_owner_role(
    session: AsyncSession, row: ApiKey, scopes: frozenset[str]
) -> frozenset[str]:
    """Cap stored scopes by the owner's CURRENT role in the key's org (#1913).

    Same mapping as the mint-time cap (#1908): below member only ``mcp:read``,
    no membership no scopes. A demotion or removal therefore takes effect on
    the next call instead of surviving in the stored scopes.
    """
    role = (
        await session.execute(
            select(OrgMember.role).where(
                OrgMember.org_id == row.org_id, OrgMember.user_id == row.user_id
            )
        )
    ).scalar_one_or_none()
    if role is None:
        return frozenset()
    if _role_level(role) < _role_level("member"):
        return scopes & {MCP_READ_SCOPE}
    return scopes


def require_scope(key: AuthenticatedKey, scope: str) -> None:
    """Raise ``MCPAuthError`` unless the key has the named scope.

    Use this at the top of every tool handler:

        async def list_tasks(args):
            require_scope(current_key.get(), MCP_READ_SCOPE)
            ...
    """
    if not key.has_scope(scope):
        raise MCPAuthError(
            f"API key lacks required scope '{scope}'. "
            f"Mint a new key with the right scope via the web UI."
        )
