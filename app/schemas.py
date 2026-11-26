"""Request and response bodies. JSON uses camelCase; the web app mirrors these in src/schemas."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic.alias_generators import to_camel


class ApiModel(BaseModel):
    """Base of every body: `created_at` in Python is `createdAt` in JSON."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_name=True,  # Python code may also use the snake_case names
        from_attributes=True,  # a model can be built from a database row
    )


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
    project_id: UUID | None = Field(description="The project for the chat; null takes it out of its project.")


class ProjectOut(ApiModel):
    id: UUID
    name: str
    created_at: datetime
    updated_at: datetime
    thread_ids: list[str] = Field(description="Ids of the project's chats, oldest link first.")


class ProjectList(ApiModel):
    items: list[ProjectOut]
