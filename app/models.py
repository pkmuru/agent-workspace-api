"""The database tables, as SQLAlchemy classes for the queries to use.

The tables themselves are created by sql/schema.sql, which also holds the constraints and
indexes. These classes only name the columns and their Python types; when sql/schema.sql
changes, change them to match.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, FetchedValue
from sqlalchemy.dialects.postgresql import JSONB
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


class CatalogRecord:
    """The columns of catalog_backends, catalog_tools and agent_prompts: one record with a draft
    and what is published.

    `draft` and `published` hold a whole spec (BackendSpec, ToolSpec, PromptSpec in
    app/schemas.py) as JSON.
    none_as_null: Python None is SQL NULL (not published), not the JSON value `null`.
    """

    name: Mapped[str] = mapped_column(primary_key=True)
    draft: Mapped[dict[str, Any]] = mapped_column(JSONB)
    published: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    updated_by: Mapped[str]
    updated_by_name: Mapped[str]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    published_by: Mapped[str | None]
    published_by_name: Mapped[str | None]
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CatalogBackend(CatalogRecord, Base):
    __tablename__ = "catalog_backends"


class CatalogTool(CatalogRecord, Base):
    """`name` is the name the agent sees: `<group>_<name>` of the spec."""

    __tablename__ = "catalog_tools"


class CatalogRevision(Base):
    """A published spec, kept for the history. `kind` is 'backend' or 'tool'."""

    __tablename__ = "catalog_revisions"

    kind: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONB)
    published_by: Mapped[str]
    published_by_name: Mapped[str]
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AgentPrompt(CatalogRecord, Base):
    """The prompt template of one agent, with a draft and what is published, as a catalog record.
    `name` is the agent's id, or "default" for the agents that have none of their own. `draft`
    and `published` hold a whole PromptSpec."""

    __tablename__ = "agent_prompts"


class AgentPromptRevision(Base):
    """A published prompt template, kept for the history."""

    __tablename__ = "agent_prompt_revisions"

    name: Mapped[str] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONB)
    published_by: Mapped[str]
    published_by_name: Mapped[str]
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Skill(Base):
    """One skill. `draft` holds a whole SkillSpec (app/schemas.py) as JSON. `published_revision`
    is the version in skill_revisions that agents get; None when the skill is not published."""

    __tablename__ = "skills"

    name: Mapped[str] = mapped_column(primary_key=True)
    draft: Mapped[dict[str, Any]] = mapped_column(JSONB)
    published_revision: Mapped[int | None]
    updated_by: Mapped[str]
    updated_by_name: Mapped[str]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    published_by: Mapped[str | None]
    published_by_name: Mapped[str | None]
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SkillRevision(Base):
    """A published skill, kept for good: conversations pin it by `name` and `version`.
    `bundle` holds the SkillSpec as it was published; `description` is a copy of its
    description, so the agents' feed need not load the bundle."""

    __tablename__ = "skill_revisions"

    name: Mapped[str] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    bundle: Mapped[dict[str, Any]] = mapped_column(JSONB)
    description: Mapped[str]
    published_by: Mapped[str]
    published_by_name: Mapped[str]
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AgentSkillDefaults(Base):
    """The skills an agent uses when the user picks none: skill names, in order."""

    __tablename__ = "agent_skill_defaults"

    agent_id: Mapped[str] = mapped_column(primary_key=True)
    skills: Mapped[list[str]] = mapped_column(JSONB)
    updated_by: Mapped[str]
    updated_by_name: Mapped[str]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class GeneratedFile(Base):
    """A file made for a user (a deck an agent's tool built). `owner` is the user's Entra object
    id; only that user downloads it, until `expires_at`."""

    __tablename__ = "generated_files"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=FetchedValue())
    owner: Mapped[str]
    name: Mapped[str]
    mime: Mapped[str]
    size: Mapped[int]  # the bytes are in Azure Blob Storage, under the id (app/core/storage.py)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=FetchedValue())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
