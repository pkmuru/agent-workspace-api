"""Request and response bodies. JSON uses camelCase; the web app mirrors these in src/schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints
from pydantic.alias_generators import to_camel


class ApiModel(BaseModel):
    # Attribute docstrings become the field descriptions in /docs.
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, use_attribute_docstrings=True)


class Person(ApiModel):
    id: str
    display_name: str
    email: str
    job_title: str | None = None
    department: str | None = None
    office_location: str | None = None
    phone: str | None = None


class PersonList(ApiModel):
    items: list[Person]


ProjectName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class ProjectIn(ApiModel):
    name: ProjectName


class ThreadProjectIn(ApiModel):
    project_id: UUID | None
    """Required; `null` takes the chat out of its project."""


class ProjectOut(ApiModel):
    id: UUID
    name: str
    created_at: datetime
    updated_at: datetime
    thread_ids: list[str]
    """Ids of the project's chats, oldest link first."""


class ProjectList(ApiModel):
    items: list[ProjectOut]
