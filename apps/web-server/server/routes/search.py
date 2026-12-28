"""Federated cross-portal search proxy (#149).

The cockpit (CFactory) is the fleet aggregator: it ingests every portal's work
and exposes a ranked ``/api/search`` across all four. This route lets THIS
portal's UI offer that same global search same-origin — the browser calls our
``/api/search`` (already authenticated to this portal) and we forward the query
server-side to the cockpit with a read-scoped cockpit key. Keeping the cockpit
credential server-side means the browser never makes a cross-origin,
cross-credential call.

Failures degrade to an empty result set so the command palette stays usable when
the cockpit is unreachable or the feature is unconfigured.
"""

from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, Query

from ..config import get_settings
from .project_authz import require_deployment_admin

router = APIRouter()


@router.get("/api/search", dependencies=[Depends(require_deployment_admin)])
async def federated_search(
    q: str = Query("", description="Search query"),
    limit: int = Query(20, ge=1, le=50),
) -> dict:
    settings = get_settings()
    base = (settings.CFACTORY_SEARCH_URL or "").rstrip("/")
    if not q.strip() or not base:
        return {"query": q, "count": 0, "results": []}

    headers = {}
    if settings.CFACTORY_READ_KEY:
        headers["Authorization"] = f"Bearer {settings.CFACTORY_READ_KEY}"
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                f"{base}/api/search",
                params={"q": q, "limit": limit},
                headers=headers,
            )
        resp.raise_for_status()
        return resp.json()
    except (httpx.HTTPError, ValueError):
        return {"query": q, "count": 0, "results": []}


@router.get("/api/needs-you/count", dependencies=[Depends(require_deployment_admin)])
async def needs_you_count() -> dict:
    """Proxy the cockpit's fleet human-blocked count (#148/#149) for the shared
    top-bar badge. Degrades to zero when the cockpit is unreachable/unconfigured.
    """
    settings = get_settings()
    base = (settings.CFACTORY_SEARCH_URL or "").rstrip("/")
    if not base:
        return {"count": 0}

    headers = {}
    if settings.CFACTORY_READ_KEY:
        headers["Authorization"] = f"Bearer {settings.CFACTORY_READ_KEY}"
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{base}/api/needs-you/count", headers=headers)
        resp.raise_for_status()
        return resp.json()
    except (httpx.HTTPError, ValueError):
        return {"count": 0}
