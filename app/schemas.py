"""Request and response bodies. JSON uses camelCase; the web app mirrors these in src/schemas.

The exception are the specs: the catalog's BackendSpec and ToolSpec (the contract with the MCP
server) and SkillSpec (the contract with the agents). They keep snake_case names.
"""

import re
from datetime import datetime
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlparse
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StringConstraints,
    field_validator,
    model_validator,
)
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


class UserProfile(ApiModel):
    """The signed-in user, from their access token (GET /api/me). A field is null when the token
    does not carry its claim."""

    oid: str
    name: str | None = None
    upn: str | None = None
    email: str | None = None
    gpn: str | None = None


class M365Agent(ApiModel):
    """A Microsoft 365 (Copilot) agent the user can chat with."""

    id: str = Field(description="Work IQ's agent id; the agent passes it to Work IQ's `ask`.")
    name: str
    provider: str | None = Field(default=None, description="Who made the agent, when Work IQ says.")
    description: str | None = None


class M365AgentList(ApiModel):
    items: list[M365Agent] = Field(description="By name.")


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


# ---- The tool catalog -----------------------------------------------------------------------
#
# BackendSpec and ServedTool are the contract with the MCP server (staat-mcp), which fetches them
# from GET /api/catalog/published and keeps read-side copies (src/staat_mcp/catalog/specs.py).
# ToolSpec is what is stored: a ServedTool is made from it (ToolSpec.served()).
# tests/data/catalog.example.json is checked in both projects' tests, so the two cannot drift
# apart unnoticed. JSON names are snake_case, as in the MCP server's config.yaml. A spec is
# stored with every default filled in, so the MCP server never guesses one.
#
# These models check single fields only, so a half-finished draft can be saved. What a spec
# needs beyond that (its backend is published, its JSON Schema and JMESPath are valid, ...) is
# checked on publish (app/api/routes/catalog.py).


def can_be_stored(text: str) -> bool:
    """Whether PostgreSQL can store the text. It cannot store a NUL character (\\u0000), and
    not half of a surrogate pair either (a broken emoji), which is not valid UTF-8. Pasted text
    sometimes has them, and without this check the save would fail with a 500."""
    if "\x00" in text:
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def unstorable_text_path(value: Any, path: str = "") -> str | None:
    """Where in a JSON value (a spec as it arrives) there is a text that cannot be stored, such
    as "files.references/api.md"; None when every text is fine. It looks at every text, however
    deep: the function calls itself for what is inside an object or a list."""
    if isinstance(value, str):
        return None if can_be_stored(value) else path
    if isinstance(value, dict):
        for key, item in value.items():
            inside = f"{path}.{key}" if path else str(key)
            if isinstance(key, str) and not can_be_stored(key):
                return path or "a field name"
            found = unstorable_text_path(item, inside)
            if found is not None:
                return found
    if isinstance(value, list):
        for index, item in enumerate(value):
            found = unstorable_text_path(item, f"{path}.{index}")
            if found is not None:
                return found
    return None


class Spec(BaseModel):
    # A misspelt field is an error instead of being ignored (and lost).
    model_config = ConfigDict(extra="forbid")

    # mode="before": runs on the JSON as it arrives, before the fields are checked.
    @model_validator(mode="before")
    @classmethod
    def only_text_that_can_be_stored(cls, data: Any) -> Any:
        where = unstorable_text_path(data)
        if where is not None:
            raise ValueError(
                f"{where}: has a character that cannot be stored (a NUL character, or half of an "
                "emoji). Remove it and save again."
            )
        return data


# Lowercase letters, digits and "_", starting with a letter: as the MCP server names tools.
CatalogName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)]

# Many agents accept tool names up to 64 characters.
TOOL_NAME_MAX = 64

# Limits on the free text of a tool or backend, in characters. They are generous: the point is
# that nobody stores megabytes by accident (a pasted log, a huge imported schema), because every
# tool's description and argument schema go into the agent's context.
TOOL_DESCRIPTION_MAX = 4000
# The whole spec as JSON. One limit for everything inside it (templates, input_schema, error
# messages, headers), instead of one per field.
SPEC_JSON_MAX = 50_000


def check_spec_size(spec: BaseModel, what: str) -> None:
    """Raises ValueError when the spec, as JSON, is longer than SPEC_JSON_MAX."""
    size = len(spec.model_dump_json())
    if size > SPEC_JSON_MAX:
        raise ValueError(f"the {what} is too large: {size:,} characters as JSON, at most {SPEC_JSON_MAX:,}")


BackendAuth = Literal["obo", "app", "passthrough", "api_key", "none"]
Seconds = Annotated[float, Field(gt=0)]


def absolute_http_url(value: str) -> str:
    parsed = urlparse(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("must be an absolute http or https URL")
    return value.strip().rstrip("/")


class BackendSpec(Spec):
    """A service the MCP server calls: where it is, and how the MCP server signs in to it."""

    name: CatalogName
    base_url: Annotated[str, AfterValidator(absolute_http_url)] = Field(
        description="Absolute http(s) URL, no trailing /. Its host must be in catalog.allowed_hosts, if set."
    )
    auth: BackendAuth = Field(
        default="obo",
        description="obo: the user's token exchanged on-behalf-of; app: the MCP server's own token; "
        "passthrough: the caller's token as is; api_key: a key in a header; none.",
    )
    scopes: list[str] = Field(default=[], description="Scopes of the token; needed for obo and app.")
    api_key_ref: str = Field(
        default="",
        description="For auth api_key: the NAME of a secret held by the MCP server, never the secret itself.",
    )
    api_key_header: str = "X-Api-Key"
    headers: dict[str, str] = Field(default={}, description="Sent with every request.")
    timeout_seconds: Seconds = 30.0
    stream_idle_timeout_seconds: Seconds = 120.0
    stream_total_timeout_seconds: Seconds = 300.0
    endpoints: dict[str, str] = Field(
        default={}, description="Endpoint name -> path, for the MCP server's own (Python) tools."
    )
    probe_path: str = Field(
        default="", description="Path the MCP server's checks GET; the base URL when empty."
    )
    enabled: bool = True

    @model_validator(mode="after")
    def not_too_large(self) -> Self:
        check_spec_size(self, "backend")
        return self


class SseSpec(Spec):
    """How the MCP server reads a Server-Sent Events stream."""

    decoder: Literal["text", "typed", "array"] = "typed"
    text_field: str | None = None
    progress: Literal["none", "text", "raw"] = "text"


class ErrorRule(Spec):
    """A backend error, turned into a message the agent understands."""

    status: Annotated[int, Field(ge=300, le=599)]
    contains: str | None = Field(default=None, description="Only when the response body contains this text.")
    message: str = Field(
        description='Template: "${args.x}" is the argument x, "${context.x}" the context variable x, as text.'
    )


def unset(value: object) -> bool:
    return value is None


def empty(value: str) -> bool:
    """For Field(exclude_if=...): leaves a text field out of the JSON while it is empty."""
    return value == ""


def none_listed(value: list[Any]) -> bool:
    """For Field(exclude_if=...): leaves a list out of the JSON while it is empty."""
    return not value


# ---- A tool: what an author writes (ToolSpec) and what the MCP server runs (ServedTool) ---------
#
# A model picks tools by their name, description and argument schema only, and MCP has no field
# for "when to use", "when not to use", "what is needed first" or "what comes back". So an author
# writes those as fields of their own, and ToolSpec.served() joins them into the one description
# the agent reads. That is the only place they are joined: the MCP server and the web app get
# the finished text and add nothing to it.

# The sections under a tool's description, in the order the agent reads them: the field of
# ToolSpec and the line that starts it.
DESCRIPTION_SECTIONS = (
    ("use_when", "Use this tool when:"),
    ("not_for", "Do not use this tool for:"),
    ("prerequisites", "Before calling:"),
    ("output", "Returns:"),
)
# Each of those sections, in characters.
TOOL_SECTION_MAX = 1000
# The longest tool description the agents' model API accepts. OpenAI and Azure OpenAI refuse the
# whole request when one tool's description is longer, so it is checked on publish, on the text
# the agent gets: the description with its sections.
# https://learn.microsoft.com/azure/foundry/openai/how-to/function-calling
AGENT_DESCRIPTION_MAX = 1024

# What a tool does to the world. It cannot be told from the HTTP method (a search is often a
# POST), so the author says it.
#   READ     only reads; nothing changes anywhere
#   PREPARE  creates or changes something that has no effect outside until a person acts on it
#            (a draft, a proposal)
#   ACT      has an effect outside the conversation (sends, submits, books, deletes)
ActionType = Literal["READ", "PREPARE", "ACT"]
ACTION_TYPES: tuple[ActionType, ...] = ("READ", "PREPARE", "ACT")  # lowest to highest


class ToolAnnotations(Spec):
    """The MCP tool annotations, with their MCP names; any other key is an error. Hints that are
    not set are left out of the JSON."""

    model_config = ConfigDict(extra="forbid", serialize_by_alias=True)

    title: str | None = Field(default=None, exclude_if=unset)
    read_only_hint: StrictBool | None = Field(default=None, alias="readOnlyHint", exclude_if=unset)
    destructive_hint: StrictBool | None = Field(default=None, alias="destructiveHint", exclude_if=unset)
    idempotent_hint: StrictBool | None = Field(default=None, alias="idempotentHint", exclude_if=unset)
    open_world_hint: StrictBool | None = Field(default=None, alias="openWorldHint", exclude_if=unset)


# "{order_id}" in a tool's path: a plain argument name, as the MCP server fills them in.
PATH_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


class ServedTool(Spec):
    """A tool as the MCP server runs it, and as GET /published sends it: one call to a backend,
    or none: a tool without a backend only opens its app, which gets the tool's arguments. The
    agent sees it as `<group>_<name>`, with `description` exactly as written here.

    Made by ToolSpec.served(); never stored. It is the contract with the MCP server, which keeps
    a read-side copy (src/staat_mcp/catalog/specs.py) and refuses fields it does not know: a new
    field here needs the MCP server first."""

    name: CatalogName
    group: CatalogName
    description: str = Field(min_length=1)
    annotations: ToolAnnotations = ToolAnnotations()
    enabled: bool = True
    input_schema: dict[str, JsonValue] = Field(
        default={"type": "object", "properties": {}},
        description='JSON Schema of the arguments, with "type": "object".',
    )
    # The call. All three are left out of the JSON when unset, as a tool without a backend has
    # them; a tool with a backend needs a method and a path (checked on publish).
    backend: CatalogName | None = Field(
        default=None,
        exclude_if=unset,
        description="The backend it calls. None: the tool calls nothing and only opens its app "
        "(`app`, then required), which gets the tool's arguments.",
    )
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] | None = Field(
        default=None, exclude_if=unset, description="Needed with a backend."
    )
    path: str | None = Field(
        default=None,
        exclude_if=unset,
        description="Starts with /, relative to the backend's base_url; may hold {argument}s. Needed "
        "with a backend.",
    )
    mode: Literal["rest", "sse"] = "rest"
    sse: SseSpec | None = Field(default=None, description="Only with mode sse.")
    query: dict[str, JsonValue] | None = Field(
        default=None,
        description='Template: "${args.x}" is the argument x, keeping its type; "${context.x}" is the '
        "context variable x (catalog.context), filled in by the MCP server from the user's token.",
    )
    body: JsonValue = Field(default=None, description="Template, as query.")
    headers: dict[str, str] | None = Field(default=None, description="Template, as query.")
    select: str | None = Field(default=None, description="JMESPath expression applied to the response.")
    errors: list[ErrorRule] = []
    # Left out of the JSON when unset, so the tools saved before apps existed keep their JSON (and
    # their state), and a tool without an app is served as before.
    app: CatalogName | None = Field(
        default=None,
        exclude_if=unset,
        description="The app (AppSpec) a host shows the result in; it must be published. None: text "
        "only. Required for a tool without a backend.",
    )

    @field_validator("input_schema")
    @classmethod
    def object_schema(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        if value.get("type") != "object":
            raise ValueError('must have "type": "object"')
        return value

    @field_validator("path")
    @classmethod
    def path_with_plain_placeholders(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if not value.startswith("/"):
            raise ValueError("must start with /")
        rest = PATH_PLACEHOLDER.sub("", value)
        if "{" in rest or "}" in rest:
            raise ValueError("placeholders must be {name}, a plain argument name")
        return value

    @model_validator(mode="after")
    def short_tool_name(self) -> Self:
        if len(self.tool_name) > TOOL_NAME_MAX:
            raise ValueError(f"group_name must be at most {TOOL_NAME_MAX} characters")
        return self

    @property
    def tool_name(self) -> str:
        """The name the agent sees, and the tool's name in the catalog."""
        return f"{self.group}_{self.name}"


# A section of the description: free text, one case per line.
SectionText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=TOOL_SECTION_MAX)]


class ToolSpec(ServedTool):
    """One tool as its author writes it, and as it is stored (draft and published): the call to
    the backend, the description in its parts, and how the tool is classified.

    The fields added here are left out of the JSON when empty, so a tool saved before a field
    existed does not show as "changed" when its draft is saved again (the state compares the
    draft's JSON with the published JSON)."""

    description: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=TOOL_DESCRIPTION_MAX)
    ] = Field(description="What the tool does, in a sentence or two. The sections say the rest.")
    use_when: SectionText = Field(
        default="",
        exclude_if=empty,
        description="When the agent should use this tool, one case per line: "
        '"The user asks for a client\'s retention pack."',
    )
    not_for: SectionText = Field(
        default="",
        exclude_if=empty,
        description="When the agent must not use this tool, one case per line, with the tool to use "
        'instead: "Looking up clients: use insights_get instead."',
    )
    prerequisites: SectionText = Field(
        default="",
        exclude_if=empty,
        description="What must be true or known before the call, one per line: "
        '"A client_id from contacts_search."',
    )
    output: SectionText = Field(
        default="", exclude_if=empty, description="What the tool returns, as the agent gets it."
    )
    sensitivity: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] = Field(
        default="",
        exclude_if=empty,
        description="The data classification of what the tool returns: one of "
        "catalog.sensitivity_levels (checked on publish). For people, the register and the "
        "agents' prompt; it is not sent with the tool.",
    )
    action_type: ActionType | None = Field(
        default=None,
        exclude_if=unset,
        description="READ: only reads. PREPARE: makes something that has no effect until a person "
        "acts on it. ACT: has an effect outside the conversation. Needed to publish; it decides "
        "the readOnlyHint the agent gets.",
    )

    @model_validator(mode="after")
    def not_too_large(self) -> Self:
        check_spec_size(self, "tool")
        return self

    def served(self) -> ServedTool:
        """The tool as the MCP server gets it.

        The description is the description, then each section that is filled: a blank line, the
        section's heading (DESCRIPTION_SECTIONS) and the text as written. When the tool has an
        action type, that decides `readOnlyHint`: true for READ, false otherwise. The fields that
        are only for authors and the register (the sections, sensitivity, action_type) are not
        part of it."""
        description = self.description
        for field, heading in DESCRIPTION_SECTIONS:
            if text := getattr(self, field):
                description += f"\n\n{heading}\n{text}"
        annotations = self.annotations
        if self.action_type is not None:
            annotations = annotations.model_copy(update={"read_only_hint": self.action_type == "READ"})
        values = {name: getattr(self, name) for name in ServedTool.model_fields}
        return ServedTool.model_validate(values | {"description": description, "annotations": annotations})


# ---- An app: a page an MCP host shows a tool's result in (MCP Apps) -----------------------------
#
# The page is built and hosted by agent-workspace-ui (apps/staat-mcp-apps); the record says where
# it is. The MCP server serves it as the resource ui://staat/<name>, fetching the HTML from
# html_url, and gives each tool whose `app` names it `_meta.ui.resourceUri`. A tool without a
# backend only opens its app; the page then gets its data by calling the tools its app lists
# (`tools`) through the host.

APP_TITLE_MAX = 100
APP_DESCRIPTION_MAX = 1024
APP_TOOLS_MAX = 20
AppDisplay = Literal["inline", "drawer"]


def inline(value: str) -> bool:
    """For Field(exclude_if=...): leaves an app's display out of the JSON while it is the default."""
    return value == "inline"


class AppSpec(Spec):
    """One app, as stored (draft and published) and as GET /published sends it."""

    name: CatalogName
    title: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=APP_TITLE_MAX)
    ] = Field(description="What a host shows as the app's name.")
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=APP_DESCRIPTION_MAX)] = ""
    html_url: Annotated[str, AfterValidator(absolute_http_url)] = Field(
        description="The page's HTML, e.g. https://<apps host>/hello/index.html. Its host must be in "
        "catalog.allowed_hosts, if set. Its scripts, styles and fonts may come from its own origin."
    )
    enabled: bool = True
    # Left out of the JSON while it is the default, so an app saved before the field existed keeps
    # its JSON (and its state), and the MCP server gets it only when it says something.
    display: AppDisplay = Field(
        default="inline",
        exclude_if=inline,
        description="Where a chat shows the app at first: inline, in the conversation where the tool "
        "was called, or drawer, in the panel beside it. The user can move it either way.",
    )
    # Left out of the JSON while empty, for the same reason as display.
    tools: list[CatalogName] = Field(
        default=[],
        max_length=APP_TOOLS_MAX,
        exclude_if=none_listed,
        description="The tools (as the agent names them, <group>_<name>) the app's page may call "
        "through the chat, as the user. They must be published. The page may also call the tools "
        "that open the app, without listing them.",
    )


class Problem(ApiModel):
    """One thing publishing would refuse."""

    field: str = Field(description="The field of the spec; empty when it is about the whole spec.")
    message: str


class ToolCheck(ApiModel):
    """A tool draft as the API sees it: what the MCP server would get, and what publishing would
    refuse. The web app shows this instead of working either out itself."""

    served: ServedTool = Field(description="The tool as the MCP server runs it and the agent sees it.")
    description_length: int = Field(description="Characters of served.description.")
    description_limit: int = Field(description="The most the agents' model accepts for a tool.")
    problems: list[Problem]


class ContextVariableOption(ApiModel):
    name: str
    description: str


class CatalogOptions(ApiModel):
    """The choices of a tool's classification fields, and the context variables a tool's templates
    may use, for the web app's editor."""

    action_types: list[ActionType] = Field(description="Lowest to highest.")
    sensitivity_levels: list[str] = Field(description="catalog.sensitivity_levels, lowest to highest.")
    description_limit: int = Field(description="The most the agents' model accepts for a tool.")
    context_variables: list[ContextVariableOption] = Field(
        description='catalog.context: what "${context.<name>}" may name.'
    )


class ToolNames(ApiModel):
    tools: list[str] = Field(max_length=100, description="Tool names as the agent sees them.")


class Classification(ApiModel):
    """How a set of tools is classified together, such as the tools of a skill: the highest
    action type and the highest sensitivity among them."""

    action_type: ActionType | None = Field(description="Null when no tool says.")
    sensitivity: str | None = Field(description="Null when no tool says.")
    unknown: list[str] = Field(
        description="The tools that are not published in the catalog, or have no action type: "
        "the classification may be higher than shown."
    )


class CatalogEntry(ApiModel):
    """A backend, tool or app as the admins see it: the draft and what is published."""

    name: str
    draft: dict[str, Any]
    published: dict[str, Any] | None
    state: Literal["draft", "published", "changed"] = Field(
        description="draft: not published; published: the draft is published; changed: the draft differs."
    )
    updated_by: str = Field(description="Entra object id of the admin who saved the draft.")
    updated_by_name: str = Field(description="Their display name then; empty when the token had none.")
    updated_at: datetime
    published_by: str | None = Field(description="Entra object id of the admin who published it.")
    published_by_name: str | None = Field(description="Their display name then.")
    published_at: datetime | None
    agent_description: str | None = Field(
        default=None,
        description="A tool's description as the agent reads it (ServedTool.description): of what is "
        "published, else of the draft. Null for a backend or app, and for a tool whose stored spec no "
        "longer fits the model.",
    )


class CatalogEntryList(ApiModel):
    items: list[CatalogEntry]


class CatalogRevisionOut(ApiModel):
    version: int
    spec: dict[str, Any]
    published_by: str = Field(description="Entra object id of the admin who published it.")
    published_by_name: str = Field(description="Their display name then; empty when the token had none.")
    published_at: datetime


class CatalogAccess(ApiModel):
    """What the signed-in user may do in the catalog; the web app shows the edit controls by it."""

    can_edit: bool
    reason: str | None = Field(description="Why not, when can_edit is false (the 403 text of an edit).")


class CatalogRevisionList(ApiModel):
    items: list[CatalogRevisionOut] = Field(description="Newest first.")


# ---- Import from OpenAPI (app/catalog_openapi.py): nothing is stored --------------------------


class OpenApiSpecIn(ApiModel):
    spec: str = Field(description="An OpenAPI 3.0 or 3.1 document, as JSON or YAML text (at most 5 MB).")


class OpenApiToolIn(OpenApiSpecIn):
    operation: str = Field(description='The endpoint, as `id` from /openapi/operations: "GET /orders/{id}".')
    backend: CatalogName = Field(description="The backend the tool names. It need not exist yet.")


class OpenApiOperation(ApiModel):
    """One endpoint of the spec."""

    id: str = Field(description='"<METHOD> <path>", e.g. "GET /orders/{id}".')
    method: str
    path: str
    operation_id: str | None
    summary: str | None
    tags: list[str]
    deprecated: bool
    tool_name: str = Field(description="`<group>_<name>` the tool would get.")
    unsupported: str | None = Field(description="Why it cannot become a tool; null when it can.")


class OpenApiOperationList(ApiModel):
    title: str
    version: str
    server: str | None = Field(description="The spec's first server URL, its variables filled in.")
    security: list[str] = Field(
        description="Hints for the backend's sign-in, from the spec's security schemes."
    )
    suggested_backend: str = Field(description="A backend name made from the title.")
    operations: list[OpenApiOperation]


class OpenApiTool(ApiModel):
    tool: ToolSpec = Field(description="Ready to save with PUT /api/catalog/tools/{group}_{name}.")
    warnings: list[str] = Field(description="What to check before publishing.")


class ContextVariableSpec(Spec):
    """A context variable as the MCP server gets it: "${context.<name>}" is the first of `claims`
    that the user's token for the MCP server carries."""

    name: str
    description: str
    claims: list[str]


class PublishedCatalog(BaseModel):
    """What the MCP server fetches: every published and enabled backend, tool and app, and the
    context variables (catalog.context) the tools' templates may use."""

    version: str = Field(description="Changes whenever the content changes; also the ETag.")
    backends: list[BackendSpec]
    tools: list[ServedTool]
    apps: list[AppSpec]
    context: list[ContextVariableSpec]


# ---- Skills ---------------------------------------------------------------------------------
#
# SkillSpec is the contract with the agents: GET /api/skills/{name}/revisions/{version} sends one
# as `bundle`. Like the catalog specs its JSON names are snake_case. tests/data/skills.example.json
# shows the two answers the agent reads; the agent's tests can read the same file.
#
# SkillSpec checks shape and sizes only, so a half-written skill can be saved as a draft. What
# publishing needs beyond that is checked in app/api/routes/skills.py.

# Lowercase letters and digits, with single hyphens between them: "client-insights".
SKILL_NAME_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"
# Paths under /api/skills that are not skills, so no skill may be called that.
RESERVED_SKILL_NAMES = ("published", "agents", "deleted")
SKILL_DESCRIPTION_MAX = 1024  # characters
SKILL_TEXT_MAX = 100_000  # characters, of the instructions and of each file
SKILL_FILES_MAX = 20
SKILL_TOOLS_MAX = 20
AGENT_DEFAULTS_MAX = 50  # skill names per agent


def not_reserved(name: str) -> str:
    """Refuses a skill name that is a path of this API (RESERVED_SKILL_NAMES)."""
    if name in RESERVED_SKILL_NAMES:
        raise ValueError(f"{name!r} cannot be a skill's name: it is a path of this API")
    return name


SkillName = Annotated[
    str, StringConstraints(pattern=SKILL_NAME_PATTERN, max_length=64), AfterValidator(not_reserved)
]


def relative_file_path(path: str) -> str:
    """A supporting file's path, such as "references/api.md": relative, with "/" between its
    parts, and no empty, "." or ".." part, so it cannot point outside the skill's folder."""
    if path == "SKILL.md":
        raise ValueError("SKILL.md is the skill itself: put its text in instructions")
    if path.startswith("/") or "\\" in path:
        raise ValueError("must be a relative path with / between its parts")
    for part in path.split("/"):
        if part in ("", ".", ".."):
            raise ValueError('must not have an empty, "." or ".." part')
    return path


SkillFilePath = Annotated[
    str, StringConstraints(min_length=1, max_length=200), AfterValidator(relative_file_path)
]
SkillText = Annotated[str, StringConstraints(max_length=SKILL_TEXT_MAX)]

# A tool as the agent sees it: a catalog tool's `<group>_<name>` ("contacts_search"), or one of
# the MCP server's own tools. Letters, digits, "_" and "-": what model APIs accept as tool names.
ToolName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]+$", max_length=TOOL_NAME_MAX)]


class SkillSpec(Spec):
    """One skill, as the agent loads it. A draft and a published revision both have this shape."""

    name: SkillName = Field(description='Lowercase letters, digits and single hyphens: "client-insights".')
    description: str = Field(
        default="",
        max_length=SKILL_DESCRIPTION_MAX,
        description="When to use the skill. The agent always sees it, to decide when to load the "
        "skill. Needed to publish.",
    )
    instructions: SkillText = Field(
        default="", description="The SKILL.md body, in markdown. Needed to publish."
    )
    files: dict[SkillFilePath, SkillText] = Field(
        default={},
        max_length=SKILL_FILES_MAX,
        description='Supporting text files, path -> text: {"references/api.md": "..."}.',
    )
    tools: list[ToolName] = Field(
        default=[],
        max_length=SKILL_TOOLS_MAX,
        description='The tools the skill uses, as the agent sees them: ["contacts_search"]. Not '
        "checked against the tool catalog: a tool may also be one of the MCP server's own.",
    )

    @field_validator("tools")
    @classmethod
    def each_tool_once(cls, tools: list[str]) -> list[str]:
        """A tool listed twice is a mistake, so it is refused, not silently dropped."""
        seen = set()
        for tool in tools:
            if tool in seen:
                raise ValueError(f"lists the tool {tool} twice")
            seen.add(tool)
        return tools


SkillState = Literal["draft", "published", "changed"]


class SkillSummary(ApiModel):
    """A skill in the list: without its instructions and files."""

    name: str
    description: str = Field(description="The draft's description.")
    tools: list[str] = Field(description="The draft's tools: which skills use a tool.")
    state: SkillState = Field(
        description="draft: not published; published: the draft is published; changed: the draft differs."
    )
    published_revision: int | None = Field(description="The revision agents get; null when not published.")
    updated_by: str = Field(description="Entra object id of the admin who saved the draft.")
    updated_by_name: str = Field(description="Their display name then; empty when the token had none.")
    updated_at: datetime
    published_by: str | None = Field(description="Entra object id of the admin who published it.")
    published_by_name: str | None = Field(description="Their display name then.")
    published_at: datetime | None


class SkillSummaryList(ApiModel):
    items: list[SkillSummary] = Field(description="By name.")


class SkillEntry(SkillSummary):
    """A skill as the admins see it: the summary, the draft and what agents get."""

    draft: dict[str, Any] = Field(description="A SkillSpec.")
    published: dict[str, Any] | None = Field(
        description="The SkillSpec of the published revision; null when not published."
    )


class SkillRevisionInfo(ApiModel):
    """A revision in the history: who published it, and when."""

    version: int
    published_by: str = Field(description="Entra object id of the admin who published it.")
    published_by_name: str = Field(description="Their display name then; empty when the token had none.")
    published_at: datetime


class SkillRevisionList(ApiModel):
    items: list[SkillRevisionInfo] = Field(description="Newest first.")


class DeletedSkill(ApiModel):
    """A deleted skill that was published once: restoring one of its revisions brings it back."""

    name: str
    description: str = Field(description="Of its newest revision.")
    last_revision: int = Field(description="Its newest revision.")
    published_by_name: str = Field(description="Who published the newest revision.")
    published_at: datetime = Field(description="When the newest revision was published.")


class DeletedSkillList(ApiModel):
    items: list[DeletedSkill] = Field(description="By name.")


class SkillRevisionOut(SkillRevisionInfo):
    """One published revision, as the agent loads it. It never changes."""

    name: str
    bundle: SkillSpec


class AgentSkillDefaultsIn(ApiModel):
    skills: list[SkillName] = Field(
        max_length=AGENT_DEFAULTS_MAX,
        description="Skill names, in order. Each must be a skill; a name given twice is kept once.",
    )


class AgentSkillDefaultsOut(ApiModel):
    agent_id: str = Field(description="The id the agent sends as ?agentId= to GET /api/skills/published.")
    skills: list[str] = Field(description="Skill names, in order. Only the published ones are served.")
    updated_by: str
    updated_by_name: str
    updated_at: datetime


class AgentSkillDefaultsList(ApiModel):
    items: list[AgentSkillDefaultsOut] = Field(description="By agent id.")


class PublishedSkill(ApiModel):
    name: str
    description: str
    revision: int = Field(
        description="The published revision: fetch it from /api/skills/{name}/revisions/{revision}."
    )


class PublishedSkills(ApiModel):
    """What the agent polls: every published skill, and the agent's default skills."""

    version: str = Field(description="Changes whenever the content changes; also the ETag.")
    items: list[PublishedSkill] = Field(description="By name.")
    default_skills: list[str] = Field(
        description="The agent's default skills, in order; only published ones. Empty without agentId."
    )


# ---- The agents' prompt ---------------------------------------------------------------------
#
# The part of an agent's system prompt that is about its tools and skills is not written by
# hand: the API writes it from the published catalog and skills, through a template an admin
# edits (app/prompt_render.py). PromptSpec is that template, stored per agent with a draft and
# what is published, like a catalog record.

PROMPT_TEMPLATE_MAX = 20_000  # characters of a template
PROMPT_TEXT_MAX = 30_000  # characters of the text a template may produce
# The row for the agents that have no template of their own.
DEFAULT_PROMPT = "default"
# Paths under /api/prompts that are not agents, so no template may have these names.
RESERVED_PROMPT_NAMES = ("published", "preview")


class PromptSpec(Spec):
    """The prompt template of one agent."""

    name: str = Field(max_length=128, description='The agent\'s id, as it sends it as agentId; or "default".')
    template: str = Field(
        default="",
        max_length=PROMPT_TEMPLATE_MAX,
        description="A Jinja template. What it may use is in app/prompt_render.py; a name it "
        "misspells is an error on publish. Needed to publish.",
    )


class PromptList(ApiModel):
    items: list[CatalogEntry] = Field(description="The stored templates, by name.")
    builtin_template: str = Field(
        description="The template used while neither the agent nor `default` has a published one."
    )
    fields: dict[str, str] = Field(description="What a template may use: the name, and what it holds.")


class PromptPreviewIn(ApiModel):
    template: str = Field(max_length=PROMPT_TEMPLATE_MAX)
    agent_id: str = Field(max_length=128, description="The agent the text would be for.")
    skills: list[str] | None = Field(
        default=None, max_length=AGENT_DEFAULTS_MAX, description="Null: the agent's default skills."
    )


class PromptPreview(ApiModel):
    """A template rendered on the catalog and skills as they are published now."""

    text: str = Field(description="Empty when the template has a problem.")
    length: int
    limit: int = Field(description="The most characters a template may produce.")
    problems: list[Problem]


class PublishedPrompt(ApiModel):
    """What an agent fetches: the part of its system prompt about its tools and skills."""

    version: str = Field(description="Changes whenever the text changes; also the ETag.")
    agent_id: str
    template: str = Field(
        description='Whose template wrote it: the agent\'s id, "default", or "builtin" when neither '
        "has a published one."
    )
    text: str
