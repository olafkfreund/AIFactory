"""GDPR right-to-erasure routes (Epic #26 P5.5).

  POST /api/users/{user_id}/gdpr-erasure
    Triggers irreversible erasure of the user's PII. Audit log rows
    are preserved but their user_id is replaced with SHA-256(user_id)
    and details_json is redacted. The audit chain is re-hashed so
    `verify-chain` continues to pass.

Permission gate: the target user themself, or a deployment administrator. An
org role is not enough, because any user can invite another into their own org.
"""

from __future__ import annotations

import logging

from factory_common.logsafe import sanitize_log
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from server.error_ref import client_error

from ..database.engine import get_db
from ..services.gdpr import erase_user
from .auth_routes import get_current_user
from .project_authz import refuse_low_key, require_deployment_admin

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/users", tags=["GDPR"])


@router.post(
    "/{user_id}/gdpr-erasure",
    summary="Irreversibly erase a user's PII (GDPR Art. 17)",
)
async def trigger_gdpr_erasure(
    user_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Permanently delete the user's PII. Audit chain re-hashes to
    preserve verifiability.

    Idempotent — re-running on an already-erased user returns the
    existing erasure record with `idempotent: true`.
    """
    # The shared token has no active user row: only a self-erasure loads one.
    principal = getattr(request.state, "user", None) or {}
    if principal.get("is_legacy_shared_token") or principal.get("id") != user_id:
        await require_deployment_admin(request, db)
    else:
        refuse_low_key(request)
        await get_current_user(request, db)
    try:
        summary = await erase_user(db, user_id)
    except ValueError as exc:
        # erase_user raises InputRejectedError for "no such user", whose text
        # client_error returns verbatim; any other ValueError gets a reference.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=client_error(logger, "GDPR erasure failed", exc),
        ) from exc

    logger.warning(
        "GDPR erasure executed: user_id=%s by actor=%s audit_rows=%s",
        sanitize_log(user_id),
        sanitize_log(str(principal.get("id", "unknown"))),
        sanitize_log(summary["audit_rows_anonymized"]),
    )
    return summary
