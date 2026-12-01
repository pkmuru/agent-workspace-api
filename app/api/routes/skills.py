"""Skills: instructions that agents load when they need them.

A skill has a name, a description of when to use it, instructions (the body of a SKILL.md file,
in markdown) and optional supporting text files. An agent always sees the name and description
of every published skill; it loads a skill's instructions and files only when it needs them.

The life of a skill:
1. Draft. An admin saves the skill (PUT). Only its shape and sizes are checked, so a
   half-written skill can be saved. Saving again replaces the draft.
2. Publish. Checks the draft (it needs a description and instructions) and stores it as a new
   revision: 1, 2, 3, ... per name. A revision never changes. The skill's `published_revision`
   points at the revision that agents get.
3. Serve. The agent polls GET /api/skills/published for the published skills and its default
   skills. A conversation pins the revision of each skill it uses, and the agent fetches that
   revision once, with GET /api/skills/{name}/revisions/{version}. Publishing again does not
   change a running conversation; new conversations get the new revision.
4. Unpublish, delete, restore. Unpublishing stops serving the skill; the draft stays. Deleting
   removes the skill but not its revisions, so pinned conversations keep working, and restoring
   a revision brings it back as the draft.

Who may do what, as in the tool catalog (app/api/routes/catalog.py):
- Reading needs a signed-in user; every change needs a catalog admin (CatalogAdminDep).
- The two routes the agent calls also accept an app-only token (get_catalog_reader). They are on
  `published_router`, which is not under the router-wide sign-in (see app/main.py).

Every change is committed by its route. After a change, the route reads the skill again with
read_entry(), so the answer always shows what is stored.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Path, Query, Response, status
from pydantic import ValidationError
from sqlalchemy import Select, and_, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert  # PostgreSQL's INSERT: it also knows ON CONFLICT
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CatalogAdminDep, SessionDep, get_catalog_reader
from app.api.helpers import feed_version, invalid, not_found, problem
from app.core.security import CurrentUser
from app.models import AgentSkillDefaults, Skill, SkillRevision
from app.schemas import (
    SKILL_NAME_PATTERN,
    AgentSkillDefaultsIn,
    AgentSkillDefaultsList,
    AgentSkillDefaultsOut,
    DeletedSkill,
    DeletedSkillList,
    PublishedSkill,
    PublishedSkills,
    SkillEntry,
    SkillRevisionInfo,
    SkillRevisionList,
    SkillRevisionOut,
    SkillSpec,
    SkillState,
    SkillSummary,
    SkillSummaryList,
)

router = APIRouter(prefix="/skills", tags=["skills"])
# The routes the agent calls. Not under the router-wide sign-in (get_current_user), because an
# agent may call with an app-only token; get_catalog_reader checks the token instead.
published_router = APIRouter(prefix="/skills", tags=["skills"])

Name = Annotated[str, Path(pattern=SKILL_NAME_PATTERN, max_length=64)]
Version = Annotated[int, Path(ge=1)]
AgentId = Annotated[str, Path(min_length=1, max_length=128)]


# ---- Reading skills --------------------------------------------------------------------------


def with_published_bundle() -> Select:
    """A query for skills, each with the bundle of its published revision (None when the skill
    is not published). Add `.where(...)` and `.order_by(...)` as needed."""
    # An outer join: a skill that is not published has no revision to join, and it must still
    # be in the result (with None for the bundle). A plain join would leave it out.
    return select(Skill, SkillRevision.bundle).outerjoin(
        SkillRevision,
        and_(SkillRevision.name == Skill.name, SkillRevision.version == Skill.published_revision),
    )


def skill_state(draft: dict[str, Any], published: dict[str, Any] | None) -> SkillState:
    """draft: nothing is published; published: the draft is what is published; changed: the
    draft differs from what is published."""
    if published is None:
        return "draft"
    if published == draft:
        return "published"
    return "changed"


def summary(skill: Skill, published: dict[str, Any] | None) -> SkillSummary:
    """The skill as the list shows it. `published` is the bundle of its published revision."""
    return SkillSummary(
        name=skill.name,
        description=skill.draft.get("description", ""),
        tools=skill.draft.get("tools", []),
        state=skill_state(skill.draft, published),
        published_revision=skill.published_revision,
        updated_by=skill.updated_by,
        updated_by_name=skill.updated_by_name,
        updated_at=skill.updated_at,
        published_by=skill.published_by,
        published_by_name=skill.published_by_name,
        published_at=skill.published_at,
    )


async def read_entry(session: AsyncSession, name: str) -> SkillEntry:
    """The skill as the admins see it (the summary, the draft and the published bundle), or 404."""
    result = await session.execute(with_published_bundle().where(Skill.name == name))
    row = result.one_or_none()
    if row is None:
        raise not_found("Skill")
    skill, published = row
    # model_dump() gives the summary's fields by name; the entry adds the two bodies.
    return SkillEntry(**summary(skill, published).model_dump(), draft=skill.draft, published=published)


# ---- Changing skills -------------------------------------------------------------------------


async def save_draft(
    session: AsyncSession, name: str, draft: dict[str, Any], admin: CurrentUser
) -> SkillEntry:
    """Creates the skill, or replaces its draft. What is published stays as it is."""
    values = {"draft": draft, "updated_by": admin.id, "updated_by_name": admin.name, "updated_at": func.now()}
    # INSERT ... ON CONFLICT DO UPDATE, an "upsert": one statement that inserts the row, or,
    # when a skill of that name exists already, updates its draft instead.
    upsert = (
        insert(Skill)
        .values(name=name, **values)
        .on_conflict_do_update(index_elements=[Skill.name], set_=values)
    )
    await session.execute(upsert)
    await session.commit()
    return await read_entry(session, name)


async def lock_draft(session: AsyncSession, name: str) -> dict[str, Any]:
    """The skill's draft, or 404. The row stays locked until the transaction ends."""
    # FOR UPDATE locks the skill's row: a second publish of the same skill waits here until the
    # first one has committed, and so numbers its revision after the first one's.
    draft = await session.scalar(select(Skill.draft).where(Skill.name == name).with_for_update())
    if draft is None:
        raise not_found("Skill")
    return draft


def checked_for_publishing(draft: dict[str, Any]) -> SkillSpec:
    """The draft as a SkillSpec, or 422 with every problem. A published skill needs a
    description and instructions; a draft may still lack them."""
    try:
        spec = SkillSpec.model_validate(draft)
    except ValidationError as exc:
        # Saved before SkillSpec changed, or edited in the database.
        problems = []
        for error in exc.errors():
            field = ".".join(str(part) for part in error["loc"])
            problems.append(problem(field, error["msg"]))
        raise invalid(problems) from exc

    problems = []
    if not spec.description.strip():
        message = "A published skill needs a description: the agent reads it to decide when to use the skill."
        problems.append(problem("description", message))
    if not spec.instructions.strip():
        problems.append(problem("instructions", "A published skill needs instructions."))
    if problems:
        raise invalid(problems)
    return spec


async def next_version(session: AsyncSession, name: str) -> int:
    """The number of the skill's next revision: one more than its highest, or 1 for the first.
    Revisions outlive a deleted skill, so a new skill of the same name continues the numbering."""
    highest = await session.scalar(select(func.max(SkillRevision.version)).where(SkillRevision.name == name))
    if highest is None:
        return 1
    return highest + 1


async def add_revision(
    session: AsyncSession, name: str, version: int, spec: SkillSpec, admin: CurrentUser
) -> None:
    """Stores the spec as a revision of the skill."""
    revision = insert(SkillRevision).values(
        name=name,
        version=version,
        bundle=spec.model_dump(mode="json"),
        description=spec.description,  # a copy, for the agents' feed
        published_by=admin.id,
        published_by_name=admin.name,
        published_at=func.now(),  # the transaction's time: the same as the skill's published_at
    )
    await session.execute(revision)


async def point_at_revision(session: AsyncSession, name: str, version: int, admin: CurrentUser) -> None:
    """Makes `version` the skill's published revision: the one agents get."""
    published = (
        update(Skill)
        .where(Skill.name == name)
        .values(
            published_revision=version,
            published_by=admin.id,
            published_by_name=admin.name,
            published_at=func.now(),
        )
    )
    await session.execute(published)


# ---- Agent defaults --------------------------------------------------------------------------


def without_duplicates(names: list[str]) -> list[str]:
    """The names in their order, each once (where it first appears)."""
    unique = []
    for name in names:
        if name not in unique:
            unique.append(name)
    return unique


async def check_skills_exist(session: AsyncSession, names: list[str]) -> None:
    """422 naming every name that is not a skill. A skill that is not published is fine: it is
    left out of the feed until it is published."""
    existing = set(await session.scalars(select(Skill.name).where(Skill.name.in_(names))))
    problems = []
    for name in names:
        if name not in existing:
            problems.append(problem("skills", f"There is no skill {name}."))
    if problems:
        raise invalid(problems)


# ---- What the agent gets ---------------------------------------------------------------------


async def published_items(session: AsyncSession) -> list[PublishedSkill]:
    """Every published skill, by name: its name, its published revision, and the description
    in that revision."""
    # A plain (inner) join with the published revision: a skill that is not published has
    # none, so it is left out. The revision's `description` column is read, not its bundle,
    # so the instructions and files are not loaded on every poll.
    query = (
        select(Skill.name, SkillRevision.version, SkillRevision.description)
        .join(
            SkillRevision,
            and_(SkillRevision.name == Skill.name, SkillRevision.version == Skill.published_revision),
        )
        .order_by(Skill.name)
    )
    items = []
    for name, version, description in await session.execute(query):
        items.append(PublishedSkill(name=name, description=description, revision=version))
    return items


async def default_skills(
    session: AsyncSession, agent_id: str | None, items: list[PublishedSkill]
) -> list[str]:
    """The agent's default skills, in their stored order, leaving out those that are not in
    `items` (unpublished or deleted since they were chosen). Empty without an agent id, or when
    the agent has no defaults."""
    if agent_id is None:
        return []
    stored = await session.scalar(
        select(AgentSkillDefaults.skills).where(AgentSkillDefaults.agent_id == agent_id)
    )
    if stored is None:
        return []
    published_names = {item.name for item in items}
    defaults = []
    for name in stored:
        if name in published_names:
            defaults.append(name)
    return defaults


# ---- Routes: skills --------------------------------------------------------------------------
# `/deleted` and `/agents` are declared before `/{name}`; otherwise `GET /api/skills/agents`
# would be read as the skill "agents". (No skill may have those names, nor "published": see
# SkillSpec.)


@router.get("")
async def list_skills(session: SessionDep) -> SkillSummaryList:
    """Every skill, by name, without its instructions and files."""
    rows = await session.execute(with_published_bundle().order_by(Skill.name))
    items = []
    for skill, published in rows:
        items.append(summary(skill, published))
    return SkillSummaryList(items=items)


@router.get("/deleted")
async def list_deleted_skills(session: SessionDep) -> DeletedSkillList:
    """Deleted skills that were published once, by name, each with its newest revision: restore
    one of their revisions to bring them back. (A skill that was never published leaves nothing
    behind when it is deleted.)"""
    # Revisions of names that have no skill row any more. DISTINCT ON (name) keeps the first row
    # of each name, and the ORDER BY puts the newest revision first.
    query = (
        select(SkillRevision)
        .where(SkillRevision.name.not_in(select(Skill.name)))
        .distinct(SkillRevision.name)
        .order_by(SkillRevision.name, SkillRevision.version.desc())
    )
    items = []
    for revision in await session.scalars(query):
        deleted = DeletedSkill(
            name=revision.name,
            description=revision.description,
            last_revision=revision.version,
            published_by_name=revision.published_by_name,
            published_at=revision.published_at,
        )
        items.append(deleted)
    return DeletedSkillList(items=items)


@router.get("/agents")
async def list_agent_defaults(session: SessionDep) -> AgentSkillDefaultsList:
    """Every agent's default skills, by agent id."""
    rows = await session.scalars(select(AgentSkillDefaults).order_by(AgentSkillDefaults.agent_id))
    items = []
    for row in rows:
        items.append(AgentSkillDefaultsOut.model_validate(row))
    return AgentSkillDefaultsList(items=items)


@router.put("/agents/{agent_id}")
async def save_agent_defaults(
    agent_id: AgentId, body: AgentSkillDefaultsIn, admin: CatalogAdminDep, session: SessionDep
) -> AgentSkillDefaultsOut:
    """Sets the skills the agent uses when the user picks none, in order. Each name must be a
    skill (published or not): 422 names those that are not."""
    names = without_duplicates(body.skills)
    await check_skills_exist(session, names)
    values = {
        "skills": names,
        "updated_by": admin.id,
        "updated_by_name": admin.name,
        "updated_at": func.now(),
    }
    # An upsert, as in save_draft: creates the agent's row, or replaces its list.
    upsert = (
        insert(AgentSkillDefaults)
        .values(agent_id=agent_id, **values)
        .on_conflict_do_update(index_elements=[AgentSkillDefaults.agent_id], set_=values)
        .returning(AgentSkillDefaults)
    )
    row = (await session.execute(upsert)).scalar_one()  # an upsert always returns its row
    saved = AgentSkillDefaultsOut.model_validate(row)
    await session.commit()
    return saved


@router.delete("/agents/{agent_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_agent_defaults(agent_id: AgentId, admin: CatalogAdminDep, session: SessionDep) -> None:
    """The agent then has no default skills."""
    removed = delete(AgentSkillDefaults).where(AgentSkillDefaults.agent_id == agent_id)
    deleted = await session.scalar(removed.returning(AgentSkillDefaults.agent_id))
    if deleted is None:
        raise not_found("Agent defaults")
    await session.commit()


@router.get("/{name}")
async def get_skill(name: Name, session: SessionDep) -> SkillEntry:
    return await read_entry(session, name)


@router.put("/{name}")
async def save_skill(name: Name, spec: SkillSpec, admin: CatalogAdminDep, session: SessionDep) -> SkillEntry:
    """Creates the skill or replaces its draft. Only the shape and the sizes are checked, so a
    half-written skill can be saved; publishing checks the rest."""
    if spec.name != name:
        raise invalid([problem("name", f"The path names {name!r}, the spec {spec.name!r}.")])
    return await save_draft(session, name, spec.model_dump(mode="json"), admin)


@router.delete("/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_skill(name: Name, admin: CatalogAdminDep, session: SessionDep) -> None:
    """Deletes the skill. Its revisions stay: conversations that pinned one keep working, and a
    restore brings the skill back."""
    deleted = await session.scalar(delete(Skill).where(Skill.name == name).returning(Skill.name))
    if deleted is None:
        raise not_found("Skill")
    await session.commit()


@router.post("/{name}/publish")
async def publish_skill(name: Name, admin: CatalogAdminDep, session: SessionDep) -> SkillEntry:
    """Checks the draft and, when it has no problems, stores it as the skill's next revision,
    which agents then get. Otherwise 422 with every problem."""
    draft = await lock_draft(session, name)
    spec = checked_for_publishing(draft)
    version = await next_version(session, name)
    await add_revision(session, name, version, spec, admin)
    await point_at_revision(session, name, version, admin)
    await session.commit()
    return await read_entry(session, name)


@router.post("/{name}/unpublish")
async def unpublish_skill(name: Name, admin: CatalogAdminDep, session: SessionDep) -> SkillEntry:
    """Agents stop getting the skill; the draft and the revisions stay, so a conversation that
    pinned a revision can still fetch it."""
    unpublished = (
        update(Skill)
        .where(Skill.name == name)
        .values(published_revision=None, published_by=None, published_by_name=None, published_at=None)
        .returning(Skill.name)
    )
    changed = await session.scalar(unpublished)
    if changed is None:
        raise not_found("Skill")
    await session.commit()
    return await read_entry(session, name)


@router.get("/{name}/revisions")
async def list_revisions(name: Name, session: SessionDep) -> SkillRevisionList:
    """Who published which revision, and when, newest first; also of a deleted skill. The
    bundles are left out: GET /{name}/revisions/{version} has one."""
    query = (
        select(
            SkillRevision.version,
            SkillRevision.published_by,
            SkillRevision.published_by_name,
            SkillRevision.published_at,
        )
        .where(SkillRevision.name == name)
        .order_by(SkillRevision.version.desc())
    )
    items = []
    for row in await session.execute(query):
        items.append(SkillRevisionInfo.model_validate(row))
    return SkillRevisionList(items=items)


@router.post("/{name}/revisions/{version}/restore")
async def restore_revision(
    name: Name, version: Version, admin: CatalogAdminDep, session: SessionDep
) -> SkillEntry:
    """Makes that revision the draft, and brings back a deleted skill. Publishing it again is a
    separate step."""
    bundle = await session.scalar(
        select(SkillRevision.bundle).where(SkillRevision.name == name, SkillRevision.version == version)
    )
    if bundle is None:
        raise not_found("Revision")
    return await save_draft(session, name, bundle, admin)


# ---- Routes: what the agent calls ------------------------------------------------------------


@published_router.get("/published", dependencies=[Depends(get_catalog_reader)])
async def published_skills(
    session: SessionDep,
    response: Response,
    agent_id: Annotated[str | None, Query(alias="agentId", max_length=128)] = None,
    if_none_match: Annotated[str | None, Header()] = None,
) -> PublishedSkills:
    """What the agent polls: every published skill (name, description, published revision), and
    the agent's default skills.

    `version` is a hash of the content and also the ETag: with `If-None-Match: <the ETag>` the
    answer is 304 without a body, so polling costs little while nothing changes.
    """
    items = await published_items(session)
    defaults = await default_skills(session, agent_id, items)
    content = {"items": [item.model_dump() for item in items], "defaultSkills": defaults}
    version = feed_version(content, response, if_none_match)  # 304 when the caller has it already
    return PublishedSkills(version=version, items=items, default_skills=defaults)


@published_router.get("/{name}/revisions/{version}", dependencies=[Depends(get_catalog_reader)])
async def get_revision(name: Name, version: Version, session: SessionDep) -> SkillRevisionOut:
    """One published revision, as the agent loads it; also of a skill that is unpublished or
    deleted since. A revision never changes, so the agent can keep it for good."""
    revision = await session.get(SkillRevision, (name, version))  # by its primary key
    if revision is None:
        raise not_found("Revision")
    return SkillRevisionOut.model_validate(revision)
