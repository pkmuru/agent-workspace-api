"""Projects: a user's groups of chats, like Microsoft Copilot's Projects.

The chats live on the Agent Server; here we keep the project names and which chat (thread id)
is in which project. A thread id from someone else in a project is harmless: the web app looks
the chats up on the Agent Server, which only returns the caller's own threads.

How the routes are written:
- Every statement names the caller (`owner` = the user's Entra object id), so nobody can read
  or change another user's projects.
- A change is one SQL statement that also checks the owner (`UPDATE ... WHERE id AND owner
  RETURNING id`): no id back means the project is not the caller's. No row is read first, so
  two requests at the same time cannot get in each other's way.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, status
from sqlalchemy import Select, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert  # PostgreSQL's INSERT: it also knows ON CONFLICT
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep, SessionDep
from app.models import Project, ProjectThread
from app.schemas import ProjectIn, ProjectList, ProjectOut, ThreadProjectIn

router = APIRouter(tags=["projects"])

ThreadId = Annotated[str, Path(min_length=1, max_length=200)]


def not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")


def name_taken() -> HTTPException:
    """The database refused the name: its unique index allows a name once per user, ignoring case."""
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT, detail="You already have a project with this name."
    )


def select_projects(owner: str) -> Select:
    """One row per project of this user, by name, with the columns of `ProjectOut`.

    The database collects each project's chat ids (oldest first) in the same query:
    `array(SELECT thread_id FROM project_threads WHERE project_id = projects.id ORDER BY added_at)`.
    """
    thread_ids = (
        select(ProjectThread.thread_id)
        .where(ProjectThread.project_id == Project.id)
        .order_by(ProjectThread.added_at)
        .scalar_subquery()
    )
    return (
        select(
            Project.id,
            Project.name,
            Project.created_at,
            Project.updated_at,
            func.array(thread_ids).label("thread_ids"),
        )
        .where(Project.owner == owner)
        .order_by(func.lower(Project.name))
    )


async def get_project(session: AsyncSession, owner: str, project_id: UUID) -> ProjectOut:
    """The user's project as the API returns it, or 404."""
    rows = await session.execute(select_projects(owner).where(Project.id == project_id))
    row = rows.one_or_none()
    if row is None:
        raise not_found()
    return ProjectOut.model_validate(row)


@router.get("/projects")
async def list_projects(user: CurrentUserDep, session: SessionDep) -> ProjectList:
    rows = await session.execute(select_projects(user.id))
    return ProjectList(items=rows.all())


@router.post("/projects", status_code=status.HTTP_201_CREATED)
async def create_project(body: ProjectIn, user: CurrentUserDep, session: SessionDep) -> ProjectOut:
    new_project = insert(Project).values(owner=user.id, name=body.name).returning(Project.id)
    try:
        result = await session.execute(new_project)
    except IntegrityError as exc:
        raise name_taken() from exc
    project_id = result.scalar_one()
    await session.commit()
    return await get_project(session, user.id, project_id)


@router.patch("/projects/{project_id}")
async def rename_project(
    project_id: UUID, body: ProjectIn, user: CurrentUserDep, session: SessionDep
) -> ProjectOut:
    rename = (
        update(Project)
        .where(Project.id == project_id, Project.owner == user.id)
        .values(name=body.name, updated_at=func.now())
        .returning(Project.id)
    )
    try:
        renamed = await session.scalar(rename)
    except IntegrityError as exc:
        raise name_taken() from exc
    if renamed is None:
        raise not_found()
    await session.commit()
    return await get_project(session, user.id, project_id)


@router.delete("/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(project_id: UUID, user: CurrentUserDep, session: SessionDep) -> None:
    """Deletes the project only. Its chats go back to the ungrouped list: the database removes
    their links to the project (ON DELETE CASCADE)."""
    deleted = await session.scalar(
        delete(Project).where(Project.id == project_id, Project.owner == user.id).returning(Project.id)
    )
    if deleted is None:
        raise not_found()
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
    touch_project = (
        update(Project)
        .where(Project.id == body.project_id, Project.owner == user.id)
        .values(updated_at=func.now())
        .returning(Project.id)
    )
    if await session.scalar(touch_project) is None:
        raise not_found()

    # A chat has at most one link (primary key: owner + thread id). Add it, or if the chat is
    # already in a project, point its link at this one.
    link = insert(ProjectThread).values(owner=user.id, thread_id=thread_id, project_id=body.project_id)
    await session.execute(
        link.on_conflict_do_update(
            index_elements=[ProjectThread.owner, ProjectThread.thread_id],
            set_={"project_id": body.project_id, "added_at": func.now()},
        )
    )
    await session.commit()
