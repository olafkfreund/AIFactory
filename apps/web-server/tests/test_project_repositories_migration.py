"""The project-repositories revision on a populated database (#2194)."""

# ruff: noqa: E501 - inline SQL in test setup

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

_SERVER = Path(__file__).resolve().parents[1] / "server"
PREV = "6d2f0a9b8c41"
REV = "a4c7e19d2b60"

_REPO_INSERT = (
    "insert into project_repositories"
    "(id,project_id,org_id,provider,instance,namespace,match_key,active_claim,primary_for) "
    "values(?,?,'o','github','github.com','a/b','github.com/a/b',?,?)"
)


def _cfg(url: str) -> Config:
    cfg = Config(str(_SERVER.parent / "alembic.ini"))
    cfg.set_main_option("script_location", str(_SERVER / "database" / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _cols(db: Path, table: str) -> dict[str, int]:
    """Column name -> NOT NULL flag."""
    with sqlite3.connect(db) as c:
        return {r[1]: r[3] for r in c.execute(f"PRAGMA table_info({table})")}


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "m.db"
    url = f"sqlite+aiosqlite:///{path}"
    monkeypatch.setenv("DATABASE_URL", url)
    return path, _cfg(url)


def test_upgrade_keeps_rows_then_downgrade_drops_ownerless_keys(db):
    path, cfg = db
    command.upgrade(cfg, PREV)
    before = set(_cols(path, "api_keys"))
    with sqlite3.connect(path) as c:
        c.execute(
            "insert into users(id,email,password_hash,role,is_active) values('u','u@x','x','user',1)"
        )
        c.execute(
            "insert into organizations(id,name,slug,owner_id,plan,allowed_models) values('o','o','o','u','free','[\"*\"]')"
        )
        c.execute(
            "insert into projects(id,org_id,name,path) values('p1','o','n','/tmp/p1')"
        )
        c.execute(
            "insert into projects(id,org_id,name,path) values('p2','o','n2','/tmp/p2')"
        )
        c.execute(
            "insert into api_keys(id,user_id,org_id,key_hash,name,autonomy_ceiling) values('k1','u','o','h','mine','low')"
        )

    command.upgrade(cfg, REV)
    keys = _cols(path, "api_keys")
    # the batch rebuild kept every existing column
    assert before | {"created_by", "tenant_id"} == set(keys)
    assert keys["user_id"] == 0
    assert "repos_backfilled_at" in _cols(path, "projects")
    with sqlite3.connect(path) as c:
        assert c.execute(
            "select id,user_id,autonomy_ceiling from api_keys"
        ).fetchall() == [("k1", "u", "low")]
        assert c.execute("select id from projects order by id").fetchall() == [
            ("p1",),
            ("p2",),
        ]
        assert c.execute("pragma foreign_key_check").fetchall() == []
        ddl = c.execute(
            "select sql from sqlite_master where name='project_repositories'"
        ).fetchone()[0]
        for name in (
            "uq_project_repos_org_claim",
            "uq_project_repos_primary",
            "uq_project_repos_project_match",
        ):
            assert name in ddl
        c.execute(
            "insert into api_keys(id,user_id,org_id,key_hash,name,created_by) values('k2',NULL,'o','h2','svc','u')"
        )
        c.execute(_REPO_INSERT, ("r1", "p1", "github.com/a/b", "p1"))
        # one holder per org
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(_REPO_INSERT, ("r2", "p2", "github.com/a/b", None))
        # NULL claims never collide
        c.execute(_REPO_INSERT, ("r3", "p2", None, None))
        # one row per project and repo
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(_REPO_INSERT, ("r4", "p2", None, None))
        # one primary per project
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(
                "insert into project_repositories"
                "(id,project_id,org_id,provider,instance,namespace,match_key,primary_for) "
                "values('r5','p1','o','github','github.com','c/d','github.com/c/d','p1')"
            )

    command.downgrade(cfg, PREV)
    keys = _cols(path, "api_keys")
    assert set(keys) == before
    assert keys["user_id"] == 1
    assert "repos_backfilled_at" not in _cols(path, "projects")
    assert not _cols(path, "project_repositories")
    with sqlite3.connect(path) as c:
        assert c.execute("select id from api_keys").fetchall() == [("k1",)]
        assert c.execute("select count(*) from projects").fetchone()[0] == 2
