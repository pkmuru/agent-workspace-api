"""Database tables. Schema changes go through an Alembic migration (migrations/versions)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, MetaData, String, Text, func, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    # Predictable constraint names, so later migrations can refer to them.
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class Project(Base):
    """A user's group of chats. `owner` is the user's Entra object id."""

    __tablename__ = "projects"
    __table_args__ = (CheckConstraint("length(name) >= 1", name="name_not_empty"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    owner: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# A user cannot have two projects with the same name, ignoring case.
PROJECT_NAME_INDEX = "uq_projects_owner_lower_name"
Index(PROJECT_NAME_INDEX, Project.owner, func.lower(Project.name), unique=True)


class ProjectThread(Base):
    """Which chat is in which project. The chat itself lives on the Agent Server; only its
    thread id is kept here. The primary key makes a chat belong to at most one project."""

    __tablename__ = "project_threads"

    owner: Mapped[str] = mapped_column(Text, primary_key=True)
    thread_id: Mapped[str] = mapped_column(Text, primary_key=True)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
