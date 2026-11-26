"""Projects and the chats filed in them.

Revision ID: 0001
Revises:
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "projects",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("owner", sa.Text(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("length(name) >= 1", name=op.f("ck_projects_name_not_empty")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects")),
    )
    # A user cannot have two projects with the same name, ignoring case.
    op.create_index(
        "uq_projects_owner_lower_name", "projects", ["owner", sa.text("lower(name)")], unique=True
    )

    op.create_table(
        "project_threads",
        sa.Column("owner", sa.Text(), nullable=False),
        sa.Column("thread_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_project_threads_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("owner", "thread_id", name=op.f("pk_project_threads")),
    )
    op.create_index(op.f("ix_project_threads_project_id"), "project_threads", ["project_id"])


def downgrade() -> None:
    op.drop_table("project_threads")
    op.drop_table("projects")
