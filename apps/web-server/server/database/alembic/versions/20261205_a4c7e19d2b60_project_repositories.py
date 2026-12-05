"""project repositories and ownerless service keys (#2194, Factory#3857 phase 1b)

Adds ``project_repositories`` (a project holds many repos; one holder per org
through ``active_claim``, one primary per project through ``primary_for``) and
``projects.repos_backfilled_at``. ``api_keys.user_id`` becomes nullable and the
table gains ``created_by`` and ``tenant_id`` for ownerless service keys.

Additive on upgrade. The downgrade deletes ownerless keys, because the old
schema cannot hold them: export first (``python -m server.project_store
export-repositories``).

Revision ID: a4c7e19d2b60
Revises: 6d2f0a9b8c41
Create Date: 2026-12-05
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a4c7e19d2b60"
down_revision: str | Sequence[str] | None = "6d2f0a9b8c41"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]


def upgrade() -> None:
    op.create_table(
        "project_repositories",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "project_id", sa.String(36), sa.ForeignKey("projects.id"), nullable=False
        ),
        sa.Column(
            "org_id", sa.String(36), sa.ForeignKey("organizations.id"), nullable=False
        ),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("instance", sa.String(255), nullable=False),
        sa.Column("namespace", sa.String(512), nullable=False),
        sa.Column("match_key", sa.String(768), nullable=False),
        sa.Column("default_branch", sa.String(255), nullable=True),
        sa.Column("role", sa.String(16), nullable=False, server_default="service"),
        sa.Column("status", sa.String(16), nullable=False, server_default="ok"),
        sa.Column("active_claim", sa.String(768), nullable=True),
        sa.Column("primary_for", sa.String(36), nullable=True),
        sa.Column(
            "created_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "created_by", sa.String(36), sa.ForeignKey("users.id"), nullable=True
        ),
        sa.UniqueConstraint(
            "org_id", "active_claim", name="uq_project_repos_org_claim"
        ),
        sa.UniqueConstraint("primary_for", name="uq_project_repos_primary"),
        sa.UniqueConstraint(
            "project_id", "match_key", name="uq_project_repos_project_match"
        ),
    )
    op.create_index(
        "ix_project_repositories_project_id", "project_repositories", ["project_id"]
    )
    with op.batch_alter_table("api_keys") as batch:
        batch.alter_column("user_id", existing_type=sa.String(36), nullable=True)
        batch.add_column(sa.Column("created_by", sa.String(36), nullable=True))
        batch.add_column(sa.Column("tenant_id", sa.String(64), nullable=True))
        batch.create_foreign_key(
            "fk_api_keys_created_by_users", "users", ["created_by"], ["id"]
        )
    with op.batch_alter_table("projects") as batch:
        batch.add_column(sa.Column("repos_backfilled_at", sa.DateTime, nullable=True))


def downgrade() -> None:
    # the old schema cannot hold an ownerless key
    op.execute("DELETE FROM api_keys WHERE user_id IS NULL")
    with op.batch_alter_table("api_keys") as batch:
        batch.drop_constraint("fk_api_keys_created_by_users", type_="foreignkey")
        batch.drop_column("tenant_id")
        batch.drop_column("created_by")
        batch.alter_column("user_id", existing_type=sa.String(36), nullable=False)
    with op.batch_alter_table("projects") as batch:
        batch.drop_column("repos_backfilled_at")
    op.drop_index(
        "ix_project_repositories_project_id", table_name="project_repositories"
    )
    op.drop_table("project_repositories")
