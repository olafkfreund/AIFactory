"""What stops working when SSO takes over a local account, and who gets a new one (#2297)."""

from __future__ import annotations

import asyncio
import base64
import importlib
import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

_WEB_SERVER = Path(__file__).parent.parent / "apps" / "web-server"
if str(_WEB_SERVER) not in sys.path:
    sys.path.insert(0, str(_WEB_SERVER))

fastapi = pytest.importorskip("fastapi")

from server.crypto import kms  # noqa: E402
from server.database import Base, Organization, User  # noqa: E402
from server.database.models import (  # noqa: E402
    ApiKey,
    AuditLog,
    EmailAccount,
    GitCredential,
    LLMEndpoint,
    OidcRefreshSession,
    Project,
)
from server.oidc.provisioning import OIDCBindRefused, jit_provision_user  # noqa: E402
from server.routes import auth_routes  # noqa: E402
from server.routes import email as email_routes  # noqa: E402
from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402
from sqlalchemy.sql.dml import Delete, Update  # noqa: E402
from starlette.websockets import WebSocketState  # noqa: E402

EMAIL = "local@example.com"
VERIFIED = {"sub": "sso-subject", "email": EMAIL, "email_verified": True}
PASSWORD_HASH = "$2b$12$not-a-real-hash"  # only the bcrypt prefix matters here
FUTURE = datetime(2999, 1, 1)


@pytest.fixture(autouse=True)
def _kms(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KMS_BACKEND", "fernet")
    monkeypatch.setenv("KMS_FERNET_KEY", base64.urlsafe_b64encode(bytes(32)).decode())
    monkeypatch.setattr(kms, "_INSTANCE", None)


@asynccontextmanager
async def _factory(tmp_path: Path) -> AsyncIterator[Any]:
    db_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'bind.db'}")
    try:
        async with db_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(db_engine, expire_on_commit=False)
    finally:
        await db_engine.dispose()


async def _seed(db: Any, password_hash: str = PASSWORD_HASH) -> str:
    """One account holding one of everything, plus another account's key."""
    user = User(email=EMAIL, name="Local", password_hash=password_hash)
    other = User(email="other@example.com", name="Other", password_hash=password_hash)
    db.add_all([user, other])
    await db.flush()
    org = Organization(name="Own", slug="own", owner_id=user.id, plan="free")
    db.add(org)
    await db.flush()
    owned = {"org_id": org.id, "key_hash": "x$y"}
    db.add_all(
        [
            ApiKey(id="personal", user_id=user.id, name="p", **owned),
            ApiKey(
                id="service", created_by=user.id, name="s", expires_at=FUTURE, **owned
            ),
            ApiKey(id="others", user_id=other.id, name="o", **owned),
            OidcRefreshSession(
                user_id=user.id, jti="j", oidc_sub="stale", expires_at=FUTURE
            ),
            EmailAccount(
                user_id=user.id, provider="gmail", email_address=EMAIL, access_token="t"
            ),
            LLMEndpoint(
                user_id=user.id, label="l", base_url="https://x", default_model="m"
            ),
            GitCredential(
                org_id=org.id,
                name="g",
                kind="pat",
                token="t",
                created_by=user.id,
            ),
            Project(org_id=org.id, name="kept", path="/nowhere", created_by=user.id),
        ]
    )
    await db.commit()
    return user.id


async def _live_keys(db: Any) -> set[str]:
    now = datetime.now(UTC).replace(tzinfo=None)
    rows = await db.execute(select(ApiKey.id, ApiKey.expires_at))
    return {key for key, expires in rows if expires is None or expires > now}


async def _count(db: Any, model: Any) -> int:
    return len((await db.execute(select(model))).scalars().all())


async def _bind_audits(db: Any) -> list[Any]:
    rows = await db.execute(select(AuditLog).where(AuditLog.action == "user.sso_bind"))
    return list(rows.scalars())


def test_bind_revokes_what_the_registrant_could_use_once(tmp_path: Path) -> None:
    async def run() -> None:
        async with _factory(tmp_path) as factory, factory() as db:
            user_id = await _seed(db)
            assert (await jit_provision_user(db, VERIFIED)).id == user_id

        async with _factory(tmp_path) as factory, factory() as db:
            assert await _live_keys(db) == {"others"}
            assert await _count(db, ApiKey) == 3  # expired, not deleted
            for gone in (OidcRefreshSession, EmailAccount, LLMEndpoint):
                assert await _count(db, gone) == 0
            for kept in (GitCredential, Project):
                assert await _count(db, kept) == 1
            [audit] = await _bind_audits(db)
            assert json.loads(audit.details_json) == {
                "api_keys": 2,
                "sessions": 1,
                "email_accounts": 1,
                "llm_endpoints": 1,
            }

            org_id = await db.scalar(select(Organization.id).limit(1))
            db.add(
                ApiKey(
                    id="later", user_id=user_id, org_id=org_id, name="n", key_hash="h"
                )
            )
            await db.commit()
            await jit_provision_user(db, VERIFIED)
            assert await _live_keys(db) == {"others", "later"}
            assert len(await _bind_audits(db)) == 1

    asyncio.run(run())


def test_a_failed_revoke_leaves_the_account_unbound(tmp_path: Path) -> None:
    """The bind and the revocation are one transaction."""

    async def run() -> None:
        async with _factory(tmp_path) as factory:
            async with factory() as db:
                user_id = await _seed(db)
                real_execute = db.execute

                async def execute(statement: Any, *args: Any, **kwargs: Any) -> Any:
                    if isinstance(statement, Delete) and (
                        statement.table.name == LLMEndpoint.__tablename__
                    ):
                        raise RuntimeError("revoke failed")
                    return await real_execute(statement, *args, **kwargs)

                db.execute = execute  # type: ignore[method-assign]
                with pytest.raises(RuntimeError, match="revoke failed"):
                    await jit_provision_user(db, VERIFIED)
                await db.rollback()
            async with factory() as fresh:
                user = await fresh.get(User, user_id)
                assert user.oidc_sub is None
                assert user.password_hash == PASSWORD_HASH
                assert await _live_keys(fresh) == {"personal", "service", "others"}
                assert await _count(fresh, EmailAccount) == 1

    asyncio.run(run())


def test_what_the_registrant_started_before_the_commit_ends(tmp_path: Path) -> None:
    """A key written during the bind, and an unfinished email connect flow."""

    async def run() -> None:
        async with _factory(tmp_path) as factory, factory() as db:
            user_id = await _seed(db)
            org_id = await db.scalar(select(Organization.id).limit(1))
            email_routes._pending_connect_states.update(
                {
                    "mine": {"user_id": user_id},
                    "theirs": {"user_id": "someone-else"},
                }
            )
            real_commit = db.commit
            raced = False

            async def commit() -> None:
                nonlocal raced
                await real_commit()
                if not raced:
                    raced = True
                    async with factory() as other:
                        other.add(
                            ApiKey(
                                id="raced",
                                user_id=user_id,
                                org_id=org_id,
                                name="r",
                                key_hash="h",
                            )
                        )
                        await other.commit()

            db.commit = commit  # type: ignore[method-assign]
            try:
                await jit_provision_user(db, VERIFIED)
                assert raced
                assert await _live_keys(db) == {"others"}
                assert set(email_routes._pending_connect_states) == {"theirs"}
            finally:
                email_routes._pending_connect_states.clear()

    asyncio.run(run())


def test_two_sign_ins_at_once_revoke_once(tmp_path: Path) -> None:
    async def run() -> None:
        async with _factory(tmp_path) as factory:
            async with factory() as db_a, factory() as db_b:
                user_id = await _seed(db_a)
                real_execute = db_b.execute
                raced = False

                async def execute(statement: Any, *args: Any, **kwargs: Any) -> Any:
                    nonlocal raced
                    if isinstance(statement, Update) and not raced:
                        raced = True
                        await jit_provision_user(db_a, VERIFIED)
                    return await real_execute(statement, *args, **kwargs)

                db_b.execute = execute  # type: ignore[method-assign]
                assert (await jit_provision_user(db_b, VERIFIED)).id == user_id
                assert raced
            async with factory() as fresh:
                assert len(await _bind_audits(fresh)) == 1

    asyncio.run(run())


def test_account_without_a_local_password_keeps_its_keys(tmp_path: Path) -> None:
    async def run() -> None:
        async with _factory(tmp_path) as factory, factory() as db:
            await _seed(db, password_hash="scim-provisioned")
            await jit_provision_user(db, VERIFIED)
            assert await _live_keys(db) == {"personal", "service", "others"}
            assert await _bind_audits(db) == []

    asyncio.run(run())


@pytest.mark.parametrize(
    ("claims", "omits", "created"),
    [
        ({"email_verified": True}, False, True),
        ({"email_verified": False}, False, False),
        ({"email_verified": "true"}, False, False),
        ({}, False, False),
        ({}, True, True),
        ({"email_verified": False}, True, False),
    ],
)
def test_new_account_needs_a_verified_email(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    claims: dict[str, Any],
    omits: bool,
    created: bool,
) -> None:
    if omits:
        monkeypatch.setenv("APP_OIDC_REALM_OMITS_EMAIL_VERIFIED", "true")
    else:
        monkeypatch.delenv("APP_OIDC_REALM_OMITS_EMAIL_VERIFIED", raising=False)

    async def run() -> None:
        async with _factory(tmp_path) as factory, factory() as db:
            userinfo = {"sub": "new", "email": "new@example.com", **claims}
            if created:
                await jit_provision_user(db, userinfo)
            else:
                with pytest.raises(OIDCBindRefused, match="email not verified"):
                    await jit_provision_user(db, userinfo)
            assert await _count(db, User) == int(created)

    asyncio.run(run())


class _Socket:
    def __init__(self, token: str) -> None:
        self.headers = {"authorization": f"Bearer {token}"}
        self.query_params: dict[str, str] = {}
        self.client = None
        self.url = None
        self.closed: list[int] = []

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed.append(code)


def test_access_token_from_before_the_bind_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server.auth import (
        TokenAuthMiddleware,
        WebSocketAuthError,
        authenticate_websocket,
        verify_websocket_token,
    )
    from server.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "DISABLE_AUTH", False)
    # The environment, not a patched function: it holds for any module instance.
    for name in ("ENABLED", "ISSUER_URL", "CLIENT_ID", "CLIENT_SECRET"):
        monkeypatch.setenv(f"APP_OIDC_{name}", "true")

    app = fastapi.FastAPI()
    app.add_middleware(TokenAuthMiddleware)
    app.include_router(auth_routes.router)

    @app.get("/api/ping")
    async def ping() -> dict:
        return {}

    async def run() -> None:
        async with _factory(tmp_path) as factory, factory() as db:
            # Looked up now: another test re-imports the database package.
            engine = importlib.import_module("server.database").engine
            monkeypatch.setattr(engine, "async_session_factory", factory)

            async def test_db() -> AsyncIterator[Any]:
                async with factory() as session:
                    yield session

            app.dependency_overrides[auth_routes.get_db] = test_db
            user_id = await _seed(db)
            user = await db.get(User, user_id)
            before = auth_routes.create_access_token(user)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:

                async def statuses(token: str) -> list[int]:
                    header = {"Authorization": f"Bearer {token}"}
                    return [
                        (await client.get(path, headers=header)).status_code
                        for path in ("/api/ping", "/api/auth/me")
                    ]

                assert await statuses(before) == [200, 200]
                open_socket = _Socket(before)
                assert await authenticate_websocket(open_socket)
                assert await verify_websocket_token(_Socket(before))

                async def key_owner(token: str) -> dict:
                    return {"id": user_id, "api_key_id": "personal"}

                monkeypatch.setitem(
                    authenticate_websocket.__globals__, "_ws_acw_principal", key_owner
                )
                key_socket = _Socket("acw_registrant")
                assert await authenticate_websocket(key_socket)

                user = await jit_provision_user(db, VERIFIED)

                assert open_socket.closed == key_socket.closed == [4401]
                assert await statuses(before) == [401, 401]
                with pytest.raises(WebSocketAuthError):
                    await authenticate_websocket(_Socket(before))
                assert not await verify_websocket_token(_Socket(before))

                after = auth_routes.create_access_token(user)
                assert await statuses(after) == [200, 200]
                assert await authenticate_websocket(_Socket(after))

    asyncio.run(run())


def test_a_closed_terminal_socket_writes_nothing_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A client that ignores the close frame cannot keep typing."""
    from server.websockets import terminal

    written: list[str] = []
    session = SimpleNamespace(
        is_alive=lambda: True, cols=80, rows=24, write=written.append
    )

    async def nothing(*args: Any) -> None:
        return None

    async def yes(*args: Any) -> bool:
        return True

    class Closed:
        application_state = WebSocketState.DISCONNECTED
        frames = iter(
            [
                {"type": "websocket.receive", "text": "id"},
                {"type": "websocket.disconnect"},
            ]
        )
        accept = send_json = nothing

        async def receive(self) -> dict:
            return next(self.frames)

    manager = SimpleNamespace(get_session=lambda terminal_id: session)
    monkeypatch.setattr(terminal, "get_pty_manager", lambda: manager)
    monkeypatch.setattr(terminal, "authenticate_websocket", nothing)
    monkeypatch.setattr(terminal, "may_use", yes)
    monkeypatch.setattr(terminal, "create_pty_reader", nothing)

    asyncio.run(terminal.terminal_websocket(Closed(), "t1"))
    assert written == []
