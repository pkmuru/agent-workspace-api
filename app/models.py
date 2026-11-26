"""The database tables, as SQLAlchemy classes for the queries to use.

The tables themselves are created by sql/schema.sql, which also holds the constraints and
indexes. These classes only name the columns and their Python types; when sql/schema.sql
changes, change them to match.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, FetchedValue
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Project(Base):
    """A user's group of chats. `owner` is the user's Entra object id."""

    __tablename__ = "projects"

    # FetchedValue: the database fills it in (gen_random_uuid() in sql/schema.sql).
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=FetchedValue())
    owner: Mapped[str]
    name: Mapped[str]
    # timestamptz in PostgreSQL: a point in time, with its time zone.
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ProjectThread(Base):
    """Which chat (thread id on the Agent Server) is in which project; at most one per chat."""

    __tablename__ = "project_threads"

    owner: Mapped[str] = mapped_column(primary_key=True)
    thread_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[uuid.UUID]
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
