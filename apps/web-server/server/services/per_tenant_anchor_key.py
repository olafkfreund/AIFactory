"""Per-tenant audit-anchor key issuance (Epic #35 v1.2 #208).

Called from the tenant reconciler when an org transitions to
``isolation_mode='isolated'`` and ``AUDIT_ANCHOR_PER_TENANT=true``.

What this module does
---------------------

Generates a fresh 32-byte HMAC-SHA256 key for the tenant, wraps it via
the existing KMS backend, INSERTs a row into ``audit_signing_keys`` with
``org_id`` set, and upserts ``tenant_audit_state`` to record the chain
genesis. That row is the only copy of the key.

Why separated from audit_anchor.py
-----------------------------------

Keeping per-tenant key issuance here keeps each module's responsibility
clear.

Failure contract
----------------

``tenant_audit_state`` is upserted only after the key is stored, so a chain
never starts without a key.
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..crypto.kms import get_backend
from ..database.models import AuditSigningKey, TenantAuditState
from ..services.audit_anchor import generate_new_key

logger = logging.getLogger(__name__)


def per_tenant_enabled() -> bool:
    """Runtime feature-flag check. Import-time evaluation deferred so
    tests can override the env var without import-order constraints."""
    return os.environ.get("AUDIT_ANCHOR_PER_TENANT", "false").lower() == "true"


async def issue_tenant_anchor_key(
    db: AsyncSession,
    org_id: str,
) -> bool:
    """Provision a per-tenant audit-anchor signing key.

    Steps (design PR-1):
      1. Check idempotency — bail if an active key already exists.
      2. Generate 32 raw bytes.
      3. KMS-wrap via the existing backend.
      4. INSERT audit_signing_keys row with org_id.
      5. Upsert tenant_audit_state with genesis sentinel.

    Returns True when a new key was issued, False when the key already
    existed (idempotent), or raises on unrecoverable DB failures.
    """
    # Step 1: idempotency — if an active key already exists for this org,
    # treat the call as a no-op (reconciler may retry; don't create duplicates).
    existing = await _active_key_for_org(db, org_id)
    if existing is not None:
        logger.debug(
            "per-tenant anchor key already exists for org=%s (v%s); skipping issuance",
            org_id,
            existing.version,
        )
        return False

    # Step 2 + 3: generate + wrap.
    raw_key = generate_new_key()
    kms = get_backend()
    wrapped = kms.encrypt(raw_key)

    # Step 4: persist to audit_signing_keys.
    key_row = AuditSigningKey(wrapped_key=wrapped, org_id=org_id)
    db.add(key_row)
    await db.flush()
    # key_row.version is now set by the DB autoincrement.

    logger.info(
        "per-tenant anchor key issued: org=%s version=%s",
        org_id,
        key_row.version,
    )

    # Step 5: upsert tenant_audit_state.  All three core steps (generate,
    # wrap, persist) succeeded — now mark the chain as started.
    genesis_sentinel = f"GENESIS-T-{org_id}"
    now = datetime.now(UTC).replace(tzinfo=None)
    await _upsert_tenant_audit_state(db, org_id, genesis_sentinel, now)

    return True


async def _active_key_for_org(
    db: AsyncSession,
    org_id: str,
) -> AuditSigningKey | None:
    """Return the active (retired_at IS NULL) signing key for an org, or None."""
    stmt = (
        select(AuditSigningKey)
        .where(AuditSigningKey.org_id == org_id)
        .where(AuditSigningKey.retired_at.is_(None))
        .order_by(AuditSigningKey.version.desc())
        .limit(1)
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def _upsert_tenant_audit_state(
    db: AsyncSession,
    org_id: str,
    genesis_hash: str,
    now: datetime,
) -> TenantAuditState:
    """Create or (no-op) return the tenant_audit_state row for this org.

    If a row already exists (idempotent re-run), leave it unchanged —
    the chain may have progressed and we must NOT reset the head.
    """
    stmt = select(TenantAuditState).where(TenantAuditState.org_id == org_id)
    result = await db.execute(stmt)
    state = result.scalar_one_or_none()
    if state is not None:
        return state

    state = TenantAuditState(
        org_id=org_id,
        chain_started_at=now,
        current_head_hash=genesis_hash,
        lifecycle="active",
    )
    db.add(state)
    await db.flush()
    return state
