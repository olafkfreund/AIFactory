"""
LLM Endpoints routes — user-defined OpenAI-compatible LLM endpoints.

Provides CRUD for endpoints (LM Studio, vLLM, OpenRouter, etc.) plus a
``POST /test`` action that probes ``{base_url}/v1/models`` to confirm
reachability and list available models.

Endpoints:
- GET    /api/llm-endpoints           — list current user's endpoints
- POST   /api/llm-endpoints           — create a new endpoint
- GET    /api/llm-endpoints/{id}      — fetch one endpoint
- PUT    /api/llm-endpoints/{id}      — update an endpoint
- DELETE /api/llm-endpoints/{id}      — delete an endpoint
- POST   /api/llm-endpoints/test      — test arbitrary credentials (no save)
- POST   /api/llm-endpoints/{id}/test — test stored credentials
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from typing import Any

from factory_common.url_safety import (
    assert_safe_outbound_url,
    build_no_redirect_opener,
)
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, HttpUrl, SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from server.error_ref import client_error
from server.routes.project_authz import ACCOUNT_CHANGE, require_deployment_admin

from ..database import LLMEndpoint, User
from ..database.engine import get_db
from .auth_routes import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/llm-endpoints", tags=["LLM Endpoints"])

# Mask everything but the last 4 chars when returning an api_key to the UI
_API_KEY_TAIL_LEN = 4

# The single did-not-connect answer. Deliberately says nothing about WHY, so a
# caller cannot tell a closed port from a filtered one from a dropped packet --
# see the long comment in _probe_models. Worded to still be actionable for the
# person configuring the endpoint, since "check the server is running and the
# address is right" is the useful advice in every one of those cases anyway.
_PROBE_UNREACHABLE = (
    "Could not reach this endpoint. Check that the server is running and that "
    "the base URL is correct."
)


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class EndpointCreate(BaseModel):
    label: str = Field(min_length=1, max_length=255)
    base_url: HttpUrl
    api_key: SecretStr | None = Field(default=None, max_length=512)
    default_model: str = Field(min_length=1, max_length=255)
    headers: dict[str, str] | None = None


class EndpointUpdate(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=255)
    base_url: HttpUrl | None = None
    api_key: SecretStr | None = Field(default=None, max_length=512)
    default_model: str | None = Field(default=None, min_length=1, max_length=255)
    headers: dict[str, str] | None = None


class EndpointTestRequest(BaseModel):
    """For testing arbitrary credentials before saving."""

    base_url: HttpUrl
    api_key: SecretStr | None = None
    headers: dict[str, str] | None = None


class EndpointResponse(BaseModel):
    id: str
    label: str
    base_url: str
    api_key_preview: str | None
    default_model: str
    headers: dict[str, str] | None
    created_at: str
    updated_at: str


class EndpointTestResponse(BaseModel):
    ok: bool
    status_code: int | None = None
    models: list[str] = []
    error: str | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _mask_key(key: str | None) -> str | None:
    """Return a masked preview of the API key (last 4 chars shown)."""
    if not key:
        return None
    if len(key) <= _API_KEY_TAIL_LEN:
        return "*" * len(key)
    return "*" * (len(key) - _API_KEY_TAIL_LEN) + key[-_API_KEY_TAIL_LEN:]


def _to_response(endpoint: LLMEndpoint) -> EndpointResponse:
    headers: dict[str, str] | None = None
    if endpoint.headers_json:
        try:
            headers = json.loads(endpoint.headers_json)
        except json.JSONDecodeError:
            headers = None
    return EndpointResponse(
        id=endpoint.id,
        label=endpoint.label,
        base_url=endpoint.base_url,
        api_key_preview=_mask_key(endpoint.api_key),
        default_model=endpoint.default_model,
        headers=headers,
        created_at=endpoint.created_at.isoformat(),
        updated_at=endpoint.updated_at.isoformat(),
    )


def _probe_models(
    base_url: str,
    api_key: str | None,
    headers: dict[str, str] | None,
    timeout: int = 10,
) -> EndpointTestResponse:
    """Synchronous probe of ``{base_url}/v1/models``.

    Returns an ``EndpointTestResponse`` describing reachability, status code,
    and available model IDs.  Catches all network errors so the caller gets
    structured feedback instead of an exception.
    """
    # SSRF guard (#323 H6). PERMISSIVE posture, decided in #1268 on product
    # purpose: this module exists to test user-defined OpenAI-compatible
    # servers, and its own docstring names LM Studio and vLLM -- both
    # self-hosted, both on localhost. The strict posture refused two of the
    # three targets the module advertises. The sibling routes in
    # routes/settings.py (/openai-compat/models, /openai-compat/test) already
    # use allow_private=True for the identical class of target, so the previous
    # state was drift between two call sites answering the same question, not a
    # considered posture.
    #
    # Deliberately NOT decided on "this route is behind Depends(get_current_user)".
    # An authenticated user is still not the server's network.
    #
    # RESIDUAL, recorded rather than implied: with allow_private=True an
    # authenticated caller can reach the server's private network through this
    # route, and can infer what is listening there from timing differences.
    # The ERROR-TEXT half of that oracle is closed below: every did-not-connect
    # outcome returns one literal, so "refused" and "no route to host" and
    # "timed out" are indistinguishable to the caller. Timing is not closed.
    # What bounds it further is what BOTH postures still refuse -- the cloud metadata
    # addresses, non-http(s) schemes, and redirects (build_no_redirect_opener,
    # below) -- so the highest-value targets stay closed. DNS rebinding is open
    # in both postures; see the url_safety module docstring.
    try:
        url = assert_safe_outbound_url(
            f"{base_url.rstrip('/')}/v1/models", allow_private=True
        )
    except ValueError as exc:
        # url_safety raises InputRejectedError, returned verbatim so the caller
        # can fix the URL. A foreign ValueError gets a reference instead --
        # which also keeps the SSRF error-text oracle closed (see above).
        return EndpointTestResponse(
            ok=False, error=client_error(logger, "Endpoint URL rejected", exc)
        )
    req_headers: dict[str, str] = {"Accept": "application/json"}
    if api_key:
        req_headers["Authorization"] = f"Bearer {api_key}"
    if headers:
        req_headers.update(headers)

    req = urllib.request.Request(url, headers=req_headers, method="GET")
    opener = build_no_redirect_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            status_code = resp.getcode()
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        # KEPT verbatim, and not an oversight for the next person sweeping
        # CWE-209 through this file: this is the REMOTE endpoint's own status
        # line. The caller asked us to fetch that URL and is entitled to what it
        # answered; it is not our internals. It also cannot be an existence
        # oracle beyond what the next branch already concedes -- an HTTP status
        # only exists because something served it.
        return EndpointTestResponse(
            ok=False,
            status_code=exc.code,
            error=f"HTTP {exc.code} {exc.reason}",
        )
    except Exception as exc:
        # ONE string for every did-not-connect outcome (#1268 follow-up).
        #
        # These used to be two branches returning "Connection failed: {reason}"
        # and "Unexpected error: {exc}". Distinguishing them is the port scan:
        # "connection refused" means closed, "no route to host" means filtered,
        # a timeout means dropped, and each answer maps one private address at a
        # time. That was a minor leak while the guard refused private addresses
        # outright; #1268 switched this route to allow_private=True because LM
        # Studio and vLLM are the point of the module, and THAT is what made
        # these strings load-bearing rather than cosmetic.
        #
        # So the two branches are collapsed rather than given two literals --
        # two literals leak the same oracle more quietly. The distinguishing
        # detail goes to the log, where the operator can read it and the caller
        # cannot. One bare `except Exception` rather than URLError plus a
        # defensive catch-all, because the two must be indistinguishable from
        # outside and two branches returning the same literal is an invitation
        # to make them differ again.
        #
        # NOT closed by this: timing still differs between a refused connection
        # and a dropped packet, which is why the residual above says "timing
        # and error differences" and this narrows only the second half.
        logger.info("LLM endpoint probe did not connect: %r", exc)
        return EndpointTestResponse(ok=False, error=_PROBE_UNREACHABLE)

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return EndpointTestResponse(
            ok=False,
            status_code=status_code,
            error="Response is not JSON",
        )

    # OpenAI shape: {"data": [{"id": "..."}, ...]}
    # Some servers return a bare list.
    items: list[Any]
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        items = data["data"]
    elif isinstance(data, list):
        items = data
    else:
        return EndpointTestResponse(
            ok=False,
            status_code=status_code,
            error="Unexpected response shape (no 'data' array)",
        )

    model_ids: list[str] = []
    for item in items:
        if isinstance(item, dict):
            mid = item.get("id") or item.get("name")
            if isinstance(mid, str):
                model_ids.append(mid)
        elif isinstance(item, str):
            model_ids.append(item)

    return EndpointTestResponse(ok=True, status_code=status_code, models=model_ids)


async def _get_owned_endpoint(
    endpoint_id: str, user: User, db: AsyncSession
) -> LLMEndpoint:
    result = await db.execute(
        select(LLMEndpoint).where(
            LLMEndpoint.id == endpoint_id, LLMEndpoint.user_id == user.id
        )
    )
    endpoint = result.scalar_one_or_none()
    if not endpoint:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Endpoint not found"
        )
    return endpoint


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.get("", response_model=list[EndpointResponse])
async def list_endpoints(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[EndpointResponse]:
    result = await db.execute(
        select(LLMEndpoint)
        .where(LLMEndpoint.user_id == user.id)
        .order_by(LLMEndpoint.created_at.desc())
    )
    endpoints = result.scalars().all()
    return [_to_response(e) for e in endpoints]


@router.post(
    "",
    response_model=EndpointResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=ACCOUNT_CHANGE,
)
async def create_endpoint(
    body: EndpointCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> EndpointResponse:
    endpoint = LLMEndpoint(
        user_id=user.id,
        label=body.label,
        base_url=str(body.base_url),
        api_key=body.api_key.get_secret_value() if body.api_key else None,
        default_model=body.default_model,
        headers_json=json.dumps(body.headers) if body.headers else None,
    )
    db.add(endpoint)
    try:
        await db.commit()
    except Exception as exc:  # likely UniqueConstraint violation
        await db.rollback()
        logger.warning("Failed to create LLM endpoint: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An endpoint with that label already exists",
        ) from exc
    await db.refresh(endpoint)
    return _to_response(endpoint)


@router.get("/{endpoint_id}", response_model=EndpointResponse)
async def get_endpoint(
    endpoint_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> EndpointResponse:
    endpoint = await _get_owned_endpoint(endpoint_id, user, db)
    return _to_response(endpoint)


@router.put(
    "/{endpoint_id}", response_model=EndpointResponse, dependencies=ACCOUNT_CHANGE
)
async def update_endpoint(
    endpoint_id: str,
    body: EndpointUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> EndpointResponse:
    endpoint = await _get_owned_endpoint(endpoint_id, user, db)

    if body.label is not None:
        endpoint.label = body.label
    if body.base_url is not None:
        endpoint.base_url = str(body.base_url)
    if body.api_key is not None:
        # Empty string clears the key; non-empty replaces it
        endpoint.api_key = body.api_key.get_secret_value() or None
    if body.default_model is not None:
        endpoint.default_model = body.default_model
    if body.headers is not None:
        endpoint.headers_json = json.dumps(body.headers) if body.headers else None

    try:
        await db.commit()
    except Exception as exc:
        await db.rollback()
        logger.warning("Failed to update LLM endpoint: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Update conflict (duplicate label?)",
        ) from exc
    await db.refresh(endpoint)
    return _to_response(endpoint)


@router.delete(
    "/{endpoint_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=ACCOUNT_CHANGE,
)
async def delete_endpoint(
    endpoint_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    endpoint = await _get_owned_endpoint(endpoint_id, user, db)
    await db.delete(endpoint)
    await db.commit()


@router.post(
    "/test",
    dependencies=[Depends(require_deployment_admin)],
    response_model=EndpointTestResponse,
)
async def test_arbitrary(
    body: EndpointTestRequest,
) -> EndpointTestResponse:
    """Test arbitrary credentials before saving (used by the 'Test' button)."""
    import asyncio

    return await asyncio.to_thread(
        _probe_models,
        str(body.base_url),
        body.api_key.get_secret_value() if body.api_key else None,
        body.headers,
    )


@router.post(
    "/{endpoint_id}/test",
    dependencies=[Depends(require_deployment_admin)],
    response_model=EndpointTestResponse,
)
async def test_stored(
    endpoint_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> EndpointTestResponse:
    """Test the credentials of a stored endpoint."""
    import asyncio

    # The shared token has no user row and owns no endpoint: it may test any.
    if (getattr(request.state, "user", None) or {}).get("is_legacy_shared_token"):
        endpoint = await db.get(LLMEndpoint, endpoint_id)
        if endpoint is None:
            raise HTTPException(status_code=404, detail="Endpoint not found")
    else:
        user = await get_current_user(request, db)
        endpoint = await _get_owned_endpoint(endpoint_id, user, db)
    headers: dict[str, str] | None = None
    if endpoint.headers_json:
        try:
            headers = json.loads(endpoint.headers_json)
        except json.JSONDecodeError:
            headers = None
    return await asyncio.to_thread(
        _probe_models, endpoint.base_url, endpoint.api_key, headers
    )
