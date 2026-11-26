"""Projects: a user's groups of chats, like Microsoft Copilot's Projects.

The chats live on the Agent Server; here we keep the project names and which chat (thread id)
is in which project. Every statement is scoped to the caller (`owner` = Entra object id).

A thread id from someone else in a project is harmless: the web app looks the chats up on the
Agent Server, which only returns the caller's own threads.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, status
from sqlalchemy import Row, Select, delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep, SessionDep
from app.models import PROJECT_NAME_INDEX, Project, ProjectThread
from app.schemas import ProjectIn, ProjectList, ProjectOut, ThreadProjectIn

router = APIRouter(tags=["projects"])

DUPLICATE = "You already have a project with this name."
NOT_FOUND = "Project not found."

ThreadId = Annotated[str, Path(min_length=1, max_length=200)]


def select_projects(owner: str) -> Select:
    """One row per project of this user, with the ids of its chats (oldest link first)."""
    thread_ids = func.array_agg(aggregate_order_by(ProjectThread.thread_id, ProjectThread.added_at)).filter(
        ProjectThread.thread_id.is_not(None)
    )
    return (
        select(
            Project.id, Project.name, Project.created_at, Project.updated_at, thread_ids.label("thread_ids")
        )
        .outerjoin(ProjectThread, ProjectThread.project_id == Project.id)
        .where(Project.owner == owner)
        .group_by(Project.id)
        .order_by(func.lower(Project.name))
    )


def to_project(row: Row) -> ProjectOut:
    return ProjectOut(
        id=row.id,
        name=row.name,
        created_at=row.created_at,
        updated_at=row.updated_at,
        thread_ids=row.thread_ids or [],
    )


async def get_project(session: AsyncSession, owner: str, project_id: UUID) -> ProjectOut:
    row = (await session.execute(select_projects(owner).where(Project.id == project_id))).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, NOT_FOUND)
    return to_project(row)


def is_duplicate_name(exc: IntegrityError) -> bool:
    """True when the unique name index was violated; any other violation is a bug (500)."""
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None) == PROJECT_NAME_INDEX


@router.get("/projects")
async def list_projects(user: CurrentUserDep, session: SessionDep) -> ProjectList:
    rows = await session.execute(select_projects(user.id))
    return ProjectList(items=[to_project(row) for row in rows])


@router.post("/projects", status_code=status.HTTP_201_CREATED)
async def create_project(body: ProjectIn, user: CurrentUserDep, session: SessionDep) -> ProjectOut:
    try:
        project_id = await session.scalar(
            insert(Project).values(owner=user.id, name=body.name).returning(Project.id)
        )
    except IntegrityError as exc:
        if is_duplicate_name(exc):
            raise HTTPException(status.HTTP_409_CONFLICT, DUPLICATE) from exc
        raise
    await session.commit()
    return await get_project(session, user.id, project_id)


@router.patch("/projects/{project_id}")
async def rename_project(
    project_id: UUID, body: ProjectIn, user: CurrentUserDep, session: SessionDep
) -> ProjectOut:
    try:
        result = await session.execute(
            update(Project)
            .where(Project.id == project_id, Project.owner == user.id)
            .values(name=body.name, updated_at=func.now())
        )
    except IntegrityError as exc:
        if is_duplicate_name(exc):
            raise HTTPException(status.HTTP_409_CONFLICT, DUPLICATE) from exc
        raise
    if result.rowcount == 0:
        raise HTTPException(status.HTTP_404_NOT_FOUND, NOT_FOUND)
    await session.commit()
    return await get_project(session, user.id, project_id)


@router.delete("/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(project_id: UUID, user: CurrentUserDep, session: SessionDep) -> None:
    """Deletes the project only; its chats go back to the ungrouped list (the links cascade)."""
    result = await session.execute(delete(Project).where(Project.id == project_id, Project.owner == user.id))
    if result.rowcount == 0:
        raise HTTPException(status.HTTP_404_NOT_FOUND, NOT_FOUND)
    await session.commit()


@router.put("/threads/{thread_id}/project", status_code=status.HTTP_204_NO_CONTENT)
async def set_thread_project(
    thread_id: ThreadId, body: ThreadProjectIn, user: CurrentUserDep, session: SessionDep
) -> None:
    """Moves a chat into a project (out of any other one), or out of its project."""
    if body.project_id is None:
        await session.execute(
            delete(ProjectThread).where(ProjectThread.owner == user.id, ProjectThread.thread_id == thread_id)
        )
        await session.commit()
        return

    # One statement checks that the project is the caller's, locks it and marks it as changed.
    result = await session.execute(
        update(Project)
        .where(Project.id == body.project_id, Project.owner == user.id)
        .values(updated_at=func.now())
    )
    if result.rowcount == 0:
        raise HTTPException(status.HTTP_404_NOT_FOUND, NOT_FOUND)

    link = upsert(ProjectThread).values(owner=user.id, thread_id=thread_id, project_id=body.project_id)
    await session.execute(
        link.on_conflict_do_update(
            index_elements=[ProjectThread.owner, ProjectThread.thread_id],
            set_={"project_id": link.excluded.project_id, "added_at": func.now()},
        )
    )
    await session.commit()
