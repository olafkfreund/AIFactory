"""Check OIDC email binding, the callback's refusal and local logins after a bind (#2261)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from server.database import Base, User
from server.database.engine import get_db
from server.database.models import OidcRefreshSession
from server.oidc.provisioning import OIDCBindRefused, jit_provision_user
from server.routes import auth_routes, oidc_routes
from server.routes.oidc_routes import OIDC_BIND_REFUSED_DETAIL
from server.services import audit_service, audit_siem
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.sql.dml import Update

EMAIL = "local@example.com"
SUB = "incoming-subject"
OTHER_SUB = "existing-subject"
LOCAL_HASH = "local-password-hash"
VERIFIED = {"sub": SUB, "email": EMAIL, "email_verified": True}


@asynccontextmanager
async def _sessions(
    url: str = "sqlite+aiosqlite://",
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@asynccontextmanager
async def _session() -> AsyncIterator[AsyncSession]:
    async with _sessions() as factory, factory() as db:
        yield db


async def _seed_user(
    db: AsyncSession,
    sub: str | None = None,
    password_hash: str = LOCAL_HASH,
    email: str = EMAIL,
) -> User:
    user = User(email=email, name="Local", oidc_sub=sub, password_hash=password_hash)
    db.add(user)
    await db.commit()
    return user


async def _assert_only_user(
    db: AsyncSession, user_id: str, sub: str | None, password_hash: str
) -> None:
    rows = await db.execute(
        select(User.id, User.email, User.oidc_sub, User.password_hash)
    )
    assert rows.tuples().all() == [(user_id, EMAIL, sub, password_hash)]


def _conn() -> Any:
    """Duck-typed Request: only .client and .url are read."""
    return SimpleNamespace(
        client=SimpleNamespace(host="203.0.113.7"),
        url=SimpleNamespace(path="/api/auth/x"),
    )


def test_verified_email_binds_local_account_and_clears_password() -> None:
    async def run() -> None:
        async with _session() as db:
            user_id = (await _seed_user(db)).id
            user = await jit_provision_user(db, VERIFIED)
            assert user.id == user_id
            await _assert_only_user(db, user_id, SUB, "")

    asyncio.run(run())


@pytest.mark.parametrize(
    "claims",
    [{}, *({"email_verified": value} for value in (False, None, "true", "True", 1))],
    ids=["missing", "false", "null", "string-true", "string-True", "integer-one"],
)
def test_unverified_email_refuses_bind(claims: dict[str, object]) -> None:
    async def run() -> None:
        async with _session() as db:
            user_id = (await _seed_user(db)).id
            with pytest.raises(OIDCBindRefused, match=r"^email not verified$"):
                await jit_provision_user(db, {"sub": SUB, "email": EMAIL, **claims})
            await _assert_only_user(db, user_id, None, LOCAL_HASH)

    asyncio.run(run())


def test_verified_email_cannot_rebind_existing_subject() -> None:
    async def run() -> None:
        async with _session() as db:
            user_id = (await _seed_user(db, OTHER_SUB)).id
            with pytest.raises(OIDCBindRefused, match=r"^account already linked$"):
                await jit_provision_user(db, VERIFIED)
            await _assert_only_user(db, user_id, OTHER_SUB, LOCAL_HASH)

    asyncio.run(run())


def test_subject_match_ignores_email_claim_changes() -> None:
    async def run() -> None:
        async with _session() as db:
            user_id = (await _seed_user(db, SUB)).id
            user = await jit_provision_user(
                db, {"sub": SUB, "email": "changed@example.com"}
            )
            assert user.id == user_id
            await _assert_only_user(db, user_id, SUB, LOCAL_HASH)

    asyncio.run(run())


def test_new_account_does_not_require_verified_email() -> None:
    async def run() -> None:
        async with _session() as db:
            user = await jit_provision_user(db, {"sub": SUB, "email": EMAIL})
            await _assert_only_user(db, user.id, SUB, "")

    asyncio.run(run())


@pytest.mark.parametrize(
    "raced_values", [{"oidc_sub": OTHER_SUB}, {"email": "renamed@example.com"}]
)
def test_concurrent_change_between_read_and_write_refuses_the_bind(
    tmp_path: Path, raced_values: dict[str, str]
) -> None:
    """The account is linked, or loses the email, between the read and the write."""

    async def run() -> None:
        url = f"sqlite+aiosqlite:///{tmp_path / 'race.db'}"
        async with _sessions(url) as factory:
            async with factory() as db_a, factory() as db_b:
                user_id = (await _seed_user(db_a)).id
                real_execute = db_b.execute
                raced = False

                async def execute(statement: Any, *args: Any, **kwargs: Any) -> Any:
                    nonlocal raced
                    if isinstance(statement, Update) and not raced:
                        raced = True
                        await db_a.execute(
                            update(User)
                            .where(User.id == user_id)
                            .values(**raced_values)
                        )
                        await db_a.commit()
                    return await real_execute(statement, *args, **kwargs)

                db_b.execute = execute  # type: ignore[method-assign]
                with pytest.raises(OIDCBindRefused, match=r"^account already linked$"):
                    await jit_provision_user(db_b, VERIFIED)
                assert raced
                await db_b.rollback()
            async with factory() as fresh:
                rows = await fresh.execute(
                    select(User.id, User.email, User.oidc_sub, User.password_hash)
                )
                expected = {"email": EMAIL, "oidc_sub": None} | raced_values
                assert rows.tuples().all() == [
                    (user_id, expected["email"], expected["oidc_sub"], LOCAL_HASH)
                ]

    asyncio.run(run())


@pytest.mark.parametrize(
    "subject", [SUB, EMAIL], ids=["opaque-subject", "email-subject"]
)
def test_callback_refusals_return_identical_responses(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, subject: str
) -> None:
    monkeypatch.setattr(oidc_routes, "is_oidc_enabled", lambda: True)
    monkeypatch.setattr(
        oidc_routes, "get_oauth_client", lambda: SimpleNamespace(oidc=object())
    )
    authorize = AsyncMock()
    monkeypatch.setattr(oidc_routes, "authorize_access_token", authorize)
    cache_put = Mock()
    monkeypatch.setattr(oidc_routes, "cache_put", cache_put)
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.DEBUG, logger="server")

    async def call_callback(
        existing_sub: str | None, verified: bool, reason: str
    ) -> bytes:
        async with _session() as db:
            user_id = (await _seed_user(db, existing_sub)).id
            authorize.return_value = {
                "userinfo": {"sub": subject, "email": EMAIL, "email_verified": verified}
            }

            async def override_db() -> AsyncIterator[AsyncSession]:
                yield db

            app = FastAPI()
            app.include_router(oidc_routes.router)
            app.dependency_overrides[get_db] = override_db
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as client:
                response = await client.get(
                    "/api/auth/oidc/callback?code=test&state=test"
                )

            assert response.status_code == 403
            assert response.json() == {"detail": OIDC_BIND_REFUSED_DETAIL}
            assert "access_token" not in response.cookies
            assert "refresh_token" not in response.cookies
            assert any(
                record.name == oidc_routes.__name__
                and record.levelno == logging.WARNING
                and reason in record.getMessage()
                and f"sub_hash={hashlib.sha256(subject.encode()).hexdigest()[:12]}"
                in record.getMessage()
                for record in caplog.records
            )
            await _assert_only_user(db, user_id, existing_sub, LOCAL_HASH)
            assert (await db.scalars(select(OidcRefreshSession))).all() == []
            body: bytes = response.content
            return body

    async def run() -> None:
        unverified = await call_callback(None, False, "email not verified")
        linked = await call_callback(OTHER_SUB, True, "account already linked")
        assert unverified == linked

    asyncio.run(run())
    assert caplog.records
    assert all(EMAIL not in record.getMessage() for record in caplog.records)
    assert all(subject not in record.getMessage() for record in caplog.records)
    cache_put.assert_not_called()


def test_password_login_after_bind_is_401(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []

    async def no_db(**_kw: Any) -> None:
        return None

    monkeypatch.setattr(audit_service, "log_audit_event_bg", no_db)
    monkeypatch.setattr(
        audit_siem, "schedule", lambda _a, **f: sent.append(f["reason"])
    )
    password = "pw-123456789"  # noqa: S105 # gitleaks:allow

    async def run() -> None:
        async with _session() as db:
            user = await _seed_user(
                db, password_hash=auth_routes._hash_password(password)
            )
            body = auth_routes.LoginRequest(email=EMAIL, password=password)
            assert (await auth_routes.login(body, _conn(), db)).user.email == EMAIL
            user.oidc_sub = SUB
            user.password_hash = ""
            await db.commit()
            with pytest.raises(HTTPException) as refused:
                await auth_routes.login(body, _conn(), db)
            assert refused.value.status_code == 401

    asyncio.run(run())
    assert sent == ["bad_credentials"]


def test_local_refresh_after_bind_is_401() -> None:
    async def run() -> None:
        async with _session() as db:
            bound = await _seed_user(db)
            local = await _seed_user(db, email="other@example.com")
            tokens = [
                auth_routes.RefreshRequest(
                    refresh_token=auth_routes._create_refresh_token(user)
                )
                for user in (bound, local)
            ]
            await jit_provision_user(db, VERIFIED)
            with pytest.raises(HTTPException) as refused:
                await auth_routes.refresh(tokens[0], _conn(), db)
            assert refused.value.status_code == 401
            still_local = await auth_routes.refresh(tokens[1], _conn(), db)
            assert isinstance(still_local, auth_routes.TokenResponse)

    asyncio.run(run())
