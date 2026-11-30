"""The tool catalog: backends and tools that the MCP server (staat-mcp) serves to agents.

This API stores, checks, publishes and keeps the history; it never runs a tool. The MCP
server fetches `GET /api/catalog/published` every few seconds (with its ETag) and serves what
it gets. Every backend and tool has a draft, which the admins edit, and the published spec,
which the MCP server gets. Publishing checks the draft and reports all problems at once.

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
  a tool published meanwhile.
"""

import hashlib
import json
import logging
import re
from collections.abc import Sequence
from typing import Annotated, Any, Literal, NamedTuple
from urllib.parse import urlparse

import jmespath
import jmespath.exceptions
from fastapi import APIRouter, Depends, Header, HTTPException, Path, Response, status
from jsonschema.exceptions import SchemaError
from jsonschema.validators import validator_for
from pydantic import ValidationError
from sqlalchemy import Row, Select, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert  # PostgreSQL's INSERT: it also knows ON CONFLICT
from sqlalchemy.ext.asyncio import AsyncSession

from app import catalog_openapi
from app.api.deps import (
    CatalogAdminDep,
    CurrentUserDep,
    SessionDep,
    catalog_edit_refusal,
    get_catalog_reader,
    require_catalog_admin,
)
from app.catalog_openapi import OpenApiError
from app.core.config import settings
from app.core.security import CurrentUser
from app.models import CatalogBackend, CatalogRevision, CatalogTool
from app.schemas import (
    PATH_PLACEHOLDER,
    BackendSpec,
    CatalogAccess,
    CatalogEntry,
    CatalogEntryList,
    CatalogRevisionList,
    CatalogRevisionOut,
    OpenApiOperationList,
    OpenApiSpecIn,
    OpenApiTool,
    OpenApiToolIn,
    PublishedCatalog,
    ToolSpec,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/catalog", tags=["catalog"])
# GET /published only. It is not under the router-wide sign-in (get_current_user), because the
# MCP server calls it with an app-only token; get_catalog_reader checks the token instead.
published_router = APIRouter(prefix="/catalog", tags=["catalog"])

Table = type[CatalogBackend | CatalogTool]


class Kind(NamedTuple):
    table: Table
    spec: type[BackendSpec | ToolSpec]
    revision_kind: str  # catalog_revisions.kind
    label: str  # for messages


KINDS = {
    "backends": Kind(CatalogBackend, BackendSpec, "backend", "Backend"),
    "tools": Kind(CatalogTool, ToolSpec, "tool", "Tool"),
}
KindName = Annotated[Literal["backends", "tools"], Path(description="backends or tools")]
Name = Annotated[str, Path(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)]

# Every "${...}" in a template (query, body, headers, error messages), an unclosed "${..." too.
# Only "${args.<name>}" with a plain argument name is valid: what the MCP server fills in.
REFERENCE = re.compile(r"\$\{[^}]*\}?")
ARGUMENT = re.compile(r"\$\{args\.([A-Za-z_][A-Za-z0-9_]*)\}")


# ---- Helpers ---------------------------------------------------------------------------------


def not_found(label: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{label} not found.")


def conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def problem(field: str, message: str) -> dict[str, str]:
    return {"field": field, "message": message}


def invalid(problems: list[dict[str, str]]) -> HTTPException:
    """422 with every problem: `{"detail": [{"field": ..., "message": ...}, ...]}`."""
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=problems)


def entry(row: CatalogBackend | CatalogTool) -> CatalogEntry:
    if row.published is None:
        state = "draft"
    elif row.published == row.draft:
        state = "published"
    else:
        state = "changed"
    return CatalogEntry(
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
    session: AsyncSession, table: Table, name: str, draft: dict[str, Any], admin: CurrentUser
) -> CatalogEntry:
    """Creates the backend or tool, or replaces its draft. The published spec stays as it is."""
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


def tool_using(backend: str, *, drafts: bool) -> Select:
    """A query for one tool that uses the backend: published, or (drafts=True) also as a draft."""
    uses = CatalogTool.published["backend"].astext == backend
    if drafts:
        uses = or_(uses, CatalogTool.draft["backend"].astext == backend)
    return select(CatalogTool.name).where(uses).order_by(CatalogTool.name).limit(1)


# ---- Checks on publish -----------------------------------------------------------------------


def parse(kind: Kind, draft: dict[str, Any]) -> tuple[BackendSpec | ToolSpec | None, list[dict[str, str]]]:
    """The draft as a spec. A draft saved before the spec models changed may no longer fit them."""
    try:
        return kind.spec.model_validate(draft), []
    except ValidationError as exc:
        return None, [
            problem(".".join(str(part) for part in error["loc"]), error["msg"]) for error in exc.errors()
        ]


def backend_problems(spec: BackendSpec) -> list[dict[str, str]]:
    problems = []
    host = urlparse(spec.base_url).hostname
    # An empty catalog.allowed_hosts (the default) allows any host.
    if settings.catalog.allowed_hosts and host not in settings.catalog.allowed_hosts:
        problems.append(problem("base_url", f"The host {host} is not in catalog.allowed_hosts."))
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
    for parameter in PATH_PLACEHOLDER.findall(spec.path):
        if parameter not in arguments:
            problems.append(problem("path", f"{{{parameter}}} is not a property of input_schema."))
    templates = {"query": spec.query, "body": spec.body, "headers": spec.headers} | {
        f"errors.{index}.message": rule.message for index, rule in enumerate(spec.errors)
    }
    for field, template in templates.items():
        for reference in references_in(template):
            if not (argument := ARGUMENT.fullmatch(reference)):
                message = "only ${args.<name>} is allowed, with a plain argument name"
                problems.append(problem(field, f"{reference}: {message}."))
            elif argument.group(1) not in arguments:
                problems.append(problem(field, f"{reference}: not a property of input_schema."))

    if spec.select is not None:
        try:
            jmespath.compile(spec.select)
        except jmespath.exceptions.JMESPathError as exc:
            problems.append(problem("select", f"Not a valid JMESPath expression: {exc}"))
    if spec.sse is not None and spec.mode != "sse":
        problems.append(problem("sse", "Only allowed with mode sse."))
    return problems


async def tool_backend_problems(session: AsyncSession, spec: ToolSpec) -> list[dict[str, str]]:
    """The tool's backend exists and is published. Its row stays locked (FOR SHARE) until the
    publish commits, so nobody unpublishes or deletes it meanwhile."""
    backend = await session.execute(
        select(CatalogBackend.published).where(CatalogBackend.name == spec.backend).with_for_update(read=True)
    )
    row = backend.one_or_none()
    if row is None:
        return [problem("backend", f"The backend {spec.backend} does not exist.")]
    if row.published is None:
        return [problem("backend", f"The backend {spec.backend} is not published.")]
    return []


def served_specs[S: (BackendSpec, ToolSpec)](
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


@router.delete("/{kind}/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_entry(kind: KindName, name: Name, admin: CatalogAdminDep, session: SessionDep) -> None:
    """Deletes the draft and the published spec; the revisions stay. A backend that a tool uses
    (as a draft or published) cannot be deleted: 409."""
    table = KINDS[kind].table
    deleted = await session.scalar(delete(table).where(table.name == name).returning(table.name))
    if deleted is None:
        raise not_found(KINDS[kind].label)
    if kind == "backends" and (tool := await session.scalar(tool_using(name, drafts=True))):
        # Not committed: get_session rolls the delete back.
        raise conflict(f"The tool {tool} uses this backend.")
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
        problems += tool_problems(spec) + await tool_backend_problems(session, spec)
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
    """The MCP server stops serving it; the draft stays. A backend that a published tool uses
    cannot be unpublished: 409."""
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
    if kind == "backends" and (tool := await session.scalar(tool_using(name, drafts=False))):
        # Not committed: get_session rolls the unpublish back.
        raise conflict(f"The published tool {tool} uses this backend.")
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


@published_router.get("/published", dependencies=[Depends(get_catalog_reader)])
async def published_catalog(
    session: SessionDep, response: Response, if_none_match: Annotated[str | None, Header()] = None
) -> PublishedCatalog:
    """What the MCP server serves: every published and enabled backend, and every published and
    enabled tool whose backend is among them.

    `version` is a hash of the content, so it changes with every publish or unpublish that
    changes what the MCP server gets, and stays when nothing did. It is also the ETag: with
    `If-None-Match: <the ETag>` the answer is 304 without a body.
    """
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
    backends = served_specs(BackendSpec, "backend", backend_rows.all())
    # A tool without its backend would fail in the MCP server, so it is left out too: its
    # backend is disabled, or its backend's row is invalid.
    backend_names = {backend.name for backend in backends}
    tools = [
        tool for tool in served_specs(ToolSpec, "tool", tool_rows.all()) if tool.backend in backend_names
    ]

    content = {
        "backends": [spec.model_dump(mode="json") for spec in backends],
        "tools": [spec.model_dump(mode="json") for spec in tools],
    }
    canonical = json.dumps(content, sort_keys=True, separators=(",", ":")).encode()
    version = hashlib.sha256(canonical).hexdigest()[:20]
    etag = f'"{version}"'
    if if_none_match is not None:
        # A list of ETags, maybe weak (W/"..."); "*" matches any.
        sent = {tag.strip().removeprefix("W/") for tag in if_none_match.split(",")}
        if etag in sent or "*" in sent:
            # FastAPI answers an HTTPException with status 304 without a body.
            raise HTTPException(status_code=status.HTTP_304_NOT_MODIFIED, headers={"ETag": etag})
    response.headers["ETag"] = etag
    return PublishedCatalog(version=version, backends=backends, tools=tools)
