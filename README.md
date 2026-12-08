# Agent Workspace API

Our own API for the Agent Workspace web app: **people search** for the people picker,
**projects** (the user's groups of chats) and the **tool catalog** (the backends and tools that
the MCP server serves to agents). FastAPI, PostgreSQL, Microsoft Entra ID.

The agents are not here. The web app talks to two services:

```
browser ──(token for the agents)──▶ LangGraph Agent Server   chats, runs      (:2024 locally)
        └─(token for this API)────▶ agent-workspace-api      people, projects, (:8000) ──▶ PostgreSQL
                                                             tool catalog
staat-mcp (MCP server) ──(app-only token)──▶ GET /api/catalog/published
```

| Repo | What |
|---|---|
| `agent-workspace-ui` | React app (:5173) |
| `agent-workspace-api` | this service (:8000) |
| `agent-workspace-agents` | reference Agent Server for local development (:2024) |
| `staat-assist-mcp-poc` | the MCP server (`staat-mcp`): serves the published catalog's tools to agents |

## Run locally

Needs [uv](https://docs.astral.sh/uv/) and a PostgreSQL 13 or newer (your development server).

```bash
uv sync                  # creates .venv with the exact versions in uv.lock
cp .env.example .env     # and set DATABASE_PASSWORD in it
```

Fill in `config.yaml` (the Entra values) and `config.dev.yaml` (your database server), create
the tables once (see [Database tables](#database-tables)), then:

```bash
uv run fastapi dev       # http://localhost:8000, reloads on change
```

API docs: http://localhost:8000/docs ([Scalar](https://scalar.com)). To try a route, enter an
access token as the bearer token under **Authentication**; it is not stored in the browser.

## Configuration

| File | Holds | Committed |
|---|---|---|
| `config.yaml` | every setting, grouped in sections (`entra:`, `database:`, `catalog:`) | yes |
| `config.dev.yaml`, `config.prod.yaml` | only the values that differ in that environment | yes |
| `config.test.yaml` | the tests' settings (not deployed) | yes |
| `.env` | credentials, for local development | **no** |

- **Which environment:** the environment variable `APP_ENV`: `dev` (the default), `prod`, or
  `test` (set by the tests). The app reads `config.yaml`, then `config.<APP_ENV>.yaml` on top.
  The second file changes single keys: `database: {host: x}` changes only the host, and `name`,
  `user`, `port` stay as in `config.yaml`. A value of `APP_ENV` without its file stops the start.
- **Credentials** are never in a YAML file. They are environment variables: in `.env` locally,
  app settings in Azure. In the code: `credentials.database_password`, next to
  `settings.database.host` and the like.
- The app refuses to start while a setting is missing, empty or misspelt, and names it (for
  example `entra.tenant_id`). Settings come only from the YAML files: an environment variable
  such as `CORS_ORIGINS` is not read.

Every key is in `config.yaml`; there are no hidden defaults in the code.

| Setting | Meaning |
|---|---|
| `entra.tenant_id` | Directory (tenant) id |
| `entra.client_id` | Application (client) id of **this API's** app registration |
| `entra.api_audience` | List of audiences of **this API's** app registration, e.g. `["api://<client-id>", "<client-id>"]` |
| `entra.required_scope` | The scope every token must carry: the one the web app asks for (`api://<client_id>/access_as_user` → `access_as_user`) |
| `database.host`, `.port`, `.name`, `.user` | The PostgreSQL server |
| `database.ssl_mode` | `prefer`; `require` for Azure Database for PostgreSQL |
| `database.schema_name` | The schema with the app's tables (`staat`); the app's only search path |
| `catalog.allowed_hosts` | Optional. Empty (the default): a backend's `base_url` may name any host. Not empty: only these hosts, checked on publish |
| `catalog.admin_users` | GPNs of the people who may change, publish and delete catalog entries, **in quotes** (`['12345678', '012323']`): a GPN can start with 0, so an unquoted number stops the start |
| `catalog.sensitivity_levels` | The data classification labels a tool's `sensitivity` may name, **lowest first**, e.g. `[Public, Internal, Confidential]`. The order decides which of two labels is higher. Empty (the default): no tool can name one |
| `user_claims.gpn` | Name of the access token claim that holds the user's GPN (`user_gpn`); see [The tool catalog](#the-tool-catalog) |
| `cors_origins` | List of the web app's origins |
| `DATABASE_PASSWORD` | Credential: environment variable (or `.env`) only |
| `ENTRA_CLIENT_SECRET` | Credential, optional: only to [call another API for the user](#calling-another-api-for-the-user-on-behalf-of) |
| `files.retention_days`, `files.container` | How long a file made for a user is kept (30 days), and the blob container with its bytes (`generated-files`) |
| `AZURE_STORAGE_CONNECTION_STRING` | Credential, optional: the storage account with the files' bytes; without it only `/api/files` answers 503. See [PowerPoint decks](#powerpoint-decks) |

## Routes

Everything under `/api` needs `Authorization: Bearer <Entra access token>`. Errors are
`{"detail": "..."}`.
A body or parameter that does not fit (422) is `{"detail": [{"type", "loc", "msg"}]}`: what is
wrong and where. The input is not sent back, because a skill can be megabytes.

| Route | Does |
|---|---|
| `GET /api/people?q=&limit=` | `{items: [{id, displayName, email, jobTitle, department, officeLocation, phone}]}` |
| `GET /api/projects` | `{items: [{id, name, createdAt, updatedAt, threadIds}]}`: the caller's projects, by name |
| `POST /api/projects` `{name}` | 201 and the project. Name: 1 to 80 characters (422); the caller already has it, in any case: 409 |
| `PATCH /api/projects/{id}` `{name}` | Rename. 404 when it is not the caller's |
| `DELETE /api/projects/{id}` | 204. Its chats are not deleted; they just leave the project |
| `PUT /api/threads/{thread_id}/project` `{projectId}` | 204. Puts the chat in that project (and out of any other); `null` takes it out |
| `GET /api/catalog/access` | `{canEdit, reason}`: whether the caller may edit the catalog; `reason` (else `null`) is the 403 text an edit would get |
| `GET /api/catalog/options` | `{actionTypes, sensitivityLevels, descriptionLimit}`: the choices of a tool's classification fields, lowest first, and the most characters the agents' model accepts for a tool's description |
| `GET /api/catalog/backends`, `GET /api/catalog/tools` | `{items: [{name, draft, published, state, updatedBy, updatedByName, updatedAt, publishedBy, publishedByName, publishedAt, agentDescription}]}`, by name. `state`: `draft`, `published` or `changed`. `agentDescription`: a tool's description as the agent reads it (of what is published, else of the draft); `null` for a backend |
| `POST /api/catalog/tools/check` `ToolSpec` | A draft as the API sees it: `{served, descriptionLength, descriptionLimit, problems: [{field, message}]}`. `served` is the tool as the MCP server would get it; `problems` is everything publishing would refuse. Nothing is stored. A field that could not be saved: 422 |
| `POST /api/catalog/classification` `{tools}` | `{actionType, sensitivity, unknown}`: the highest action type and sensitivity among those tools (what is published, else the draft), for a skill that links them. `unknown`: the tools that are not in the catalog or do not say |
| `GET /api/catalog/register?format=yaml\|json` | [The register](#the-register): every tool and skill the agents get, in the governance template's shape. YAML by default |
| `GET /api/catalog/{kind}/{name}` | One entry (`kind`: `backends` or `tools`). 404 |
| `PUT /api/catalog/backends/{name}` `BackendSpec`, `PUT /api/catalog/tools/{name}` `ToolSpec` | **Admin.** Creates the entry or replaces its draft; the published spec stays. A tool's `name` here is `<group>_<name>`. The path and the spec must name the same; only single fields are checked (422) |
| `DELETE /api/catalog/{kind}/{name}` | **Admin.** 204; the revisions stay. A backend that a tool uses (draft or published): 409 |
| `POST /api/catalog/{kind}/{name}/publish` | **Admin.** Checks the draft; with no problems it becomes the published spec and a new revision. Otherwise 422 with every problem: `{detail: [{field, message}]}` |
| `POST /api/catalog/{kind}/{name}/unpublish` | **Admin.** The MCP server stops serving it; the draft stays. A backend that a published tool uses: 409 |
| `GET /api/catalog/{kind}/{name}/revisions` | `{items: [{version, spec, publishedBy, publishedByName, publishedAt}]}`, newest first |
| `POST /api/catalog/{kind}/{name}/revisions/{version}/restore` | **Admin.** That revision becomes the draft (also of a deleted entry); publish it to serve it |
| `POST /api/catalog/openapi/operations` `{spec}` | **Admin.** The endpoints of an OpenAPI 3 spec (JSON or YAML text, at most 5 MB): `{title, version, server, security, suggestedBackend, operations: [{id, method, path, operationId, summary, tags, deprecated, toolName, unsupported}]}`. Nothing is stored. A spec it cannot read: 422 with the reason |
| `POST /api/catalog/openapi/tool` `{spec, operation, backend}` | **Admin.** One endpoint (`operation`: its `id`, `GET /orders/{id}`) as `{tool: ToolSpec, warnings}`, naming `backend`, which need not exist yet. Nothing is stored; the web app saves it with `PUT /api/catalog/tools/{name}`. Unknown or unsupported endpoint: 422 |
| `GET /api/catalog/published` | Any valid token for this API: a user's, or the **MCP server's** app-only token. `{version, backends, tools}`: what is published and enabled (a tool only with its backend). A tool comes as a `ServedTool`: its description is the finished text the agent reads. `ETag`; 304 to a matching `If-None-Match` |
| `GET /api/skills` | `{items: [{name, description, tools, state, publishedRevision, updatedBy, updatedByName, updatedAt, publishedBy, publishedByName, publishedAt}]}`, by name; without instructions and files. `description` and `tools` are the draft's |
| `GET /api/skills/{name}` | One skill: the list's fields plus `draft` and `published` (both `SkillSpec`; `published` is `null` when not published). 404 |
| `PUT /api/skills/{name}` `SkillSpec` | **Admin.** Creates the skill or replaces its draft. The path and the spec must name the same; only shape and sizes are checked (422) |
| `DELETE /api/skills/{name}` | **Admin.** 204; the revisions stay |
| `POST /api/skills/{name}/publish` | **Admin.** Checks the draft; with no problems it becomes the next revision, which agents get. Otherwise 422: `{detail: [{field, message}]}` |
| `POST /api/skills/{name}/unpublish` | **Admin.** Agents stop getting it; the draft and the revisions stay |
| `GET /api/skills/{name}/revisions` | `{items: [{version, publishedBy, publishedByName, publishedAt}]}`, newest first (no bundles) |
| `POST /api/skills/{name}/revisions/{version}/restore` | **Admin.** That revision becomes the draft (also of a deleted skill) |
| `GET /api/skills/deleted` | `{items: [{name, description, lastRevision, publishedByName, publishedAt}]}`: deleted skills that were published once, to restore |
| `GET /api/skills/agents` | `{items: [{agentId, skills, updatedBy, updatedByName, updatedAt}]}`: every agent's default skills |
| `PUT /api/skills/agents/{agent_id}` `{skills}` | **Admin.** Sets the agent's default skills, in order. A name that is not a skill: 422 |
| `DELETE /api/skills/agents/{agent_id}` | **Admin.** 204: the agent has no defaults |
| `GET /api/skills/published?agentId=` | Any valid token for this API, also an **agent's** app-only token. `{version, items: [{name, description, revision}], defaultSkills}`. `ETag`; 304 to a matching `If-None-Match` |
| `GET /api/skills/{name}/revisions/{version}` | Any valid token for this API. `{name, version, bundle: SkillSpec, publishedBy, publishedByName, publishedAt}`: one revision, as the agent loads it. 404 |
| `GET /api/prompts` | `{items, builtinTemplate, fields}`: the stored [prompt templates](#the-agents-prompt) (entries as in the catalog), the built-in template, and what a template may use |
| `GET /api/prompts/{name}` | One template's entry; `name` is an agent's id, or `default`. 404 |
| `PUT /api/prompts/{name}` `{name, template}` | **Admin.** Creates the template or replaces its draft; what is published stays |
| `DELETE /api/prompts/{name}` | **Admin.** 204; the revisions stay |
| `POST /api/prompts/{name}/publish` | **Admin.** Checks that the draft renders; then it writes the agent's prompt, and a revision is added. Otherwise 422: `{detail: [{field, message}]}` |
| `POST /api/prompts/{name}/unpublish` | **Admin.** The agent falls back to `default`, or the built-in template; the draft stays |
| `GET /api/prompts/{name}/revisions`, `POST /api/prompts/{name}/revisions/{version}/restore` | As for the catalog; restore is **Admin** |
| `POST /api/prompts/preview` `{template, agentId, skills}` | **Admin.** `{text, length, limit, problems}`: the template rendered on what is published now. Nothing is stored |
| `GET /api/prompts/published?agentId=&skills=` | Any valid token for this API, also an **agent's** app-only token. `{version, agentId, template, text}`: the part of the agent's system prompt about its tools and skills, written now. `skills`: the conversation's skills (`a,b`; empty for none); without it the agent's defaults. `ETag`; 304 to a matching `If-None-Match` |
| `POST /api/files/presentations` | A deck spec (`app/presentation.py`): title, subtitle, `fileName` and the slides. Makes a PowerPoint deck on the template and keeps it for the caller for `files.retention_days`; answers 201 `{file, warnings, ui}`, where `ui` is the web app's file card. 422 says what in the spec to change. The catalog tool `documents_create_presentation` calls it as the user (on-behalf-of); see [PowerPoint decks](#powerpoint-decks) |
| `POST /api/files/workbooks` | A workbook spec (`app/workbook.py`): title, `fileName` and the sheets, each with typed columns and rows. Makes an Excel workbook and keeps it for the caller, as above. The catalog tool `documents_create_workbook` calls it; see [Excel workbooks](#excel-workbooks) |
| `GET /api/files/{id}` | The caller's file, as a download (`Content-Disposition: attachment`, `Cache-Control: private, no-store`). 404 when it is someone else's, has expired or never existed |
| `GET /healthz` | The process is up (liveness probe, no sign-in) |
| `GET /readyz` | The database answers, else 503 (readiness probe, no sign-in) |
| `GET /docs`, `GET /openapi.json` | API docs (Scalar) and the OpenAPI description they show (no sign-in) |

People search is a fake directory (`app/directory.py`); replace it with Microsoft Graph.
**Admin** routes need a GPN in `catalog.admin_users`, else 403 (see [The tool catalog](#the-tool-catalog)).

## How it is built

```
app/main.py              the app: CORS, the 503 handler, the routers, the API docs
app/core/config.py       settings (YAML files) and credentials (environment), read once
app/core/db.py           the database engine, and one session per request
app/core/security.py     reads and checks Entra access tokens
app/api/deps.py          what routes ask for: SessionDep, CurrentUserDep, CatalogAdminDep, get_catalog_reader
app/api/helpers.py       error answers (404, 422 with problems) and the version and ETag of a polled feed
app/api/routes/          health.py, people.py, projects.py, catalog.py, skills.py, prompts.py, files.py
app/models.py            the tables' columns (SQLAlchemy)
app/schemas.py           request and response bodies (Pydantic, camelCase JSON), the catalog specs, SkillSpec
app/catalog_openapi.py   import from OpenAPI: one endpoint of a spec as a catalog tool
app/register.py          the register: published tools and skills in the governance template's shape
app/prompt_render.py     the agents' prompt: a template rendered on the published tools and skills
app/prompt_default.j2    the built-in prompt template
app/directory.py         the fake people directory
app/presentation.py      the deck spec and the PowerPoint builder (python-pptx)
app/workbook.py          the workbook spec and the Excel builder (XlsxWriter)
app/templates/presentation.pptx   the corporate PowerPoint template (optional, see PowerPoint decks)
sql/schema.sql           creates the tables
sql/seed_catalog_staat.sql   inserts the STAAT catalog records (contacts, insights, assistant); see its header
sql/seed_catalog_documents.sql   inserts the records for Office files (the backend workspace,
                         the tools documents_create_presentation and documents_create_workbook);
                         see its header
config.yaml, config.<env>.yaml   settings, no passwords
scripts/                 build_zip.py builds the zip for Azure App Service, deploy_azure.py
                         deploys it; startup.sh starts it there
tests/                   tests/data/catalog.example.json: the catalog contract, shared with the MCP server;
                         tests/data/skills.example.json: the skills contract, for the agent's tests
```

- **Sign-in.** A token must be signed by the tenant, not expired, issued for this API
  (`entra.api_audience`), carry the user's object id (`oid`) and this API's scope
  (`entra.required_scope`), so a service's app-only token is refused. The exceptions are
  `GET /api/catalog/published`, which the MCP server calls with its app-only token (see
  [The tool catalog](#the-tool-catalog)), and the routes the agents call: the two for skills
  (see [Skills](#skills)) and `GET /api/prompts/published` (see
  [The agents' prompt](#the-agents-prompt)). A token for the Agent Server is
  refused, so this API needs its own app registration (or its own scope) and the web app asks for
  a token per service. There is no switch to turn the check off; tests replace the dependency.
- **Whose data.** Every project row has an `owner`, the caller's `oid`, and every statement
  filters on it. Chats are referenced by thread id only; the Agent Server decides who may read
  a chat.
- **Database.** PostgreSQL through SQLAlchemy 2 (async) and psycopg 3. Routes run statements
  (`select`, `update`, `delete`, upsert) and commit themselves. When the database cannot be
  reached, project routes and `/readyz` answer 503 and the rest keeps working.
- **Tables.** `sql/schema.sql` creates them, with their constraints and indexes; the app never
  creates or changes a table, so its database user only needs to read and write rows.
  `app/models.py` names the columns for the queries and must match the SQL file.
  SQLModel (one class for a table and its JSON) was tried and left out: the type checker then
  needs a `col(...)` around almost every column in the update and delete statements.
- **`async def` or `def`.** The routes are `async def` and use the async database session: while
  one waits for PostgreSQL, the same process serves other requests. The token check is a plain
  `def` on purpose: it sometimes fetches Microsoft's signing keys over HTTP, a blocking call, and
  FastAPI runs a plain `def` on a worker thread, so the server keeps answering meanwhile. The
  rule for new code: inside `async def`, only `await` async libraries (the session, `httpx`);
  anything blocking goes in a plain `def`. Ruff's `ASYNC` rules catch the common mistakes.

## Library choices

| Area | Library | Why (and the usual alternative) |
|---|---|---|
| Web framework | FastAPI | The standard for typed async APIs in Python |
| Validation, settings | Pydantic 2, pydantic-settings (YAML) | FastAPI's own; no separate config library (Dynaconf, Hydra) needed |
| Database | SQLAlchemy 2 (async) + psycopg 3 | The standard toolkit; psycopg 3 is one driver for sync and async code. SQLModel was tried and left out: the type checker then needs `col(...)` around most columns |
| Incoming tokens | PyJWT + FastAPI's `HTTPBearer` | Microsoft's guidance for Python web APIs is to validate the token in the API; PyJWT is what FastAPI's docs use (python-jose is unmaintained) |
| Tokens for other APIs | MSAL Python (`msal`) | Microsoft's official library for the on-behalf-of flow |
| Import from OpenAPI | FastMCP's OpenAPI parser (`fastmcp`), PyYAML | The parser behind `FastMCP.from_openapi`, which the MCP server already uses (same pin): it resolves `$ref`s and flattens parameters and body into one argument schema. There is no lean library for that part; validators (openapi-spec-validator) and models (openapi-pydantic) would leave it to our own code |
| PowerPoint decks | python-pptx | The reference library for writing .pptx in Python: layouts, placeholders, native tables and charts |
| Excel workbooks | XlsxWriter | Writes new .xlsx files with tables, number formats and formulas, and nothing else (it cannot read one), which is all we need. python-pptx needs it too, for its charts' data |
| File storage | azure-storage-blob (async, with aiohttp) | Microsoft's client library for Blob Storage; its async client fits the async routes |
| Catalog checks | jmespath, jsonschema | The reference Python libraries for JMESPath and JSON Schema; only used to check a tool before it is published |
| API docs | scalar-fastapi | Scalar's own package; the page script's version is pinned |
| Tooling | uv, Ruff, ty, pytest | uv, Ruff and pytest are the current standards. ty (from Astral, like uv and Ruff) is chosen for speed; it is beta, so `uv.lock` pins it |
| Test database | pixeltable-pgserver | A real PostgreSQL without Docker or a system install (testcontainers needs Docker, pytest-postgresql an installed PostgreSQL) |

## PowerPoint decks

An agent makes a deck with the catalog tool `documents_create_presentation`
(`sql/seed_catalog_documents.sql`), which the MCP server serves like any catalog tool: it sends the
agent's arguments to `POST /api/files/presentations` as the user. This API builds the .pptx and
keeps it, and the web app shows its file card and downloads it with the user's own token
(`GET /api/files/{id}`). The file never goes through the agent or the MCP server.

- **The agent writes, the template formats.** The agent writes what the slides say: each slide
  is a layout (`section`, `bullets`, `two_column`, `table`, `chart`, `closing`) with its
  content. `app/presentation.py` fills the template's layouts in, so the agent never sets a
  font, a colour or a position. Tables and charts are native, so they stay editable.
- **Too much is split, not shrunk.** More than 6 bullets (or about 600 characters of them) or
  12 table rows continue on a "(cont.)" slide, and `warnings` says so for the agent to tell the
  user. PowerPoint shrinks text to fit only once someone edits it, so the split is what keeps a
  slide readable. A two-column side holds at most 6 bullets.
- **The template.** `app/templates/presentation.pptx` is a neutral default: 16:9, a navy and
  blue theme whose chart colours were checked for colour-blind readers, Segoe UI, a dark title
  slide, coloured section slides, slide numbers and a fade between slides. Replace it with the
  corporate master (or change it in PowerPoint's Slide Master view): its sample slides are
  dropped, and its layouts must keep PowerPoint's default names: Title Slide, Section Header,
  Title and Content, and Comparison (or Two Content).
- **Charts and tables follow the theme.** Charts take the theme's colours, one per series, and
  show their values on the marks instead of an axis (unless there are too many); a pie names
  each slice with its share. Tables use the theme's table style, with larger text when they
  have few rows.
- **Two schemas, one test.** The record's `input_schema` is what the agent fills in: every field
  required, the optional ones null, and no string length limits, as OpenAI's strict function
  calling needs. The API's models add the limits an API needs. `tests/test_seed_catalog.py`
  checks that `tests/data/presentation.example.json`, valid for the record, is accepted here.
  Change both together.
- **Where the files are.** The table `generated_files` keeps each file's owner, name and expiry;
  Azure Blob Storage keeps its bytes, in the container `files.container`, as a blob named after
  the file's id (`app/core/storage.py`, Microsoft's `azure-storage-blob` with its async client).
  Only this API touches the container: the web app downloads through `GET /api/files/{id}`,
  which checks the owner first, so the container stays private. A storage error answers 503 and
  keeps nothing: the blob is stored before the row is committed.
- **The storage account.** Set `AZURE_STORAGE_CONNECTION_STRING` (`.env` locally, an app setting in
  Azure) and create the container once:
  `az storage container create --name generated-files --connection-string "<connection string>"`.
  Add a lifecycle management rule that deletes blobs a day after `files.retention_days`
  (31 days): the API deletes a user's expired blobs when it makes their next file, and the rule
  catches the rest. Locally, the [Azurite](https://learn.microsoft.com/azure/storage/common/storage-use-azurite)
  emulator with `UseDevelopmentStorage=true` works the same. A connection string holds the
  account key: if the account refuses key access (a common policy), the API needs its managed
  identity with the role Storage Blob Data Contributor instead, which Microsoft recommends.
- **Setup.** Run `sql/seed_catalog_documents.sql` (after `sql/schema.sql`). In its backend
  `workspace`, set `base_url` to this API and the scope to its client id, then give the MCP
  server's app registration the delegated permission `access_as_user` on this API, with admin
  consent. The skill that tells the agent how to write a good deck is in agent-workspace-ui
  (`docs/skills/office-presentations/`).

## Excel workbooks

The catalog tool `documents_create_workbook` (same seed file) sends the agent's arguments to
`POST /api/files/workbooks`; the rest is as for decks: this API builds the .xlsx, keeps it in
Blob Storage and the web app downloads it from the file card.

- **The agent writes the data, the builder formats it.** Each column has a type (`text`,
  `integer`, `number`, `percent`, `date`). `app/workbook.py` makes each sheet an Excel table
  (filter buttons, banded rows) with its header row in view, gives each column its number
  format (dates in the reader's regional format) and a width by its content, and can add a
  totals row that sums the number columns with formulas.
- **No formula from the agent, ever.** Every value is written as what its column says it is:
  text that starts with `=` stays text, so text from a conversation cannot run in Excel.
- **Checked, not guessed.** A value that does not fit its column ("1,250" in a number column, a
  date not written as YYYY-MM-DD) is a 422 that names the row and column, for the agent to fix.
  Sheet names Excel refuses are changed, with a warning.
- **Limits.** 10 sheets, 30 columns, 500 rows a sheet: what an agent can write in one call. For
  more, the data belongs in a download from the system that has it.
- **Two schemas, one test**, as for decks: `tests/data/workbook.example.json`.

## The tool catalog

The MCP server (`staat-mcp`) serves two kinds of tools to agents: its own, written in Python,
and the **catalog** tools, which are data stored here. A catalog tool is one call to a
backend (`GET /orders/{order_id}`, or a POST whose answer streams back as Server-Sent Events).
This API stores, checks, publishes and keeps the history of backends and tools; it never runs
a tool. The MCP server fetches `GET /api/catalog/published` every few seconds and serves what
it gets, without a restart.

| Table | Holds |
|---|---|
| `catalog_backends` | One row per backend: `name`, `draft`, `published` (NULL: not published), `updated_by`, `updated_by_name`, `updated_at`, `published_by`, `published_by_name`, `published_at` |
| `catalog_tools` | The same per tool; `name` is `<group>_<name>`, the name the agent sees |
| `catalog_revisions` | Every published spec: `kind` (`backend`, `tool`), `name`, `version` (1, 2, ...), `spec`, `published_by`, `published_by_name`, `published_at` |

`draft` and `published` hold the whole spec as JSON, so a new spec field needs no table change.
`updated_by` and `published_by` are the admin's Entra object id; `updated_by_name` and
`published_by_name` their display name at that time (the token's `name` claim, empty when it
has none), for the web app to show.

**The specs** are `BackendSpec` and `ToolSpec` in `app/schemas.py`, and in the API docs
(`/docs`). Unlike the rest of this API their JSON names are snake_case, as in the MCP server's
`config.yaml`. A spec is stored with every default filled in.

- Backend: `base_url`, `auth` (`obo`, `app`, `passthrough`, `api_key`, `none`), `scopes`,
  `api_key_ref` (the **name** of a secret the MCP server holds; no secret is ever stored here),
  `headers`, timeouts, `endpoints` (for the MCP server's Python tools), `probe_path`, `enabled`.
- Tool: `name`, `group`, `description`, `annotations`, `enabled`, `input_schema` (JSON Schema),
  `backend`, `method`, `path` (with `{argument}`s), `mode` (`rest`, `sse`) and `sse`,
  `query`/`body`/`headers` templates (`"${args.x}"` is the argument x), `select` (JMESPath),
  `errors` (`{status, contains, message}`). And the fields only its author and the register
  need: the sections `use_when`, `not_for`, `prerequisites` and `output`, and the
  classification `sensitivity` and `action_type`. Each is left out of the stored JSON when empty.

**What is stored and what is served.** A `ToolSpec` is what an author writes and what is stored.
The MCP server gets a `ServedTool`, which `ToolSpec.served()` makes from it:

| | `ToolSpec` (stored) | `ServedTool` (`GET /published`) |
|---|---|---|
| `description` | What the tool does | The finished text the agent reads: the description, then each section that is filled |
| `use_when`, `not_for`, `prerequisites`, `output` | Free text, one case per line, at most 1,000 characters each | Not there: they are in `description` |
| `sensitivity`, `action_type` | The classification | Not there |
| `annotations.readOnlyHint` | As written | Decided by `action_type`, when the tool has one: `true` for READ, `false` otherwise |
| everything else | The call to the backend | The same |

`served()` is the only place the description is put together. The MCP server lists the tool
with the text it gets, and the web app shows "What the agent sees" from
`POST /api/catalog/tools/check`; neither has a rule of its own. So a new section, or another
order, is a change here alone. `tests/data/catalog.example.json` shows a whole `/published`
answer with a REST and an SSE tool; the MCP server's tests read the same document, so the two
sides cannot drift apart unnoticed.

A model picks tools by their name, description and argument schema only; MCP has no field for
"when to use", "when not to use", "what is needed first" or "what comes back" (annotations are
hints for the client application, not for the model). That is why the sections go into the
description:

```
Get one order by its id.

Use this tool when:
The user names an order id, such as A-1001.

Do not use this tool for:
Listing or searching orders: ask the assistant instead.
Changing or cancelling an order.

Before calling:
An order id: one the user gave, or one from orders_search.

Returns:
The order's status, amount and customer.
```

A section that is empty is left out with its heading; a tool without sections is served with
its description unchanged. The headings are `DESCRIPTION_SECTIONS` in `app/schemas.py`.

What works for the model:
- Describe what the user wants ("Looking up clients"), not how the tool works.
- In "Not for", name the tool to use instead whenever there is one: a model follows a redirect
  much better than a bare "don't". List only the mix-ups that really happen.
- In "Before calling", say where a needed value comes from ("A client_id from contacts_search").
- Keep it short: all of it has to fit 1,024 characters (see below).

**Classification.** Two fields say what a tool is, for people, for [the register](#the-register)
and for [the agents' prompt](#the-agents-prompt):

- `action_type`: what the tool does to the world. `READ`: it only reads. `PREPARE`: it creates
  or changes something that has no effect until a person acts on it (a draft, a proposal).
  `ACT`: it has an effect outside the conversation (sends, submits, books, deletes). It cannot
  be told from the HTTP method (a search is often a POST), so the author says it, and publishing
  needs it.
- `sensitivity`: the data classification of what the tool returns, one of
  `catalog.sensitivity_levels`. Optional.

A skill has no classification of its own: it is the highest of its tools
(`POST /api/catalog/classification`).

**Deploying.** A `ServedTool` has exactly the fields the MCP server knew before the sections
existed, without `not_for`. So the MCP server needs no change for this, and a field added to
`ToolSpec` only never does. The MCP server refuses fields it does not know and skips that
record: a field added to `ServedTool` needs the MCP server first.

**Draft, then publish.** `PUT` saves a draft and checks single fields only, so a half-finished
tool can be saved. Publishing checks the rest and answers 422 with every problem at once:

- backend: the host of `base_url` is in `catalog.allowed_hosts` (only when that list is not
  empty); `obo` and `app` have scopes; `api_key` has `api_key_ref`.
- tool: its backend exists and is published; `input_schema` is a valid JSON Schema; `select`
  is a valid JMESPath expression; every `{x}` in `path` and every `${args.x}` in the templates
  (`query`, `body`, `headers`, `errors[].message`) is a property of `input_schema`; a template
  holds no other `${...}` (not `${args.x.y}`, not `${args.}`); `sse` only with `mode: sse`; it
  has an `action_type`, and its hints do not say otherwise (READ with the read-only hint off or
  the destructive hint on; PREPARE or ACT with the read-only hint on); its `sensitivity`, when
  it has one, is one of `catalog.sensitivity_levels`.

`POST /api/catalog/tools/check` answers the same problems for a draft without storing it, so
the web app shows them while the admin types.

**Limits on free text.** A tool's `description` has at most 4,000 characters, each section 1,000,
and a whole tool or backend spec at most 50,000 characters as JSON. That one limit covers
everything inside it (templates, `input_schema`, error messages, headers), so there is no limit
per field. The limits are generous on purpose: they stop megabytes stored by accident (a pasted
log, a huge imported schema), since every tool's description and argument schema go into the
agent's context. A text with a NUL character (`\u0000`)
or half of an emoji, which PostgreSQL cannot store, is refused with 422 naming where it is; that
holds for skills too. A published row that breaks a limit is left out of `GET /published` like
any other row that no longer fits, so check existing rows before deploying a lower limit.

**At most 1,024 characters for the agent.** OpenAI and Azure OpenAI refuse a request in which
one tool's description is longer than 1,024 characters, and with it the agent's whole turn
([Microsoft's function calling guide](https://learn.microsoft.com/azure/foundry/openai/how-to/function-calling)
states the limit; it belongs to the API, not to a model version). So publishing checks the text
the agent gets: the description with its sections and their headings (`served().description`).
A draft may be longer; publishing it answers 422, on the last section that is filled. The number is
`AGENT_DESCRIPTION_MAX` in `app/schemas.py`. Tools published before this check are still
served as they are: find them with the query under [Database tables](#database-tables).

A draft is refused (422) already when a single field is wrong, for example `annotations` with a
key other than the MCP hints `title`, `readOnlyHint`, `destructiveHint`, `idempotentHint`,
`openWorldHint`, an `errors[].status` outside 300 to 599, or a `path` placeholder that is not
a plain `{name}`. The MCP server skips a record it cannot read, so what passes here must be
readable there; `tests/data/catalog.mcp.example.json` (a copy of the MCP server's example) is
checked against these models.

**Import from OpenAPI.** The web app's import page lists the endpoints of an OpenAPI 3 spec
(`POST /openapi/operations`) and turns the one the admin chooses into a tool
(`POST /openapi/tool`); it then saves it as a draft with `PUT`, like any other. Nothing else is
stored, not the spec either. The tool may name a backend that does not exist yet: publishing
checks the backend, not the draft. `app/catalog_openapi.py` uses FastMCP's OpenAPI parser (what
`FastMCP.from_openapi` uses) for the schema work: `$ref`s, OpenAPI schemas as JSON Schema, and the
parameters and the JSON body's properties flattened into one `input_schema`. Its map of where
each argument goes becomes the templates: `{order-id}` in the path becomes the argument
`order_id`, a query parameter `query: {"pageSize": "${args.pageSize}"}`, a body property
`body: {"title": "${args.title}"}`; a body that is not an object is one argument. Left out, with
a warning: cookies, and the `Authorization`, `Accept` and `Content-Type` headers. An endpoint
with a body that is not JSON (multipart, form) or another method (HEAD) cannot be imported.
What publishing would still refuse comes back as a warning, and so does a `$ref` that points
nowhere (FastMCP leaves out the parameter or body that uses it and only logs it).

To roll back, restore a revision into the draft and publish it. `GET /published` sends only
what is published **and** enabled, and a tool only when its backend is sent too (a tool whose
backend is disabled is left out). A published row that no longer fits the spec models (saved
before they changed, or edited in the database) is left out as well, with an error in the log
naming it, so the rest of the catalog is still served. Its `version` (also the `ETag`) is a
hash of the content: it changes with every publish or unpublish that changes what the MCP
server gets.

**Who may do what.**

| Who | May |
|---|---|
| Every signed-in user | Read: every `GET` of the catalog, the drafts and the history included |
| A user whose GPN is in `catalog.admin_users` | Also change: save, delete, publish, unpublish, restore |
| Any valid token for this API, also an app-only one | `GET /api/catalog/published` |

Changing is guarded because a tool decides where the MCP server sends the users' tokens. The
GPN comes from the access token's claim named by `user_claims.gpn` and is compared as an exact
string (`012323` is not `12323`). An edit without it answers 403 `Your token has no user_gpn
claim.`; a GPN that is not listed, 403 `You are not in catalog.admin_users.` The web app asks
`GET /api/catalog/access` to know whether to show the edit controls. Changing the list is a
config change and a restart.

`GET /published` accepts a user's token (with this API's scope, as everywhere) and an app-only
token without any role: the MCP server signs in as itself (client credentials, scope
`api://<this API's client id>/.default`). So **any app in the tenant that can get a token for
this API can read the published catalog**. That is why the catalog never holds a secret: a
backend names the MCP server's secret (`api_key_ref`), never its value. (If this API's
enterprise application is set to **Assignment required**, an app needs an app role assignment
to get a token at all.)

**The GPN claim**, once, on **this API's** app registration (the one in `entra.client_id`).
Access tokens are made from the manifest of the API they are for, so the claim must be
configured here, not on the web app's registration:

- The GPN is a directory extension attribute registered on **this** app registration: add it
  under **Token configuration** > **Add optional claim** > **Access**. Entra names it
  `extn.<attribute name>` in the token; put that name in `user_claims.gpn`.
- The GPN is an attribute from elsewhere (for example synced from on-premises by Entra
  Connect, registered on another app): map it with a
  [claims mapping policy](https://learn.microsoft.com/entra/identity-platform/claims-customization-powershell)
  on this API's service principal (`ExtensionID` of the attribute, `JWTClaimType` the claim
  name, e.g. `user_gpn`), and set `acceptMappedClaims` to `true` in this app's manifest.

Then check a token: sign in through the web app, copy its token for this API and decode it
(for example on https://jwt.ms); the claim must be there. A user who signed in before the
change gets it with their next token.

### The register

`GET /api/catalog/register` lists every tool and skill the agents get, in the shape of the
governance template (`app/register.py`), as YAML or JSON:

```yaml
tools:
- name: orders_get
  description: Get one order by its id.
  use_when:
  - The user names an order id, such as A-1001.
  do_not_use_when:
  - 'Listing or searching orders: ask the assistant instead.'
  inputs:
  - 'order_id (string, required): The order id, e.g. A-1001.'
  output: The order's status, amount and customer.
  prerequisites: []
  sensitivity: Internal
  action_type: READ
skills:
- name: order-help
  description: Answer questions about an order. Use when the user names an order id.
  tools: [orders_get]
  sensitivity: Internal
  action_type: READ
```

Nobody writes it: it is made from what is published and enabled, so it cannot differ from what
the agents are served. `inputs` come from the tool's `input_schema`. A skill's entry has its
description (which says when to use it: the only text an agent matches a request against), its
tools, and the classification those tools give it; `unclassified_tools` names the linked tools
that are not in the catalog or have no action type.

## The agents' prompt

The part of an agent's system prompt that is about its tools and skills is not written by hand.
The agent fetches it:

```
GET /api/prompts/published?agentId=workspace&skills=client-insights,contacts
→ {"version": "9c1d0e4b7a2f63e85d10", "agentId": "workspace", "template": "default", "text": "## Your tools\n..."}
```

and puts `text` after its own fixed prompt (fixed text first keeps the model's prompt cache
warm). This API writes the text at that moment, from what is published: the tools of the
catalog, and the conversation's skills (`skills`, in order; without it the agent's default
skills). So publishing a tool or a skill changes every agent's prompt by itself. `version` is a
hash of the text and the `ETag`: poll with `If-None-Match` and a 304 says nothing changed.

**What the text should say.** Not the tools' descriptions again: the model gets those with
every request, and a second copy costs tokens and can contradict the first. The built-in
template (`app/prompt_default.j2`) says what no single description can: which tools there are,
the rules for tools that prepare or act, the tools that return sensitive data, and the skills.

**Templates.** The wording is a [Jinja](https://jinja.palletsprojects.com/templates/) template,
stored per agent with a draft, a published spec and revisions, like a catalog record. Which one
writes an agent's prompt:

1. the agent's own (`name` = its `agentId`), when published
2. the one named `default`, when published
3. the built-in one

What a template may use (`FIELDS` in `app/prompt_render.py`, also in `GET /api/prompts`):

| Name | Holds |
|---|---|
| `agent.id` | The agent's id |
| `tools` | Every tool the agents get. Each: `name`, `group`, `description`, `use_when`, `not_for`, `prerequisites` (lists of lines), `output`, `action_type`, `sensitivity`, `arguments` |
| `groups` | The tools by group. Each: `name`, `tools` |
| `by_action_type` | `by_action_type.READ`, `.PREPARE`, `.ACT`: lists of tools |
| `by_sensitivity` | The tools that name a sensitivity, highest level first. Each: `name`, `tools` |
| `skills` | The conversation's skills. Each: `name`, `description`, `tools`, `action_type`, `sensitivity` |

```jinja
{% if by_action_type.ACT %}
Ask before you call: {{ by_action_type.ACT | map(attribute="name") | join(", ") }}.
{% endif %}
```

- The template runs in Jinja's sandbox, and a name it misspells is an error, not an empty
  place in the prompt. Publishing renders it on what is published now and on an empty catalog,
  and answers 422 with the line when either fails. `POST /api/prompts/preview` does the same
  for a draft.
- The text has at most 30,000 characters. Empty lines at its ends and more than one empty line
  in a row are removed.
- If a published template stops rendering later (the catalog changed under it), it is skipped
  with an error in the log, and the next one in the list above writes the prompt. An agent
  always gets one.

**What it does not do.** The prompt asks the model to wait for a yes before an ACT tool; it
cannot make it. Approval before such a tool runs belongs in the agent (for example a
human-in-the-loop step keyed on the tool's name).

## Skills

A **skill** is a set of instructions an agent loads when it needs them: a `name`, a
`description` of when to use it, `instructions` (the body of a `SKILL.md` file, in markdown) and
optional supporting text `files` (`{"references/api.md": "..."}`). The agent always sees the
names and descriptions of the published skills, and loads a skill's instructions and files only
when it decides to use it. Admins write and publish skills here, so changing a skill needs no
release of the agent. The code is `app/api/routes/skills.py`; its first lines describe the
same.

| Table | Holds |
|---|---|
| `skills` | One row per skill: `name`, `draft` (a `SkillSpec`), `published_revision` (NULL: not published; a foreign key makes sure that revision exists), and who changed and published it, when |
| `skill_revisions` | Every published skill: `name`, `version` (1, 2, ...), `bundle` (the `SkillSpec` as published), `description` (a copy of the bundle's, so the agents' feed need not load bundles), who published it, when. Never changed, and kept when the skill is deleted |
| `agent_skill_defaults` | Per agent id: the skill names, in order, that the agent uses when the user picks none |

**The spec** is `SkillSpec` in `app/schemas.py` (snake_case JSON, like the catalog specs):

- `name`: lowercase letters and digits with single hyphens (`client-insights`), at most 64
  characters; not `published`, `agents` or `deleted`, which are paths of this API.
- `description`: at most 1,024 characters. `instructions`: at most 100,000.
- `files`: at most 20, each at most 100,000 characters. A path is relative, with `/` between its
  parts, without `..`, and not `SKILL.md` (that is `instructions`).
- `tools`: the tools the skill uses, at most 20, each once, as the agent sees them (see below).

**Large texts.** A skill can be about 2 MB (the limits above, all used). Only two answers carry
the texts: `GET /api/skills/{name}` (the draft and the published bundle) and one revision. The
list, the history, the deleted skills and the agents' feed read small values only, which
PostgreSQL picks out of the JSON itself, so they stay quick however large the skills are.

**Linked tools.** A skill lists the tools it uses by the names the agent sees: a catalog tool's
`<group>_<name>` (`contacts_search`), or one of the MCP server's own tools. A name has letters,
digits, `_` and `-` only, at most 64 characters, because model APIs accept nothing else.
- The list is stored with the skill, so each revision keeps the tools it was published with.
- It is **not** checked against the tool catalog, on save or on publish: this API cannot see
  the MCP server's own tools. The web app instead hints at a name that is not a published
  catalog tool.
- `GET /api/skills` returns each skill's `tools`, so the web app can show which skills use a
  tool, for example before someone unpublishes it.
- The agent gets `tools` in the revision it loads. What it does with them (name them to the
  model with the skill, or offer some tools only while a skill that links them is loaded) is
  the agent's choice.

**The life of a skill.**

1. **Draft.** `PUT` saves it and checks only its shape and sizes, so a half-written skill can be
   saved. When two admins edit the same draft at once, the last save wins.
2. **Publish.** Checks that the draft has a description and instructions (422 with every
   problem otherwise) and stores it as the skill's next revision. `published_revision` then
   points at it. Two admins publishing the same skill at once get one revision each, one after
   the other.
3. **Serve.** Agents get the published revision; a new draft changes nothing until it is
   published.
4. **Unpublish, delete, restore.** Unpublishing stops serving the skill and keeps its draft.
   Deleting removes the skill and keeps its revisions. Restoring a revision makes it the draft
   again, also of a deleted skill (`GET /api/skills/deleted` lists them); publish it to serve
   it. Numbering continues after a delete, so revision 3 of a skill always means the same text.

**How an agent loads skills.**

1. It polls `GET /api/skills/published?agentId=<its id>` with the `ETag` of its last answer as
   `If-None-Match`, and gets 304 while nothing changed. The answer lists every published skill
   (`name`, `description`, `revision`) and the agent's `defaultSkills`. If a call fails, it keeps
   the last answer it had.
2. A conversation pins the revision of each skill it uses (`{"contacts": 2}`), so publishing a
   new revision does not change a conversation that is running; new conversations get the new
   one.
3. For each pinned skill it fetches `GET /api/skills/{name}/revisions/{revision}` once and keeps
   it: a revision never changes. That route answers for unpublished and deleted skills too, so
   a pin never breaks.

`defaultSkills` only ever names skills in `items`: a default that was unpublished or deleted is
left out when served (the stored list keeps it, and the web app can show it as missing). An
agent id that has no row gets no defaults. Every published skill is available to every agent;
only the defaults are per agent.

**Who may do what** is the same as for [the tool catalog](#the-tool-catalog): every signed-in
user may read, a user whose GPN is in `catalog.admin_users` may change skills and agents'
defaults, and the two routes the agents call accept any valid token for this API, also an
app-only one. So **any app in the tenant that can get a token for this API can read the
published skills**: never put a secret in a skill.

`tests/data/skills.example.json` shows the two answers an agent reads (the feed and one
revision). The tests check it against the response models; the agent's tests can read it too.

## Calling another API for the user (on-behalf-of)

To call an API such as Microsoft Graph as the signed-in user, the API exchanges the user's
token for one for that API (the [on-behalf-of flow](https://learn.microsoft.com/entra/identity-platform/v2-oauth2-on-behalf-of-flow)),
with `token_on_behalf_of` in `app/core/security.py`. For example (first `uv add httpx`, the
HTTP client for the call itself):

```python
from app.core.security import token_on_behalf_of


@router.get("/me/manager")
async def my_manager(user: CurrentUserDep) -> dict:
    token = await token_on_behalf_of(user, ["https://graph.microsoft.com/User.Read"])
    async with httpx.AsyncClient() as client:
        response = await client.get(
            "https://graph.microsoft.com/v1.0/me/manager", headers={"Authorization": f"Bearer {token}"}
        )
    return response.json()
```

Setup, once, on **this API's** app registration (the one in `entra.client_id`):

1. **Certificates & secrets**: add a client secret; set it as `ENTRA_CLIENT_SECRET` (`.env`
   locally, an app setting in Azure). Until then, `token_on_behalf_of` stops with an error
   naming it; nothing else needs it.
2. **API permissions**: add the other API's delegated permissions (e.g. Microsoft Graph
   `User.Read`) and grant admin consent, because the user never sees a consent prompt for
   this API.

Good to know:

- Each call asks Entra for a token (MSAL Python does not cache on-behalf-of tokens), so call it
  once per request, not in a loop.
- **Conditional Access** (e.g. MFA required for Graph but not for this API): the caller gets
  `401` with `WWW-Authenticate: Bearer error="insufficient_claims", claims="..."`, as Microsoft
  advises. The web app must then get a new token for this API with those claims (MSAL.js:
  `acquireTokenPopup({scopes, claims: atob(claims)})`) and try again. Any other failure: `502`,
  with Entra's reason in the log.
- For production, Microsoft prefers a certificate or a managed identity (federated credential)
  over a client secret; MSAL supports both, so only `msal_app()` would change.

## Adding a route

1. Bodies: request and response models in `app/schemas.py`.
2. A new table or column: add it to `sql/schema.sql` and to `app/models.py`, and run the new
   statement on each database (see [Database tables](#database-tables)).
3. The route, in `app/api/routes/`. It takes `user: CurrentUserDep` and `session: SessionDep`,
   filters on `user.id` and calls `await session.commit()` after a change. A new file needs its
   router included in `app/main.py`, on `api` when it needs sign-in.
4. A test in `tests/`: the `api` fixture is a signed-in client on fresh tables of its own.

## Code quality

| Tool | Does | Command |
|---|---|---|
| [Ruff](https://docs.astral.sh/ruff/) | Formats the code | `uv run ruff format` |
| Ruff | Finds bugs, security and style problems; `--fix` repairs many of them | `uv run ruff check --fix` |
| [ty](https://docs.astral.sh/ty/) | Checks the types | `uv run ty check` |
| pytest | Runs the tests | `uv run pytest` |

The settings are in `pyproject.toml`: the Ruff rule sets, each with a comment saying what it
catches, and one ty setting (a warning fails the check too). ty finds the Python version and
`.venv` by itself. Before you push:

```bash
uv run ruff format --check && uv run ruff check && uv run ty check && uv run pytest
```

ty is still in beta (from Astral, like uv and Ruff), so `uv.lock` pins its version. Upgrade it
on purpose (`uv lock --upgrade-package ty`) and fix anything it newly reports.

VS Code: install the **Ruff** and **ty** extensions to see the same findings while you type.

## uv in short

| Command | Does |
|---|---|
| `uv sync` | Makes `.venv` match `uv.lock` exactly, dev tools included |
| `uv run <command>` | Runs a command in `.venv`; no need to activate it |
| `uv add <package>`, `uv add --dev <package>` | Adds a dependency (or a dev tool) to `pyproject.toml` and `uv.lock` |
| `uv remove <package>` | Removes one |
| `uv lock --upgrade-package <package>`, `uv lock --upgrade` | Moves one package, or all, to the newest allowed version |

Commit `pyproject.toml` and `uv.lock` together.

## Database tables

The tables live in their own schema, `database.schema_name` (`staat`), not in `public`.
`sql/schema.sql` names no schema; the search path decides where its tables go:

```bash
DB="postgresql://<user>@<host>:5432/<database>?sslmode=require"
psql "$DB" -c 'CREATE SCHEMA IF NOT EXISTS staat'
PGOPTIONS='-csearch_path=staat' psql "$DB" -f sql/schema.sql
```

In a SQL tool (pgAdmin, DBeaver, Azure Data Studio), run `CREATE SCHEMA IF NOT EXISTS staat;
SET search_path = staat;` first, then `sql/schema.sql` in the same session.
If the app connects as a different user from the one that made the tables, that user needs
`GRANT USAGE ON SCHEMA staat` and `SELECT, INSERT, UPDATE, DELETE` on its tables (`projects`,
`project_threads`, `catalog_backends`, `catalog_tools`, `catalog_revisions`, `skills`,
`agent_skill_defaults`, `agent_prompts`, `agent_prompt_revisions`, `generated_files`), and only `SELECT, INSERT` on
`skill_revisions`: a published skill
revision must never change, because conversations pin it. (Connecting as the tables' owner
skips these limits, so prefer a separate app user.)
Published tools whose description is longer than the agents' model accepts (they were
published before that check existed, and break the agent's requests):

```sql
-- Each section adds its text, its heading, a blank line before and a line break after.
SELECT name
FROM catalog_tools
WHERE length(published->>'description')
    + coalesce(length(published->>'use_when') + 22, 0)
    + coalesce(length(published->>'not_for') + 28, 0)
    + coalesce(length(published->>'prerequisites') + 18, 0)
    + coalesce(length(published->>'output') + 11, 0) > 1024;
```

`agent_prompts` and `agent_prompt_revisions` (the [agents' prompt](#the-agents-prompt)) and
`generated_files` (`/api/files`) are new tables: on a database that exists already, run
`sql/schema.sql` again to create them. A `generated_files` made by an earlier version of the file
has a `content` column, which the API no longer fills: drop that table first
(`DROP TABLE generated_files;`), then run the file.

Running it again changes nothing. To change a table later, run the `ALTER TABLE ...` statement
on each database yourself, and put the change into `sql/schema.sql` (for new databases) and
`app/models.py`. The tests create their tables from `sql/schema.sql`, so a broken file fails
them.

## Tests

```bash
uv run pytest
```

No database to set up: the tests start their own PostgreSQL 16 once per run (from the
`pixeltable-pgserver` dev package, which brings the PostgreSQL programs inside the Python
package; no Docker) and delete it afterwards. Each database test gets a schema of its own,
made by `sql/schema.sql`. The first start takes a few seconds. Run as root (some dev
containers), the package runs PostgreSQL as a separate `pgserver` user, because PostgreSQL
refuses to run as root.

## Performance

Measured with a load test before and after the last rewrite: requests per second, median of 3
runs, one server process, real token checks, on a laptop with a local PostgreSQL. The numbers
compare versions; they do not forecast production hardware.

| Request | Clients at once | Before | Now |
|---|---|---|---|
| List projects | 16 | 165 | 192 |
| List projects | 64 | 179 | 233 |
| List projects, user with 40 projects | 64 | 150 | 187 |
| People search | 16 | 428 | 1021 |
| People search | 64 | 629 | 981 |
| Move a chat | 16 | 159 | 196 |
| Move a chat | 64 | 137 | 154 |

- The routes are `async def` because the same code with plain `def` routes was slower and, at
  256 clients, stopped answering: its worker threads and its database connections waited for
  each other.
- The token check is a plain `def` on purpose (see above). That costs some speed (an async
  check measured 247 instead of 192 on "list projects" at 16 clients) and in exchange the
  server never freezes while Microsoft's signing keys are fetched.
- At 256 clients one process is overloaded in every version (response times above a second,
  results vary widely between runs). For more load, run more processes
  (`fastapi run --workers 4`) or more instances.

## Deploy

To Azure App Service (Linux) as a zip with everything the app needs; App Service builds nothing.

**Once, on the App Service:**

- Runtime stack: **Python 3.12** (the packages in the zip are built for it).
- Startup Command (Configuration > General settings): `sh startup.sh`
- App settings: `SCM_DO_BUILD_DURING_DEPLOYMENT=false` (the zip is ready to run), `APP_ENV=prod`,
  `DATABASE_PASSWORD=...`, `AZURE_STORAGE_CONNECTION_STRING=...` (the files made for users) and
  `ENTRA_CLIENT_SECRET=...` once the API calls other APIs.
  Optional: `WEB_CONCURRENCY=2` runs two worker processes instead of one (uvicorn reads it); a
  common start is one or two per CPU core of the App Service plan.
- Health check path: `/healthz`.
- Fill in `config.prod.yaml` (database host, the web app's origin) and create the tables
  (see [Database tables](#database-tables)). Optionally set `catalog.allowed_hosts` there to
  restrict the hosts a catalog backend may point at; unset, any host may be published.

**Each deploy** (`az login` first):

```bash
uv run scripts/deploy_azure.py -g <resource-group> -n <app-name>
```

The script builds the zip and deploys it. It picks the zip by itself:

- **full** (about 35 MB): our code and all packages. The first deploy, and whenever the production
  packages in `uv.lock` or the Python version changed. It empties the app folder first.
- **app** (about 0.1 MB): our code only, over the packages of the last full deploy. Every other
  deploy, so a code change is deployed in seconds.

`--dry-run` shows which one it would be. `--kind full` or `--kind app` decides it for you:

- An app deploy does not remove a file you deleted or renamed in the repo; `--kind full` does.
- Which packages the App Service has is recorded in `dist/deployed.json`, on your machine only.
  Use `--kind full` when somebody else deployed other packages since your last full deploy.

By hand, the script does this:

```bash
uv run scripts/build_zip.py full   # or: app
az webapp deploy -g <resource-group> -n <app-name> --type zip --restart true \
  --src-path dist/agent-workspace-api-full.zip --clean true
az webapp deploy -g <resource-group> -n <app-name> --type zip --restart true \
  --src-path dist/agent-workspace-api-app.zip --clean false
```

`Dockerfile` builds an image instead (`fastapi run` on port 8000, non-root user), in case you
move to containers; it is not built or tested here.
