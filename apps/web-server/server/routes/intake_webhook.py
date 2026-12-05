"""GitHub App webhook that asks the intake poller to re-discover repos (#2174).

Public route: it carries no portal token and authenticates each request by
HMAC-SHA256 (``X-Hub-Signature-256``) with ``AIFACTORY_INTAKE_WEBHOOK_SECRET``.
Unset secret means 404. The only effect is an idempotent refresh flag; nothing
from the payload is passed on, so there is no replay protection to add.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re

from fastapi import APIRouter, HTTPException, Request

from server.services import intake_poller

logger = logging.getLogger(__name__)

router = APIRouter()

_MAX_BODY = 5 * 1024 * 1024
_SIGNATURE = re.compile(r"sha256=[0-9a-f]{64}")
_REFRESH_EVENTS = {"installation", "installation_repositories"}
_FACTORY_YML = ".factory.yml"


def _push_touches_factory_yml(payload: object) -> bool:
    """True for a push to the default branch that adds, edits or removes the file."""
    if not isinstance(payload, dict):
        return False
    repo = payload.get("repository")
    branch = repo.get("default_branch") if isinstance(repo, dict) else None
    if not isinstance(branch, str) or not branch:
        return False
    if payload.get("ref") != f"refs/heads/{branch}":
        return False
    commits = payload.get("commits")
    if not isinstance(commits, list):
        return False
    for commit in commits:
        if not isinstance(commit, dict):
            continue
        for key in ("added", "modified", "removed"):
            files = commit.get(key)
            if isinstance(files, list) and _FACTORY_YML in files:
                return True
    return False


@router.post("/webhook/github", status_code=202)
async def github_webhook(request: Request) -> dict[str, bool]:
    secret = (os.environ.get("AIFACTORY_INTAKE_WEBHOOK_SECRET") or "").strip()
    if not secret:
        raise HTTPException(status_code=404)

    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            too_big = int(declared) > _MAX_BODY
        except ValueError:
            raise HTTPException(status_code=400) from None
        if too_big:
            raise HTTPException(status_code=413)

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > _MAX_BODY:  # check before keeping the chunk
            raise HTTPException(status_code=413)
        body += chunk

    # fullmatch first: it makes both sides ASCII, which compare_digest requires.
    header = request.headers.get("X-Hub-Signature-256", "")
    if not _SIGNATURE.fullmatch(header):
        raise HTTPException(status_code=401)
    expected = (
        "sha256=" + hmac.new(secret.encode(), bytes(body), hashlib.sha256).hexdigest()
    )
    if not hmac.compare_digest(expected, header):
        raise HTTPException(status_code=401)

    from factory_common.logsafe import sanitize_log  # noqa: PLC0415

    event = request.headers.get("X-GitHub-Event", "")
    refresh = False
    if event in _REFRESH_EVENTS:
        refresh = True
    elif event == "push":
        try:
            refresh = _push_touches_factory_yml(json.loads(body))
        except ValueError:
            refresh = False
    if refresh:
        intake_poller.request_refresh()
    logger.info("intake webhook: event=%s refresh=%s", sanitize_log(event), refresh)
    return {"refresh": refresh}
