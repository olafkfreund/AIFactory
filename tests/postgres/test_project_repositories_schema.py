"""project_repositories, claim uniqueness and ownerless keys on Postgres (#2194)."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from tests.postgres.helpers import alembic_available, run_alembic, sync_url

_REPO = (
    "INSERT INTO project_repositories"
    "(id,project_id,org_id,provider,instance,namespace,match_key,active_claim) "
    "VALUES (:id,:pid,'pg-ro','github','github.com','a/b','github.com/a/b',:claim)"
)


@pytest.mark.postgres
@pytest.mark.slow
def test_repositories_schema_and_claim_unique_per_org(test_postgres_url: str) -> None:
    if not alembic_available():
        pytest.skip("alembic CLI not on PATH")
    result = run_alembic(["upgrade", "head"], env={"DATABASE_URL": test_postgres_url})
    assert result.returncode == 0, f"upgrade failed: {result.stderr[-1000:]}"

    engine = create_engine(sync_url(test_postgres_url))
    with engine.begin() as conn:
        cols = {
            r[0]: r[1]
            for r in conn.execute(
                text(
                    "SELECT table_name || '.' || column_name, is_nullable "
                    "FROM information_schema.columns WHERE table_name IN "
                    "('project_repositories','api_keys','projects')"
                )
            )
        }
        for name in ("match_key", "active_claim", "primary_for", "status", "role"):
            assert f"project_repositories.{name}" in cols
        assert "projects.repos_backfilled_at" in cols
        assert {"api_keys.created_by", "api_keys.tenant_id"} <= set(cols)
        assert cols["api_keys.user_id"] == "YES"

        conn.execute(text("DELETE FROM project_repositories WHERE org_id='pg-ro'"))
        conn.execute(text("DELETE FROM projects WHERE org_id='pg-ro'"))
        conn.execute(
            text(
                "INSERT INTO users(id,email,password_hash,role,is_active) "
                "VALUES ('pg-ru','pg-ru@x.test','x','user',true) ON CONFLICT DO NOTHING"
            )
        )
        conn.execute(
            text(
                "INSERT INTO organizations(id,name,slug,owner_id,plan,allowed_models) "
                "VALUES ('pg-ro','o','pg-ro','pg-ru','free','[\"*\"]') ON CONFLICT DO NOTHING"
            )
        )
        for pid in ("pg-r1", "pg-r2", "pg-r3"):
            conn.execute(
                text(
                    "INSERT INTO projects(id,org_id,name,path) "
                    "VALUES (:id,'pg-ro','n','/tmp/x')"
                ),
                {"id": pid},
            )
        conn.execute(
            text(_REPO), {"id": "pg-a", "pid": "pg-r1", "claim": "github.com/a/b"}
        )
        # NULL claims never collide
        conn.execute(text(_REPO), {"id": "pg-b", "pid": "pg-r2", "claim": None})
        conn.execute(text(_REPO), {"id": "pg-c", "pid": "pg-r3", "claim": None})
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(text("DELETE FROM project_repositories WHERE id='pg-c'"))
        conn.execute(
            text(_REPO), {"id": "pg-d", "pid": "pg-r3", "claim": "github.com/a/b"}
        )
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM project_repositories WHERE org_id='pg-ro'"))
        conn.execute(text("DELETE FROM projects WHERE org_id='pg-ro'"))
