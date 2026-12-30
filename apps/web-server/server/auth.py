"""
Authentication middleware for Magestic AI Web Server.

Supports dual authentication:
1. JWT tokens (primary) - validated via python-jose, populates request.state.user
2. Legacy bearer token (fallback) - simple string comparison for API key access
3. Scoped ``acw_`` API keys - per-org/project keys minted in Settings → API Keys.

Public paths (no auth required): /api/auth/*, /api/health, static assets, etc.

Legacy wildcard API_TOKEN (DEPRECATED — #555)
---------------------------------------------
The legacy ``API_TOKEN`` is shared across Factory siblings and grants
host-wide access while ``LEGACY_SHARED_TOKEN_FULL_ACCESS`` is enabled.
It is RETAINED for backward compatibility — notably the
PFactory->AIFactory machine-to-machine path that ships ``APP_API_TOKEN`` — but
is deprecated. Every authentication via the wildcard token emits a warning.
New machine-to-machine and
programmatic integrations should mint scoped per-org ``acw_`` keys instead,
which carry org/project scope rather than wildcard admin.

SAML sessions (Epic #35 #41)
-----------------------------
SAML-minted access tokens are identical in shape to locally-minted and
OIDC-minted tokens: ``{"sub": ..., "email": ..., "role": ..., "type":
"access", "exp": ..., "iat": ...}``.  No changes to the JWT decoder are
needed — ``_try_decode_jwt`` already handles them.

The SAML flow endpoints (``/api/auth/saml/login``, ``/api/auth/saml/acs``,
``/api/auth/saml/metadata``) and the IdP discovery endpoint
(``/api/auth/identity-providers``) are covered by the existing
``/api/auth/`` prefix in ``PUBLIC_PREFIXES``, so they bypass JWT validation
before the routes module runs — consistent with how the OIDC endpoints are
handled.

SCIM (Epic #35 #41)
--------------------
``/scim/v2/*`` uses its own Bearer-token middleware (``scim/auth.py``) —
the portal JWT is not valid there.  Adding the prefix to ``PUBLIC_PREFIXES``
lets the SCIM Bearer middleware run without the JWT middleware rejecting the
request first.
"""

import hmac
import logging
import re
from contextlib import suppress
from functools import lru_cache
from typing import Any
from weakref import WeakKeyDictionary

from fastapi import Request, WebSocket, status
from jose import JWTError, jwt
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse, Response

from .config import get_settings
from .services import audit_siem


def _pod_route_exempt(path: str, method: str) -> bool:
    match = re.fullmatch(
        r"/api/investigations/[0-9a-f-]{36}/pod/(log|run-tests|report|lease|config)",
        path,
    )
    return bool(
        match
        and method
        == {
            "log": "POST",
            "run-tests": "POST",
            "report": "POST",
            "lease": "GET",
            "config": "GET",
        }[match.group(1)]
    )


logger = logging.getLogger(__name__)

# The WS-terminal ``?token=`` query param emits a one-time warning (#555).


def _warn_legacy_api_token_once() -> None:
    """Emit a deprecation warning for legacy wildcard API_TOKEN use.

    The legacy ``API_TOKEN`` grants host-wide access while enabled and is shared
    across Factory siblings (#555). It remains a documented fallback for
    PFactory->AIFactory M2M (``APP_API_TOKEN``), but new integrations should mint
    scoped per-org ``acw_`` keys (Settings → API Keys) instead, which carry
    org/project scope rather than wildcard admin.
    """
    logger.warning(
        "DEPRECATED: request authenticated via the legacy wildcard "
        "API_TOKEN, which grants host-wide service access shared across "
        "Factory siblings. Migrate machine-to-machine traffic to scoped "
        "acw_ keys (Settings → API Keys). This token is retained only for "
        "backward compatibility (#555)."
    )


@lru_cache(maxsize=1)
def _warn_ws_query_token_once() -> None:
    """Emit a one-time deprecation warning for WS ``?token=`` query auth (#555).

    Passing a bearer token in the URL leaks it into proxy/access logs and
    browser history — especially dangerous for the PTY/shell terminal socket.
    Clients should send ``Authorization: Bearer <token>`` instead.

    ``lru_cache`` rather than a module-level flag: it says "run once" without a
    `global` (which the stricter PFactory/TFactory ruff configs flag as
    PLW0603), and it gives tests a clean reset via ``cache_clear()``. Keeping
    the mechanism identical across the three services is the point - this helper
    exists in all of them and they should not drift on cosmetics.
    """
    logger.warning(
        "DEPRECATED: WebSocket token supplied via the ?token= query "
        "param, which leaks into proxy/access logs and browser history. "
        "Send it via the 'Authorization: Bearer <token>' header instead "
        "(#555)."
    )


def _ws_extract_token(websocket: WebSocket) -> str | None:
    """Pull the bearer token from a WebSocket, preferring the header (#555).

    Order: ``Authorization: Bearer <token>`` header first, then the legacy
    ``?token=`` query param. Using the query param emits a one-time deprecation
    warning since it leaks the token into logs/history. Returns ``None`` when no
    token is present.
    """
    auth_header = websocket.headers.get("authorization")
    if auth_header and auth_header.startswith("Bearer "):
        return auth_header[7:]

    # Backward-compatible fallback: token in the URL query string.
    query_token = websocket.query_params.get("token")
    if query_token:
        _warn_ws_query_token_once()
        return query_token

    return None


def _is_legacy_api_token(token: str) -> bool:
    """Constant-time match of a presented token against the legacy API_TOKEN.

    Uses ``hmac.compare_digest`` to avoid the timing oracle of ``==`` (#324
    M1). An unset ``API_TOKEN`` never matches, so the legacy path can't be
    enabled by an empty configured token.
    """
    configured = get_settings().API_TOKEN
    if not configured or not token:
        return False
    return hmac.compare_digest(token, configured)


async def _audit_auth_failure(request: HTTPConnection, reason: str) -> None:
    """Record a chained audit event for a rejected credential (Factory#313).

    Emitted only when a token was PRESENTED and rejected (invalid / expired /
    unknown ``acw_`` key) — not for the unauthenticated "no token" probes, which
    are high-volume, low-signal noise. The middleware has no request-scoped DB
    session, so this uses the background writer (now hash-chained). No token
    material is stored, only a coarse reason + path.

    Fail-safe: any failure here is swallowed so audit logging can never turn a
    401 into a 500.

    ponytail: unbounded 1 write per rejected token; a credential-stuffing flood
    amplifies to one chained DB write each. Add IP-based rate-limiting/coalescing
    here if that write volume ever bites.
    """
    try:
        from .services.audit_service import ACTION_AUTH_FAILURE, log_audit_event_bg

        await log_audit_event_bg(
            action=ACTION_AUTH_FAILURE,
            resource_type="auth",
            details={"reason": reason, "path": request.url.path},
            ip=request.client.host if request.client else None,
        )
        # SIEM stream the security-alerts rule reads (#2079); off unless configured.
        # No path: it can carry ids; it stays in the DB row above.
        audit_siem.schedule(
            ACTION_AUTH_FAILURE,
            resource_type="auth",
            reason=reason,
            ip=request.client.host if request.client else None,
        )
    except Exception:  # pragma: no cover - defensive; bg already swallows
        logger.warning("Failed to record auth-failure audit event", exc_info=True)


def _try_decode_jwt(token: str) -> dict | None:
    """Attempt to decode a JWT access token.

    Returns the decoded payload dict on success, or ``None`` if the token
    is not a valid JWT (e.g. it is a legacy API token).
    """
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=[settings.JWT_ALGORITHM],
        )
        # Only accept access tokens (not refresh tokens)
        if payload.get("type") != "access":
            return None
        return payload
    except JWTError:
        return None


# Open sockets whose credential could predate an SSO bind, so the bind can close
# them (#2297). Per process: other replicas are not reached.
_bindable_sockets: WeakKeyDictionary[WebSocket, str] = WeakKeyDictionary()


async def close_sockets_from_before_bind(user_id: str) -> None:
    for websocket, owner in list(_bindable_sockets.items()):
        if owner == user_id:
            with suppress(Exception):  # already closed
                await websocket.close(code=4401, reason="Session ended; sign in again")


async def predates_sso_bind(payload: dict[str, Any]) -> bool:
    """True for an access token issued before its account was bound to SSO (#2297).

    Whoever registered the account may still hold one, so it stops at the bind
    instead of at its expiry.
    """
    if payload.get("sso"):
        return False
    # Lazy: the OIDC and DB modules would form an import cycle.
    from .oidc.client import is_oidc_enabled  # noqa: PLC0415

    if not is_oidc_enabled():
        return False
    from sqlalchemy import select  # noqa: PLC0415

    from .database import User, engine  # noqa: PLC0415

    async with engine.async_session_factory() as db:
        sub = await db.scalar(
            select(User.oidc_sub).where(User.id == payload.get("sub"))
        )
    return sub is not None


# Existing callers still pass this flag; scopes are always exposed.
# The only route a service key (#2194) may call. Anchored: no sub-paths.
# The only (method, path) pairs a service key may reach (#2194, #2315).
_SERVICE_KEY_ROUTES = (
    ("GET", re.compile(r"/api/orgs/[^/]+/registry")),
    ("POST", re.compile(r"/api/orgs/[^/]+/grants")),
)


def _acw_principal(key, *, scoped_service_tokens_enabled: bool = False) -> dict:  # noqa: ARG001
    """Build the principal for a validated ``acw_`` key."""
    return {
        "id": key.user_id,
        "email": None,
        "role": "user",
        "org_id": key.org_id,
        "api_key_id": key.key_id,
        "is_service": False,
        "scopes": sorted(key.scopes),
        "scoped_service": key.user_id is None,
    }


async def _ws_acw_principal(token: str) -> dict[str, object] | None:
    try:
        # Lazy, as on the REST path: the DB-backed module would form an import cycle.
        from .mcp_remote.auth import authenticate_rest  # noqa: PLC0415

        key = await authenticate_rest(f"Bearer {token}")
        # shortcut: ownerless keys rejected on WS; revisit with Phase 4 scope enforcement
        if key.user_id is None:
            return None
        return _acw_principal(key)
    except Exception as exc:  # noqa: BLE001 — any validator failure denies WS auth (4401)
        # Class only, never the token: tells a DB outage from a bad key (#312).
        logger.warning("WS key validation failed: %s", type(exc).__name__)
        return None


class TokenAuthMiddleware(BaseHTTPMiddleware):
    """Middleware to validate bearer token on API routes.

    Authentication strategy (tried in order):
    1. If the token is a valid JWT access token, populate
       ``request.state.user`` with the decoded claims and allow the request.
    2. If the token matches the legacy ``settings.API_TOKEN``, set
       ``request.state.user = None`` (backward compatible) and allow.
    3. Otherwise reject with 401.
    """

    # Paths that don't require authentication
    PUBLIC_PATHS = {
        "/",
        "/index.html",
        "/favicon.ico",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/api/health",
        "/api/logs/frontend",  # Allow frontend error logs without auth
        # #2174: GitHub sends no portal token. The route checks the HMAC of each
        # request itself and is 404 without AIFACTORY_INTAKE_WEBHOOK_SECRET.
        "/api/intake/webhook/github",
    }

    # Path prefixes that don't require authentication
    PUBLIC_PREFIXES = (
        "/assets/",
        "/static/",
        "/api/auth/",  # Auth endpoints (register, login, refresh, logout)
        # Includes /api/auth/saml/* and /api/auth/identity-providers
        "/api/email/auth/",  # OAuth callbacks (redirect from Microsoft/Google)
        # SCIM 2.0 (Epic #35 #41) — uses its own static Bearer-token auth
        # (``scim/auth.py``).  Bypassing the JWT middleware here lets the
        # SCIM Bearer middleware validate the request instead of getting a
        # JWT-middleware 401 first.
        "/scim/v2/",
        # Remote MCP control plane (Epic #50 / Issue #83). The legacy
        # TokenAuthMiddleware validates JWT + the legacy API_TOKEN;
        # MCP clients send their ``acw_<key>`` instead, validated by
        # ``mcp_remote.auth.authenticate`` inside the route handler.
        # Adding the prefix here so the middleware doesn't 401 those
        # requests before our adapter runs.  Routes are only mounted
        # when AIFACTORY_MCP_REMOTE_ENABLED=true, so this prefix is a
        # no-op on the default v1.0 pilot deployment.
        "/api/mcp-remote/",
        # Stdio MCP control-plane proxy (Issue #154). Same shape as
        # mcp-remote: the proxy handlers do their own ``acw_`` key
        # validation via ``mcp_stdio.auth.require_acw_scope``, so this
        # middleware must let those requests through without checking
        # JWT/legacy first.
        "/api/mcp-stdio/",
    )

    async def _dispatch_acw(
        self, request: Request, call_next: RequestResponseEndpoint, token: str
    ) -> Response | None:
        """Strategy 3: the response for a valid ``acw_`` key, else ``None``."""
        try:
            from .mcp_remote.auth import (
                authenticate_rest_or_service_key,
                is_service_key,
            )

            key = await authenticate_rest_or_service_key(f"Bearer {token}")
            # A service key (#2194) reaches the registry read and no other
            # route: refused here, before any handler or dependency runs.
            if is_service_key(key.user_id, key.scopes) and not any(
                request.method == method and pattern.fullmatch(request.url.path)
                for method, pattern in _SERVICE_KEY_ROUTES
            ):
                return JSONResponse(
                    {"error": "Forbidden"},
                    status_code=status.HTTP_403_FORBIDDEN,
                )
            request.state.user = _acw_principal(key)
            return await call_next(request)
        except Exception:
            # Unknown/disabled/expired acw_ key → fall through to 401.
            return None

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        auth_header = request.headers.get("Authorization")

        # Initialize user state to None for every request
        request.state.user = None
        request.state.auth_transport = "bearer" if auth_header is not None else None

        # Skip all auth when disabled (development mode).
        # Populate request.state.user with the default user so that routes
        # using ``Depends(get_current_user)`` work too — the engine creates
        # the "default" user row on startup when DISABLE_AUTH is set.
        settings = get_settings()
        if settings.DISABLE_AUTH:
            request.state.user = {
                "id": "default",
                "email": "default@localhost",
                "role": "admin",
                "is_service": True,
            }
            return await call_next(request)

        # Skip auth for public paths
        if path in self.PUBLIC_PATHS or _pod_route_exempt(path, request.method):
            return await call_next(request)

        # Skip auth for public prefixes (static files + auth routes) and for
        # non-API paths (SPA routes handled by static files)
        if path.startswith(self.PUBLIC_PREFIXES) or not path.startswith("/api"):
            return await call_next(request)

        # --- Authenticate API routes ---
        # Accept the token from the Authorization: Bearer header, OR fall back
        # to the `access_token` cookie set by the OIDC login callback (HttpOnly
        # cookie session). Without this, SSO logins set a cookie the middleware
        # ignored, so the SPA bounced straight back to /login.
        token = None
        if auth_header:
            if not auth_header.startswith("Bearer "):
                return JSONResponse(
                    {"error": "Invalid Authorization header format"},
                    status_code=status.HTTP_401_UNAUTHORIZED,
                )
            token = auth_header[7:]  # Remove "Bearer " prefix
        else:
            token = request.cookies.get("access_token")
            request.state.auth_transport = request.state.auth_transport or (
                "cookie" if token else None
            )

        if not token:
            return JSONResponse(
                {"error": "Missing Authorization header"},
                status_code=status.HTTP_401_UNAUTHORIZED,
            )

        # Strategy 1: Try JWT validation
        jwt_payload = _try_decode_jwt(token)
        if jwt_payload is not None and await predates_sso_bind(jwt_payload):
            return JSONResponse(
                {"error": "Session ended; sign in again"},
                status_code=status.HTTP_401_UNAUTHORIZED,
            )
        if jwt_payload is not None:
            # Populate request.state.user with JWT claims
            request.state.user = {
                "id": jwt_payload.get("sub"),
                "email": jwt_payload.get("email"),
                "role": jwt_payload.get("role", "user"),
            }
            return await call_next(request)

        # Strategy 2: Fall back to legacy bearer token
        if _is_legacy_api_token(token):
            # Legacy wildcard token — marked explicitly for project authz.
            #
            # DEPRECATED (#555): this token is host-wide and shared across
            # siblings. It is kept only for backward compatibility (notably
            # PFactory->AIFactory M2M via APP_API_TOKEN). New integrations
            # should mint scoped per-org ``acw_`` keys (Strategy 3 below /
            # Settings → API Keys) instead of the wildcard token.
            _warn_legacy_api_token_once()
            request.state.user = {
                "id": "default",
                "email": None,
                "role": "user",
                "is_service": False,
                "is_legacy_shared_token": True,
            }
            return await call_next(request)

        # Strategy 3: per-user ``acw_`` API key minted in Settings → API Keys
        # (#479). Lets a user authenticate programmatic REST access with their
        # own scoped token, not just the stdio-MCP proxy path. Gated on the
        # ``acw_`` prefix so JWT/legacy tokens never incur the DB lookup.
        if token.startswith("acw_"):
            response = await self._dispatch_acw(request, call_next, token)
            if response is not None:
                return response

        # Neither JWT, legacy token, nor a valid acw_ key matched. A credential
        # was presented and rejected — record it (Factory#313). Fail-safe.
        await _audit_auth_failure(request, reason="invalid_token")
        return JSONResponse(
            {"error": "Invalid token"},
            status_code=status.HTTP_401_UNAUTHORIZED,
        )


async def verify_websocket_token(websocket: WebSocket) -> bool:
    """Verify token for WebSocket connections.

    Token can be passed as:
    - Header (preferred): Authorization: Bearer xxx
    - Query parameter (DEPRECATED, #555): ?token=xxx — leaks into proxy/access
      logs and browser history; emits a one-time deprecation warning.

    Accepts both JWT tokens and legacy API tokens.
    """
    settings = get_settings()

    if settings.DISABLE_AUTH:
        return True

    # Prefer the Authorization header; fall back to the legacy ?token= query
    # param (with a deprecation warning) for backward compatibility (#555).
    token = _ws_extract_token(websocket)

    if not token:
        await websocket.close(code=4401, reason="Unauthorized")
        return False

    # Accept valid JWT access tokens
    jwt_payload = _try_decode_jwt(token)
    if jwt_payload is not None and not await predates_sso_bind(jwt_payload):
        return True

    # Accept legacy API token (deprecated wildcard — see #555)
    if _is_legacy_api_token(token):
        _warn_legacy_api_token_once()
        return True

    await _audit_auth_failure(websocket, reason="invalid_ws_token")
    await websocket.close(code=4401, reason="Unauthorized")
    return False


async def authenticate_websocket(websocket: WebSocket) -> dict | None:
    """Authenticate a WebSocket connection and return user info.

    Returns a dict with user claims on success, or ``None`` for legacy
    token connections.  Closes the socket and raises if authentication
    fails entirely.

    The returned dict (when not None) contains:
    - ``id``: user UUID
    - ``email``: user email
    - ``role``: global role
    """
    settings = get_settings()

    if settings.DISABLE_AUTH:
        return {
            "id": "default",
            "email": "default@localhost",
            "role": "admin",
            "is_service": True,
        }

    # Prefer the Authorization header; fall back to the legacy ?token= query
    # param (with a deprecation warning) for backward compatibility (#555).
    token = _ws_extract_token(websocket)

    if not token:
        await websocket.close(code=4401, reason="Unauthorized")
        raise WebSocketAuthError("No token provided")

    # Try JWT — returns user info
    jwt_payload = _try_decode_jwt(token)
    if jwt_payload and jwt_payload.get("sub") and not jwt_payload.get("sso"):
        # Before the check, so a bind committing in between still finds it.
        _bindable_sockets[websocket] = jwt_payload["sub"]
    if jwt_payload is not None and not await predates_sso_bind(jwt_payload):
        if not jwt_payload.get("sub"):
            await websocket.close(code=4401, reason="Unauthorized")
            raise WebSocketAuthError("Token has no subject")
        return {
            "id": jwt_payload.get("sub"),
            "email": jwt_payload.get("email"),
            "role": jwt_payload.get("role", "user"),
        }

    # Fall back to legacy token — no user info available (deprecated, #555)
    if _is_legacy_api_token(token):
        _warn_legacy_api_token_once()
        return {
            "id": "default",
            "email": None,
            "role": "user",
            "is_service": False,
            "is_legacy_shared_token": True,
        }

    if token.startswith("acw_"):
        principal = await _ws_acw_principal(token)
        if principal is not None:
            if principal.get("api_key_id") and principal.get("id"):
                _bindable_sockets[websocket] = str(principal["id"])
            return principal

    await _audit_auth_failure(websocket, reason="invalid_ws_token")
    await websocket.close(code=4401, reason="Unauthorized")
    raise WebSocketAuthError("Invalid token")


class WebSocketAuthError(Exception):
    """Raised when WebSocket authentication fails."""

    pass
