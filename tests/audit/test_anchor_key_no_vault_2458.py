"""Tenant anchor keys live in the database only (#2458).

Real reconciler, database and Fernet KMS; only the cluster, IAM and Vault are
stand-ins. The Vault stand-in has the real client's methods and no others.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, create_autospec

import pytest
from cryptography.fernet import Fernet
from server.crypto.kms import get_backend
from server.database.models import (
    AuditSigningKey,
    Base,
    Organization,
    User,
)
from server.jobs.audit_anchor_cron import _load_tenant_signing_key
from server.services.audit_anchor import load_key_by_version, verify_anchor
from server.services.tenant_reconciler import reconcile_org
from server.services.vault_client import VaultClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

ORG_ID = "org-acme"

# Recorded with the code before this change: HMAC-SHA256 of HEAD with b"\x5a" * 32.
HEAD = "ab" * 32
SIGNED_BEFORE = "fd7f1a3b521c6d511e33fe8bb3aeeef45c1db4a0e8b48f79c8e2f58e62c2340a"


@pytest.fixture
async def db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncSession]:
    monkeypatch.setenv("KMS_BACKEND", "fernet")
    monkeypatch.setenv("KMS_FERNET_KEY", Fernet.generate_key().decode())
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/a.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        session.add(User(id="u1", email="a@example.com", password_hash="x"))
        session.add(Organization(id=ORG_ID, name="Acme", slug="acme", owner_id="u1"))
        await session.commit()
        yield session
    await engine.dispose()


async def test_reconciler_issues_the_key_to_the_database_only(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("AUDIT_ANCHOR_PER_TENANT", "true")
    vault = create_autospec(VaultClient, instance=True)
    vault.create_tenant_policy.return_value = "aifactory-tenant-acme"
    org = await db.get_one(Organization, ORG_ID)

    await reconcile_org(
        db,
        org,
        isolation_enabled=True,
        apply=True,
        k8s_client=AsyncMock(),
        vault_client=vault,
    )

    rows = (await db.execute(select(AuditSigningKey))).scalars().all()
    assert [row.org_id for row in rows] == [ORG_ID]
    assert await _load_tenant_signing_key(db, ORG_ID) is not None
    # Vault gets the tenant's policy and role, never a key.
    assert {call[0] for call in vault.method_calls} == {
        "create_tenant_policy",
        "create_tenant_kubernetes_role",
    }
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_anchor_signed_before_still_verifies(db: AsyncSession) -> None:
    row = AuditSigningKey(
        wrapped_key=get_backend().encrypt(b"\x5a" * 32), org_id=ORG_ID
    )
    db.add(row)
    await db.commit()

    for key in (
        await _load_tenant_signing_key(db, ORG_ID),
        await load_key_by_version(db, row.version),
    ):
        assert key is not None
        assert verify_anchor(HEAD, SIGNED_BEFORE, key)
