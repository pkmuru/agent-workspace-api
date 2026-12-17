"""The agents' prompt: the part of an agent's system prompt that is about its tools and skills.

Nobody writes that text by hand. An agent fetches it from `GET /api/prompts/published?agentId=`,
and this API writes it at that moment, from what is published: the tools of the catalog and the
conversation's skills, through a template (app/prompt_render.py). So a tool or skill that is
published changes every agent's prompt by itself, and the wording can be changed without a
release.

A template is stored per agent, with a draft and what is published, like a catalog record
(the same columns, the same CatalogEntry). Which template writes an agent's prompt:

    1. the agent's own, when it has a published one
    2. the one named "default", when that is published
    3. the built-in one (app/prompt_default.j2)

Reading needs a signed-in user; every change needs a catalog admin. The agents' route checks
the token itself, as GET /api/catalog/published does: an agent may call with an app-only token.
"""

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Path, Query, Response, status
from pydantic import ValidationError
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import prompt_render
from app.api.deps import CatalogAdminDep, SessionDep, get_catalog_reader
from app.api.helpers import feed_version, invalid, not_found, problem
from app.api.routes.catalog import entry, name_mismatch, offered, save_draft
from app.api.routes.skills import AGENT_ID_PATTERN, default_skills, published_bundles, published_items
from app.core.config import settings
from app.models import AgentPrompt, AgentPromptRevision
from app.prompt_render import BUILTIN_TEMPLATE, PromptError
from app.schemas import (
    DEFAULT_PROMPT,
    PROMPT_TEXT_MAX,
    RESERVED_PROMPT_NAMES,
    CatalogEntry,
    CatalogRevisionList,
    CatalogRevisionOut,
    Problem,
    PromptList,
    PromptPreview,
    PromptPreviewIn,
    PromptSpec,
    PublishedPrompt,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/prompts", tags=["prompts"])
# GET /published only: not under the router-wide sign-in, see the module's first lines.
published_router = APIRouter(prefix="/prompts", tags=["prompts"])

# A template's name: an agent's id as the agent sends it (a graph id or a UUID), or "default".
Name = Annotated[str, Path(pattern=AGENT_ID_PATTERN, max_length=128)]
AgentIdQuery = Annotated[str, Query(alias="agentId", pattern=AGENT_ID_PATTERN, max_length=128)]
# ?skills=a,b: the conversation's skills, in order. An empty value means no skills. Only the
# characters of skill names: a name that is no published skill is left out anyway.
SkillsQuery = Annotated[str | None, Query(pattern=r"^[a-z0-9,-]*$", max_length=2000)]


# ---- Rendering -------------------------------------------------------------------------------


async def values_for(session: AsyncSession, agent_id: str, skills: list[str] | None) -> dict[str, Any]:
    """What a template is rendered on, for that agent: the tools the agents get, and the named
    skills in that order (None: the agent's default skills). A skill that is not published is
    left out, as the agents' feed leaves it out."""
    tools = (await offered(session)).tools
    if skills is None:
        skills = await default_skills(session, agent_id, await published_items(session))
    order = {name: position for position, name in enumerate(skills)}
    bundles = sorted(await published_bundles(session, list(order)), key=lambda skill: order[skill.name])
    return prompt_render.context(agent_id, tools, bundles, settings.catalog.sensitivity_levels)


def template_problems(template: str, values: dict[str, Any]) -> list[dict[str, str]]:
    """What publishing refuses: an empty template, and one that cannot be rendered on what is
    published now or on an empty catalog (an agent must get a prompt on its first day too)."""
    if not template.strip():
        return [problem("template", "The template is empty.")]
    nothing = prompt_render.context(values["agent"]["id"], [], [], settings.catalog.sensitivity_levels)
    for case in (values, nothing):
        try:
            prompt_render.render(template, case)
        except PromptError as exc:
            return [problem("template", str(exc))]
    return []


async def published_templates(session: AsyncSession, agent_id: str) -> list[tuple[str, str]]:
    """The templates that may write the agent's prompt, best first, as (whose, template): the
    agent's own and "default" where published, then always the built-in one."""
    rows = await session.execute(
        select(AgentPrompt.name, AgentPrompt.published).where(
            AgentPrompt.name.in_([agent_id, DEFAULT_PROMPT]), AgentPrompt.published.is_not(None)
        )
    )
    stored = {}
    for name, published in rows:
        try:
            stored[name] = PromptSpec.model_validate(published).template
        except ValidationError:
            logger.error("Prompt template %s is not used, its published spec is invalid", name)
    found = [(name, stored[name]) for name in dict.fromkeys([agent_id, DEFAULT_PROMPT]) if name in stored]
    return [*found, ("builtin", BUILTIN_TEMPLATE)]


# ---- Routes ----------------------------------------------------------------------------------
# `/preview` is declared before `/{name}`, and `/published` is on the router that comes first
# (app/main.py); no template may have those names (RESERVED_PROMPT_NAMES).


@router.get("")
async def list_prompts(session: SessionDep) -> PromptList:
    """Every stored template, the built-in one, and what a template may use."""
    rows = await session.scalars(select(AgentPrompt).order_by(AgentPrompt.name))
    return PromptList(
        items=[entry(row) for row in rows], builtin_template=BUILTIN_TEMPLATE, fields=prompt_render.FIELDS
    )


@router.post("/preview")
async def preview(body: PromptPreviewIn, admin: CatalogAdminDep, session: SessionDep) -> PromptPreview:
    """A template as text, on the tools and skills as they are published now, with everything
    publishing would refuse. Nothing is stored. Admins only: it runs a template."""
    values = await values_for(session, body.agent_id, body.skills)
    problems = template_problems(body.template, values)
    text = "" if problems else prompt_render.render(body.template, values)
    return PromptPreview(
        text=text,
        length=len(text),
        limit=PROMPT_TEXT_MAX,
        problems=[Problem(**found) for found in problems],
    )


@router.get("/{name}")
async def get_prompt(name: Name, session: SessionDep) -> CatalogEntry:
    row = await session.get(AgentPrompt, name)
    if row is None:
        raise not_found("Prompt")
    return entry(row)


@router.put("/{name}")
async def save_prompt(
    name: Name, spec: PromptSpec, admin: CatalogAdminDep, session: SessionDep
) -> CatalogEntry:
    """Creates the agent's template or replaces its draft. `name` is the agent's id, or
    "default". What is published stays as it is; see publish."""
    if spec.name != name:
        raise name_mismatch(name, spec.name)
    if name in RESERVED_PROMPT_NAMES:
        raise invalid([problem("name", f"{name!r} cannot be a template's name: it is a path of this API.")])
    return await save_draft(session, AgentPrompt, name, spec.model_dump(mode="json"), admin)


@router.delete("/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_prompt(name: Name, admin: CatalogAdminDep, session: SessionDep) -> None:
    """Deletes the draft and what is published; the revisions stay. The agent then gets the
    "default" template's text, or the built-in one's."""
    deleted = await session.scalar(
        delete(AgentPrompt).where(AgentPrompt.name == name).returning(AgentPrompt.name)
    )
    if deleted is None:
        raise not_found("Prompt")
    await session.commit()


@router.post("/{name}/publish")
async def publish(name: Name, admin: CatalogAdminDep, session: SessionDep) -> CatalogEntry:
    """Checks the draft and, when it has no problems, makes it what the agent gets and adds a
    revision. Otherwise 422 with every problem."""
    draft = await session.scalar(select(AgentPrompt.draft).where(AgentPrompt.name == name))
    if draft is None:
        raise not_found("Prompt")
    try:
        spec = PromptSpec.model_validate(draft)
    except ValidationError as exc:
        raise invalid(
            [problem(".".join(str(part) for part in error["loc"]), error["msg"]) for error in exc.errors()]
        ) from exc
    # "default" is rendered as for an agent without default skills: it has to work for any agent.
    problems = template_problems(spec.template, await values_for(session, name, None))
    if problems:
        raise invalid(problems)

    published = spec.model_dump(mode="json")
    store = (
        update(AgentPrompt)
        .where(AgentPrompt.name == name)
        .values(
            published=published, published_by=admin.id, published_by_name=admin.name, published_at=func.now()
        )
        .returning(AgentPrompt)
    )
    row = await session.scalar(store)
    if row is None:  # deleted meanwhile
        raise not_found("Prompt")
    # The row lock of the update above makes two publishes of the same name wait for each
    # other, so they cannot both take the same version.
    next_version = (
        select(func.coalesce(func.max(AgentPromptRevision.version), 0) + 1)
        .where(AgentPromptRevision.name == name)
        .scalar_subquery()
    )
    await session.execute(
        insert(AgentPromptRevision).values(
            name=name,
            version=next_version,
            spec=published,
            published_by=admin.id,
            published_by_name=admin.name,
            published_at=func.now(),
        )
    )
    published_entry = entry(row)
    await session.commit()
    return published_entry


@router.post("/{name}/unpublish")
async def unpublish(name: Name, admin: CatalogAdminDep, session: SessionDep) -> CatalogEntry:
    """The agent stops getting this template's text (it gets the "default" one's, or the
    built-in one's); the draft stays."""
    clear = (
        update(AgentPrompt)
        .where(AgentPrompt.name == name)
        .values(published=None, published_by=None, published_by_name=None, published_at=None)
        .returning(AgentPrompt)
    )
    row = await session.scalar(clear)
    if row is None:
        raise not_found("Prompt")
    unpublished = entry(row)
    await session.commit()
    return unpublished


@router.get("/{name}/revisions")
async def list_revisions(name: Name, session: SessionDep) -> CatalogRevisionList:
    """Every published template of that name, newest first (also of a deleted one)."""
    rows = await session.scalars(
        select(AgentPromptRevision)
        .where(AgentPromptRevision.name == name)
        .order_by(AgentPromptRevision.version.desc())
    )
    return CatalogRevisionList(items=[CatalogRevisionOut.model_validate(row) for row in rows])


@router.post("/{name}/revisions/{version}/restore")
async def restore_revision(
    name: Name, version: int, admin: CatalogAdminDep, session: SessionDep
) -> CatalogEntry:
    """Makes that revision the draft (and brings back a deleted template). Publishing it again
    is a separate step."""
    spec = await session.scalar(
        select(AgentPromptRevision.spec).where(
            AgentPromptRevision.name == name, AgentPromptRevision.version == version
        )
    )
    if spec is None:
        raise not_found("Revision")
    return await save_draft(session, AgentPrompt, name, spec, admin)


@published_router.get("/published", dependencies=[Depends(get_catalog_reader)])
async def published_prompt(
    session: SessionDep,
    response: Response,
    agent_id: AgentIdQuery,
    skills: SkillsQuery = None,
    if_none_match: Annotated[str | None, Header()] = None,
) -> PublishedPrompt:
    """What an agent puts into its system prompt about its tools and skills, written now from
    what is published. `skills` are the conversation's skills, in order (`?skills=a,b`; empty
    for none); without it, the agent's default skills.

    `version` is a hash of the text and also the ETag: with `If-None-Match: <the ETag>` the
    answer is 304 without a body while the text is the same.

    A published template that cannot be rendered any more is skipped (and logged), so an agent
    always gets a prompt: in the end the built-in template's.
    """
    names = None if skills is None else [name for name in skills.split(",") if name]
    values = await values_for(session, agent_id, names)
    for whose, template in await published_templates(session, agent_id):
        try:
            text = prompt_render.render(template, values)
        except PromptError as exc:
            logger.error("Prompt template %s is not used for agent %s: %s", whose, agent_id, exc)
            continue
        content = {"agentId": agent_id, "template": whose, "text": text}
        version = feed_version(content, response, if_none_match)  # 304 when the caller has it already
        return PublishedPrompt(version=version, agent_id=agent_id, template=whose, text=text)
    raise RuntimeError("The built-in prompt template cannot be rendered")  # a bug in prompt_default.j2
