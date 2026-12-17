"""The tool catalog: backends, tools and apps that the MCP server (staat-mcp) serves to agents.

This API stores, checks, publishes and keeps the history; it never runs a tool. The MCP
server fetches `GET /api/catalog/published` every few seconds (with its ETag) and serves what
it gets. Every backend, tool and app has a draft, which the admins edit, and the published spec,
which the MCP server gets. Publishing checks the draft and reports all problems at once. An app
is a page an MCP host shows a tool's result in; a tool names its app as it names its backend.
A tool without a backend calls nothing: it only opens its app, which gets the tool's arguments
and fetches what it shows by calling the tools the app lists (`tools`).

How the routes are written (as in projects.py):
- Reading needs a signed-in user; every change needs a catalog admin (CatalogAdminDep): a user
  whose GPN is in catalog.admin_users.
- A change is one SQL statement where possible, and routes commit themselves. Publishing stores
  the spec it has checked (not the draft column, which may have changed meanwhile).
- A backend and the published tools that use it must not get out of step when two admins act
  at the same time. Publishing a tool locks its backend's row (FOR SHARE) until it commits;
  unpublishing or deleting a backend changes its row first (which waits for that lock), then
  looks for tools that use it and answers 409, leaving the change uncommitted, if there are
  any. PostgreSQL runs each statement on the newest committed data, so that second look sees
  a tool published meanwhile. A tool's app is kept in step the same way.
"""

import json
import logging
import re
from collections.abc import Sequence
from typing import Annotated, Any, Literal, NamedTuple
from urllib.parse import urlparse

import jmespath
import jmespath.exceptions
import yaml
from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Response, status
from jsonschema.exceptions import SchemaError
from jsonschema.validators import validator_for
from pydantic import ValidationError
from sqlalchemy import Row, Select, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert  # PostgreSQL's INSERT: it also knows ON CONFLICT
from sqlalchemy.ext.asyncio import AsyncSession

from app import catalog_openapi, register
from app.api.deps import (
    CatalogAdminDep,
    CurrentUserDep,
    SessionDep,
    catalog_edit_refusal,
    get_catalog_reader,
    require_catalog_admin,
)
from app.api.helpers import feed_version, invalid, not_found, problem
from app.api.routes.skills import published_bundles
from app.catalog_openapi import OpenApiError
from app.core.config import settings
from app.core.security import CurrentUser
from app.models import AgentPrompt, CatalogApp, CatalogBackend, CatalogRevision, CatalogTool
from app.schemas import (
    ACTION_TYPES,
    AGENT_DESCRIPTION_MAX,
    DESCRIPTION_SECTIONS,
    PATH_PLACEHOLDER,
    AppSpec,
    BackendSpec,
    CatalogAccess,
    CatalogEntry,
    CatalogEntryList,
    CatalogOptions,
    CatalogRevisionList,
    CatalogRevisionOut,
    Classification,
    ContextVariableOption,
    ContextVariableSpec,
    OpenApiOperationList,
    OpenApiSpecIn,
    OpenApiTool,
    OpenApiToolIn,
    Problem,
    PublishedCatalog,
    ToolCheck,
    ToolNames,
    ToolSpec,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/catalog", tags=["catalog"])
# GET /published only. It is not under the router-wide sign-in (get_current_user), because the
# MCP server calls it with an app-only token; get_catalog_reader checks the token instead.
published_router = APIRouter(prefix="/catalog", tags=["catalog"])

Table = type[CatalogBackend | CatalogTool | CatalogApp]
# The tables with a draft and a published spec: entry() and save_draft() work on any of them
# (the agents' prompt templates are stored the same way, see prompts.py).
Record = CatalogBackend | CatalogTool | CatalogApp | AgentPrompt


class Kind(NamedTuple):
    table: Table
    spec: type[BackendSpec | ToolSpec | AppSpec]
    revision_kind: str  # catalog_revisions.kind
    label: str  # for messages


KINDS = {
    "backends": Kind(CatalogBackend, BackendSpec, "backend", "Backend"),
    "tools": Kind(CatalogTool, ToolSpec, "tool", "Tool"),
    "apps": Kind(CatalogApp, AppSpec, "app", "App"),
}
KindName = Annotated[Literal["backends", "tools", "apps"], Path(description="backends, tools or apps")]
# The field of a tool that names a record of that kind: one that a tool uses cannot be deleted or
# unpublished.
TOOL_FIELD = {"backends": "backend", "apps": "app"}
Name = Annotated[str, Path(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)]

# Every "${...}" in a template (query, body, headers, error messages), an unclosed "${..." too.
# Valid are what the MCP server fills in: "${args.<name>}" with a plain argument name, and
# "${context.<name>}" with the name of a context variable (catalog.context).
REFERENCE = re.compile(r"\$\{[^}]*\}?")
ARGUMENT = re.compile(r"\$\{args\.([A-Za-z_][A-Za-z0-9_]*)\}")
CONTEXT = re.compile(r"\$\{context\.([A-Za-z_][A-Za-z0-9_]*)\}")


# ---- Helpers ---------------------------------------------------------------------------------


def conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def agent_description(spec: dict[str, Any]) -> str | None:
    """A stored tool spec's description as the agent reads it; None when the spec no longer fits
    the model (stored before the model changed)."""
    try:
        return ToolSpec.model_validate(spec).served().description
    except ValidationError:
        return None


def entry(row: Record) -> CatalogEntry:
    if row.published is None:
        state = "draft"
    elif row.published == row.draft:
        state = "published"
    else:
        state = "changed"
    return CatalogEntry(
        agent_description=agent_description(row.published or row.draft)
        if isinstance(row, CatalogTool)
        else None,
        name=row.name,
        draft=row.draft,
        published=row.published,
        state=state,
        updated_by=row.updated_by,
        updated_by_name=row.updated_by_name,
        updated_at=row.updated_at,
        published_by=row.published_by,
        published_by_name=row.published_by_name,
        published_at=row.published_at,
    )


async def list_entries(session: AsyncSession, table: Table) -> CatalogEntryList:
    rows = await session.scalars(select(table).order_by(table.name))
    return CatalogEntryList(items=[entry(row) for row in rows])


async def save_draft(
    session: AsyncSession, table: type[Record], name: str, draft: dict[str, Any], admin: CurrentUser
) -> CatalogEntry:
    """Creates the record (a backend, a tool, a prompt template), or replaces its draft. The
    published spec stays as it is."""
    save = (
        insert(table)
        .values(
            name=name, draft=draft, updated_by=admin.id, updated_by_name=admin.name, updated_at=func.now()
        )
        .on_conflict_do_update(
            index_elements=[table.name],
            set_={
                "draft": draft,
                "updated_by": admin.id,
                "updated_by_name": admin.name,
                "updated_at": func.now(),
            },
        )
        .returning(table)
    )
    saved = entry((await session.execute(save)).scalar_one())  # an upsert always returns its row
    await session.commit()
    return saved


def name_mismatch(path_name: str, spec_name: str) -> HTTPException:
    return invalid([problem("name", f"The path names {path_name!r}, the spec {spec_name!r}.")])


def tool_using(field: str, name: str, *, drafts: bool) -> Select:
    """A query for one tool whose `field` (backend, app) names `name`: published, or (drafts=True)
    also as a draft."""
    uses = CatalogTool.published[field].astext == name
    if drafts:
        uses = or_(uses, CatalogTool.draft[field].astext == name)
    return select(CatalogTool.name).where(uses).order_by(CatalogTool.name).limit(1)


# ---- Checks on publish -----------------------------------------------------------------------


def parse(
    kind: Kind, draft: dict[str, Any]
) -> tuple[BackendSpec | ToolSpec | AppSpec | None, list[dict[str, str]]]:
    """The draft as a spec. A draft saved before the spec models changed may no longer fit them."""
    try:
        return kind.spec.model_validate(draft), []
    except ValidationError as exc:
        return None, [
            problem(".".join(str(part) for part in error["loc"]), error["msg"]) for error in exc.errors()
        ]


def host_problems(field: str, url: str) -> list[dict[str, str]]:
    host = urlparse(url).hostname
    # An empty catalog.allowed_hosts (the default) allows any host.
    if settings.catalog.allowed_hosts and host not in settings.catalog.allowed_hosts:
        return [problem(field, f"The host {host} is not in catalog.allowed_hosts.")]
    return []


def backend_problems(spec: BackendSpec) -> list[dict[str, str]]:
    problems = host_problems("base_url", spec.base_url)
    if spec.auth in ("obo", "app") and not spec.scopes:
        problems.append(problem("scopes", f"auth {spec.auth} needs at least one scope."))
    if spec.auth == "api_key" and not spec.api_key_ref:
        problems.append(problem("api_key_ref", "auth api_key needs the name of the MCP server's secret."))
    return problems


def references_in(template: Any) -> list[str]:
    """Every "${...}" in the strings of a JSON template, as written."""
    if isinstance(template, str):
        return REFERENCE.findall(template)
    if isinstance(template, dict):
        return [found for value in template.values() for found in references_in(value)]
    if isinstance(template, list):
        return [found for value in template for found in references_in(value)]
    return []


def mixed_values(template: Any) -> list[str]:
    """The strings of a JSON template that hold a "${context.x}" and an "${args.x}" together."""
    if isinstance(template, str):
        return [template] if CONTEXT.search(template) and ARGUMENT.search(template) else []
    if isinstance(template, dict):
        return [found for value in template.values() for found in mixed_values(value)]
    if isinstance(template, list):
        return [found for value in template for found in mixed_values(value)]
    return []


def tool_problems(spec: ToolSpec) -> list[dict[str, str]]:
    """Everything about the tool itself; its backend is checked in the database."""
    problems = []
    try:
        validator_for(spec.input_schema).check_schema(spec.input_schema)
    except SchemaError as exc:
        problems.append(problem("input_schema", f"Not a valid JSON Schema: {exc.message}"))
    properties = spec.input_schema.get("properties")
    arguments = set(properties) if isinstance(properties, dict) else set()

    # The path's placeholders are plain names already (ToolSpec checks it on save).
    for parameter in PATH_PLACEHOLDER.findall(spec.path or ""):
        if parameter not in arguments:
            problems.append(problem("path", f"{{{parameter}}} is not a property of input_schema."))
    templates = {"query": spec.query, "body": spec.body, "headers": spec.headers} | {
        f"errors.{index}.message": rule.message for index, rule in enumerate(spec.errors)
    }
    context = [variable.name for variable in settings.catalog.context]
    for field, template in templates.items():
        for reference in references_in(template):
            if variable := CONTEXT.fullmatch(reference):
                if variable.group(1) not in context:
                    known = ", ".join(context) or "none (catalog.context is empty)"
                    problems.append(problem(field, f"{reference}: not a context variable; known: {known}."))
            elif not (argument := ARGUMENT.fullmatch(reference)):
                message = "only ${args.<name>} or ${context.<name>} is allowed, with a plain name"
                problems.append(problem(field, f"{reference}: {message}."))
            elif argument.group(1) not in arguments:
                problems.append(problem(field, f"{reference}: not a property of input_schema."))
    # In one value, an argument (what the agent sends) could change what the user's value means,
    # e.g. widen a filter: "owner eq '${context.user_gpn}' and name eq '${args.name}'".
    for field in ("query", "body", "headers"):
        for value in mixed_values(templates[field]):
            message = "a context variable and an argument in one value; give each a value of its own"
            problems.append(problem(field, f"{value!r}: {message}."))

    if spec.select is not None:
        try:
            jmespath.compile(spec.select)
        except jmespath.exceptions.JMESPathError as exc:
            problems.append(problem("select", f"Not a valid JMESPath expression: {exc}"))
    if spec.sse is not None and spec.mode != "sse":
        problems.append(problem("sse", "Only allowed with mode sse."))

    # The model API refuses a longer tool description, and with it the agent's whole request.
    # What counts is the text the agent gets: the description with its sections.
    length = len(spec.served().description)
    if length > AGENT_DESCRIPTION_MAX:
        filled = [field for field, _ in DESCRIPTION_SECTIONS if getattr(spec, field)]
        what = "The description with its sections" if filled else "The description"
        message = (
            f"{what} is {length:,} characters; the agents' model accepts at most "
            f"{AGENT_DESCRIPTION_MAX:,} for a tool. Shorten it."
        )
        problems.append(problem(filled[-1] if filled else "description", message))
    return problems + call_problems(spec) + classification_problems(spec)


def call_problems(spec: ToolSpec) -> list[dict[str, str]]:
    """A tool with a backend has a method and a path. A tool without one opens its app and makes
    no call, so it names the app and none of the call's fields is filled."""
    problems = []
    if spec.backend is not None:
        if spec.method is None:
            problems.append(problem("method", "Choose the HTTP method."))
        if spec.path is None:
            problems.append(problem("path", "The path is empty."))
        return problems

    if spec.app is None:
        problems.append(problem("app", "A tool without a backend opens an app: choose it."))
    filled = {
        "method": spec.method is not None,
        "path": spec.path is not None,
        "mode": spec.mode != "rest",
        "sse": spec.sse is not None,
        "query": bool(spec.query),
        "body": spec.body is not None,
        "headers": bool(spec.headers),
        "select": spec.select is not None,
        "errors": bool(spec.errors),
    }
    for field, is_filled in filled.items():
        if is_filled:
            problems.append(problem(field, "Only with a backend: a tool without one makes no call."))
    return problems


def classification_problems(spec: ToolSpec) -> list[dict[str, str]]:
    """The tool says what it does, the MCP hints do not say otherwise, and its sensitivity is
    one of the configured labels."""
    problems = []
    hints = spec.annotations
    if spec.action_type is None:
        problems.append(problem("action_type", "Say what the tool does: READ, PREPARE or ACT."))
    elif spec.action_type == "READ":
        if hints.read_only_hint is False:
            problems.append(problem("annotations", "The action type is READ, but the read-only hint is off."))
        if hints.destructive_hint:
            message = "The action type is READ, but the destructive hint is on."
            problems.append(problem("annotations", message))
    elif hints.read_only_hint:
        message = f"The action type is {spec.action_type}, but the read-only hint is on."
        problems.append(problem("annotations", message))

    levels = settings.catalog.sensitivity_levels
    if spec.sensitivity and spec.sensitivity not in levels:
        allowed = ", ".join(levels) if levels else "none is configured"
        message = f"{spec.sensitivity} is not one of catalog.sensitivity_levels ({allowed})."
        problems.append(problem("sensitivity", message))
    return problems


async def tool_backend_problems(
    session: AsyncSession, spec: ToolSpec, *, lock: bool = True
) -> list[dict[str, str]]:
    """The tool's backend exists and is published. On publish its row stays locked (FOR SHARE)
    until the publish commits, so nobody unpublishes or deletes it meanwhile; a check that
    stores nothing (lock=False) only looks. A tool without a backend has nothing to check."""
    if spec.backend is None:
        return []
    query = select(CatalogBackend.published).where(CatalogBackend.name == spec.backend)
    backend = await session.execute(query.with_for_update(read=True) if lock else query)
    row = backend.one_or_none()
    if row is None:
        return [problem("backend", f"The backend {spec.backend} does not exist.")]
    if row.published is None:
        return [problem("backend", f"The backend {spec.backend} is not published.")]
    return []


async def tool_app_problems(
    session: AsyncSession, spec: ToolSpec, *, lock: bool = True
) -> list[dict[str, str]]:
    """The tool's app, when it names one, exists and is published; locked as the backend is."""
    if spec.app is None:
        return []
    query = select(CatalogApp.published).where(CatalogApp.name == spec.app)
    app = (await session.execute(query.with_for_update(read=True) if lock else query)).one_or_none()
    if app is None:
        return [problem("app", f"The app {spec.app} does not exist.")]
    if app.published is None:
        return [problem("app", f"The app {spec.app} is not published.")]
    return []


async def app_tool_problems(session: AsyncSession, spec: AppSpec) -> list[dict[str, str]]:
    """The tools the app's page may call exist and are published. Not locked: a tool that is
    unpublished later is not served, so the page just cannot call it."""
    if not spec.tools:
        return []
    rows = await session.execute(
        select(CatalogTool.name, CatalogTool.published).where(CatalogTool.name.in_(spec.tools))
    )
    # Tool name -> whether it is published, for the listed tools that exist.
    is_published = {name: published_spec is not None for name, published_spec in rows}
    problems = []
    for name in spec.tools:
        if name not in is_published:
            problems.append(problem("tools", f"The tool {name} does not exist."))
        elif not is_published[name]:
            problems.append(problem("tools", f"The tool {name} is not published."))
    return problems


def served_specs[S: (BackendSpec, ToolSpec, AppSpec)](
    spec_model: type[S], kind: str, rows: Sequence[Row[str, dict[str, Any] | None]]
) -> list[S]:
    """The enabled specs among published rows. A row that does not fit the spec model (stored
    before the model changed, or written by hand) is left out and logged, so one bad row does
    not take the whole catalog down. It is logged on every fetch until it is fixed or unpublished."""
    specs = []
    for name, published in rows:
        try:
            spec = spec_model.model_validate(published)
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or '-'}: {e['msg']}" for e in exc.errors())
            logger.error(
                "Catalog %s %s is not served, its published spec is invalid: %s", kind, name, problems
            )
            continue
        if spec.enabled:
            specs.append(spec)
    return specs


# ---- Routes ----------------------------------------------------------------------------------


@router.get("/access")
async def catalog_access(user: CurrentUserDep) -> CatalogAccess:
    """Whether the signed-in user may edit the catalog, and if not, why (the same text as the
    403 of an edit). Reading needs only a sign-in."""
    reason = catalog_edit_refusal(user)
    return CatalogAccess(can_edit=reason is None, reason=reason)


# The two lists are separate routes, not `GET /{kind}`: that would also catch `GET /published`.
@router.get("/backends")
async def list_backends(session: SessionDep) -> CatalogEntryList:
    return await list_entries(session, CatalogBackend)


@router.get("/tools")
async def list_tools(session: SessionDep) -> CatalogEntryList:
    return await list_entries(session, CatalogTool)


@router.get("/apps")
async def list_apps(session: SessionDep) -> CatalogEntryList:
    return await list_entries(session, CatalogApp)


@router.get("/options")
async def catalog_options() -> CatalogOptions:
    """The choices of a tool's classification fields, the limit on what the agent reads, and the
    context variables a tool's templates may use."""
    return CatalogOptions(
        action_types=list(ACTION_TYPES),
        sensitivity_levels=settings.catalog.sensitivity_levels,
        description_limit=AGENT_DESCRIPTION_MAX,
        context_variables=[
            ContextVariableOption(name=variable.name, description=variable.description)
            for variable in settings.catalog.context
        ],
    )


@router.post("/tools/check")
async def check_tool(spec: ToolSpec, session: SessionDep) -> ToolCheck:
    """A tool draft as the MCP server would get it, and everything publishing would refuse.
    Nothing is stored. The web app shows `served` as "what the agent sees" and sends it to the
    MCP server's test route, so no rule of this API is written a second time there."""
    served = spec.served()
    problems = (
        tool_problems(spec)
        + await tool_backend_problems(session, spec, lock=False)
        + await tool_app_problems(session, spec, lock=False)
    )
    return ToolCheck(
        served=served,
        description_length=len(served.description),
        description_limit=AGENT_DESCRIPTION_MAX,
        problems=[Problem(**found) for found in problems],
    )


async def stored_tools(session: AsyncSession, names: Sequence[str]) -> dict[str, ToolSpec]:
    """The named tools as specs: what is published, else the draft. A tool that is not in the
    catalog, or whose stored spec no longer fits the model, is left out."""
    rows = await session.execute(
        select(CatalogTool.name, func.coalesce(CatalogTool.published, CatalogTool.draft)).where(
            CatalogTool.name.in_(names)
        )
    )
    tools = {}
    for name, spec in rows:
        try:
            tools[name] = ToolSpec.model_validate(spec)
        except ValidationError:
            continue
    return tools


@router.post("/classification")
async def classify_tools(body: ToolNames, session: SessionDep) -> Classification:
    """How a set of tools is classified together, for a skill that links them: the highest
    action type and the highest sensitivity among them."""
    tools = await stored_tools(session, body.tools)
    return register.classify(body.tools, tools, settings.catalog.sensitivity_levels)


@router.get("/register")
async def catalog_register(
    session: SessionDep, output: Annotated[Literal["yaml", "json"], Query(alias="format")] = "yaml"
) -> Response:
    """Every tool and skill the agents get, in the shape of the governance template
    (app/register.py), as YAML or JSON. Made from what is published: nobody writes it."""
    tools = (await offered(session)).tools
    document = register.build(tools, await published_bundles(session), settings.catalog.sensitivity_levels)
    if output == "json":
        return Response(json.dumps(document, indent=2, ensure_ascii=False), media_type="application/json")
    text = yaml.safe_dump(document, sort_keys=False, allow_unicode=True, width=100)
    return Response(text, media_type="application/yaml")


@router.get("/{kind}/{name}")
async def get_entry(kind: KindName, name: Name, session: SessionDep) -> CatalogEntry:
    row = await session.get(KINDS[kind].table, name)
    if row is None:
        raise not_found(KINDS[kind].label)
    return entry(row)


@router.put("/backends/{name}")
async def save_backend(
    name: Name, spec: BackendSpec, admin: CatalogAdminDep, session: SessionDep
) -> CatalogEntry:
    """Creates the backend or replaces its draft. Only single fields are checked; see publish."""
    if spec.name != name:
        raise name_mismatch(name, spec.name)
    return await save_draft(session, CatalogBackend, name, spec.model_dump(mode="json"), admin)


@router.put("/tools/{name}")
async def save_tool(name: Name, spec: ToolSpec, admin: CatalogAdminDep, session: SessionDep) -> CatalogEntry:
    """Creates the tool or replaces its draft. `name` is `<group>_<name>` of the spec, the name
    the agent sees. Only single fields are checked; see publish."""
    if spec.tool_name != name:
        raise name_mismatch(name, spec.tool_name)
    return await save_draft(session, CatalogTool, name, spec.model_dump(mode="json"), admin)


@router.put("/apps/{name}")
async def save_app(name: Name, spec: AppSpec, admin: CatalogAdminDep, session: SessionDep) -> CatalogEntry:
    """Creates the app or replaces its draft. Only single fields are checked; see publish."""
    if spec.name != name:
        raise name_mismatch(name, spec.name)
    return await save_draft(session, CatalogApp, name, spec.model_dump(mode="json"), admin)


@router.delete("/{kind}/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_entry(kind: KindName, name: Name, admin: CatalogAdminDep, session: SessionDep) -> None:
    """Deletes the draft and the published spec; the revisions stay. A backend or app that a
    tool uses (as a draft or published) cannot be deleted: 409."""
    table = KINDS[kind].table
    deleted = await session.scalar(delete(table).where(table.name == name).returning(table.name))
    if deleted is None:
        raise not_found(KINDS[kind].label)
    field = TOOL_FIELD.get(kind)
    if field and (tool := await session.scalar(tool_using(field, name, drafts=True))):
        # Not committed: get_session rolls the delete back.
        raise conflict(f"The tool {tool} uses this {field}.")
    await session.commit()


@router.post("/{kind}/{name}/publish")
async def publish(kind: KindName, name: Name, admin: CatalogAdminDep, session: SessionDep) -> CatalogEntry:
    """Checks the draft and, when it has no problems, makes it the published spec and adds a
    revision. Otherwise 422 with every problem."""
    catalog = KINDS[kind]
    draft = await session.scalar(select(catalog.table.draft).where(catalog.table.name == name))
    if draft is None:
        raise not_found(catalog.label)

    spec, problems = parse(catalog, draft)
    if isinstance(spec, BackendSpec):
        problems += backend_problems(spec)
    elif isinstance(spec, ToolSpec):
        problems += (
            tool_problems(spec)
            + await tool_backend_problems(session, spec)
            + await tool_app_problems(session, spec)
        )
    elif isinstance(spec, AppSpec):
        problems += host_problems("html_url", spec.html_url)
        problems += await app_tool_problems(session, spec)
    if spec is None or problems:
        raise invalid(problems)

    published = spec.model_dump(mode="json")
    store = (
        update(catalog.table)
        .where(catalog.table.name == name)
        .values(
            published=published,
            published_by=admin.id,
            published_by_name=admin.name,
            published_at=func.now(),
        )
        .returning(catalog.table)
    )
    row = await session.scalar(store)
    if row is None:  # deleted meanwhile
        raise not_found(catalog.label)
    # The row lock of the update above makes two publishes of the same name wait for each
    # other, so they cannot both take the same version.
    next_version = (
        select(func.coalesce(func.max(CatalogRevision.version), 0) + 1)
        .where(CatalogRevision.kind == catalog.revision_kind, CatalogRevision.name == name)
        .scalar_subquery()
    )
    await session.execute(
        insert(CatalogRevision).values(
            kind=catalog.revision_kind,
            name=name,
            version=next_version,
            spec=published,
            published_by=admin.id,
            published_by_name=admin.name,
            published_at=func.now(),  # the transaction's time: the same as the row's published_at
        )
    )
    published_entry = entry(row)
    await session.commit()
    return published_entry


@router.post("/{kind}/{name}/unpublish")
async def unpublish(kind: KindName, name: Name, admin: CatalogAdminDep, session: SessionDep) -> CatalogEntry:
    """The MCP server stops serving it; the draft stays. A backend or app that a published tool
    uses cannot be unpublished: 409."""
    table = KINDS[kind].table
    clear = (
        update(table)
        .where(table.name == name)
        .values(published=None, published_by=None, published_by_name=None, published_at=None)
        .returning(table)
    )
    row = await session.scalar(clear)
    if row is None:
        raise not_found(KINDS[kind].label)
    field = TOOL_FIELD.get(kind)
    if field and (tool := await session.scalar(tool_using(field, name, drafts=False))):
        # Not committed: get_session rolls the unpublish back.
        raise conflict(f"The published tool {tool} uses this {field}.")
    unpublished = entry(row)
    await session.commit()
    return unpublished


@router.get("/{kind}/{name}/revisions")
async def list_revisions(kind: KindName, name: Name, session: SessionDep) -> CatalogRevisionList:
    """Every published spec, newest first (also of a deleted backend or tool)."""
    revision_kind = KINDS[kind].revision_kind
    rows = await session.scalars(
        select(CatalogRevision)
        .where(CatalogRevision.kind == revision_kind, CatalogRevision.name == name)
        .order_by(CatalogRevision.version.desc())
    )
    return CatalogRevisionList(items=[CatalogRevisionOut.model_validate(row) for row in rows])


@router.post("/{kind}/{name}/revisions/{version}/restore")
async def restore_revision(
    kind: KindName, name: Name, version: int, admin: CatalogAdminDep, session: SessionDep
) -> CatalogEntry:
    """Makes that revision the draft (and brings back a deleted backend or tool). Publishing it
    again is a separate step."""
    catalog = KINDS[kind]
    spec = await session.scalar(
        select(CatalogRevision.spec).where(
            CatalogRevision.kind == catalog.revision_kind,
            CatalogRevision.name == name,
            CatalogRevision.version == version,
        )
    )
    if spec is None:
        raise not_found("Revision")
    return await save_draft(session, catalog.table, name, spec, admin)


# ---- Import from OpenAPI (app/catalog_openapi.py) --------------------------------------------
# Plain `def`: parsing a large spec is CPU work, so FastAPI runs these on a worker thread.


def unreadable(exc: OpenApiError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))


@router.post("/openapi/operations", dependencies=[Depends(require_catalog_admin)])
def openapi_operations(body: OpenApiSpecIn) -> OpenApiOperationList:
    """The endpoints of an OpenAPI 3 spec, for the web app's import. Nothing is stored."""
    try:
        return catalog_openapi.list_operations(body.spec)
    except OpenApiError as exc:
        raise unreadable(exc) from exc


@router.post("/openapi/tool", dependencies=[Depends(require_catalog_admin)])
def openapi_tool(body: OpenApiToolIn) -> OpenApiTool:
    """One endpoint as a tool spec that names `backend`, which need not exist yet. Nothing is
    stored. What publishing would still refuse comes back as warnings: a draft may be unfinished."""
    try:
        result = catalog_openapi.to_tool(body.spec, body.operation, body.backend)
    except OpenApiError as exc:
        raise unreadable(exc) from exc
    result.warnings += [f"{p['field']}: {p['message']}" for p in tool_problems(result.tool)]
    return result


class Offered(NamedTuple):
    """What offered() returns: read it as `offered.tools`, or unpack all three."""

    backends: list[BackendSpec]
    tools: list[ToolSpec]
    apps: list[AppSpec]


async def offered(session: AsyncSession) -> Offered:
    """What the agents are offered, each by name: every published and enabled backend and app,
    and every published and enabled tool whose backend is among them. A tool without a backend
    only opens its app, so it is offered when its app is. A tool with a backend whose app is not
    among the apps is still offered: the MCP server serves it without its app."""
    backend_rows = await session.execute(
        select(CatalogBackend.name, CatalogBackend.published)
        .where(CatalogBackend.published.is_not(None))
        .order_by(CatalogBackend.name)
    )
    tool_rows = await session.execute(
        select(CatalogTool.name, CatalogTool.published)
        .where(CatalogTool.published.is_not(None))
        .order_by(CatalogTool.name)
    )
    app_rows = await session.execute(
        select(CatalogApp.name, CatalogApp.published)
        .where(CatalogApp.published.is_not(None))
        .order_by(CatalogApp.name)
    )
    backends = served_specs(BackendSpec, "backend", backend_rows.all())
    apps = served_specs(AppSpec, "app", app_rows.all())
    backend_names = {backend.name for backend in backends}
    app_names = {app.name for app in apps}

    # The MCP server would skip the others, so they are left out here too, and the register and
    # the agents' prompt never name them.
    tools = []
    for tool in served_specs(ToolSpec, "tool", tool_rows.all()):
        if tool.backend is None:
            # It calls nothing and only opens its app: without the app it has nothing to show.
            if tool.app in app_names:
                tools.append(tool)
        elif tool.backend in backend_names:
            # Its backend is offered (not disabled, its row not invalid), so its call can work.
            tools.append(tool)
    return Offered(backends, tools, apps)


@published_router.get("/published", dependencies=[Depends(get_catalog_reader)])
async def published_catalog(
    session: SessionDep, response: Response, if_none_match: Annotated[str | None, Header()] = None
) -> PublishedCatalog:
    """What the MCP server serves: every published and enabled backend and app, and every
    published and enabled tool whose backend is among them (a tool without a backend: whose
    app is among them). A tool comes as the MCP server runs it (ServedTool): its description is
    the finished text the agent reads. `context` is
    catalog.context: the context variables the MCP server fills in from the user's token.

    `version` is a hash of the content, so it changes with every publish or unpublish that
    changes what the MCP server gets, and stays when nothing did. It is also the ETag: with
    `If-None-Match: <the ETag>` the answer is 304 without a body.
    """
    backends, specs, apps = await offered(session)
    tools = [spec.served() for spec in specs]
    context = [
        ContextVariableSpec.model_validate(variable.model_dump()) for variable in settings.catalog.context
    ]
    content = {
        "backends": [spec.model_dump(mode="json") for spec in backends],
        "tools": [tool.model_dump(mode="json") for tool in tools],
        "apps": [app.model_dump(mode="json") for app in apps],
        "context": [variable.model_dump(mode="json") for variable in context],
    }
    version = feed_version(content, response, if_none_match)  # 304 when the caller has it already
    return PublishedCatalog(version=version, backends=backends, tools=tools, apps=apps, context=context)
