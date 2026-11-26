# Agent Workspace API

Our own API for the Agent Workspace web app: **people search** for the people picker and
**projects** (the user's groups of chats). FastAPI, PostgreSQL, Microsoft Entra ID.

The agents are not here. The web app talks to two services:

```
browser ──(token for the agents)──▶ LangGraph Agent Server   chats, runs      (:2024 locally)
        └─(token for this API)────▶ agent-workspace-api      people, projects (:8000) ──▶ PostgreSQL
```

| Repo | What |
|---|---|
| `agent-workspace-ui` | React app (:5173) |
| `agent-workspace-api` | this service (:8000) |
| `agent-workspace-agents` | reference Agent Server for local development (:2024) |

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
| `config.yaml` | every setting, grouped in sections (`entra:`, `database:`) | yes |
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
| `cors_origins` | List of the web app's origins |
| `DATABASE_PASSWORD` | Credential: environment variable (or `.env`) only |
| `ENTRA_CLIENT_SECRET` | Credential, optional: only to [call another API for the user](#calling-another-api-for-the-user-on-behalf-of) |

## Routes

Everything under `/api` needs `Authorization: Bearer <Entra access token>`. Errors are
`{"detail": "..."}`.

| Route | Does |
|---|---|
| `GET /api/people?q=&limit=` | `{items: [{id, displayName, email, jobTitle, department, officeLocation, phone}]}` |
| `GET /api/projects` | `{items: [{id, name, createdAt, updatedAt, threadIds}]}`: the caller's projects, by name |
| `POST /api/projects` `{name}` | 201 and the project. Name: 1 to 80 characters (422); the caller already has it, in any case: 409 |
| `PATCH /api/projects/{id}` `{name}` | Rename. 404 when it is not the caller's |
| `DELETE /api/projects/{id}` | 204. Its chats are not deleted; they just leave the project |
| `PUT /api/threads/{thread_id}/project` `{projectId}` | 204. Puts the chat in that project (and out of any other); `null` takes it out |
| `GET /healthz` | The process is up (liveness probe, no sign-in) |
| `GET /readyz` | The database answers, else 503 (readiness probe, no sign-in) |
| `GET /docs`, `GET /openapi.json` | API docs (Scalar) and the OpenAPI description they show (no sign-in) |

People search is a fake directory (`app/directory.py`); replace it with Microsoft Graph.

## How it is built

```
app/main.py              the app: CORS, the 503 handler, the routers, the API docs
app/core/config.py       settings (YAML files) and credentials (environment), read once
app/core/db.py           the database engine, and one session per request
app/core/security.py     reads and checks Entra access tokens
app/api/deps.py          what routes ask for: SessionDep, CurrentUserDep
app/api/routes/          health.py, people.py, projects.py
app/models.py            the tables' columns (SQLAlchemy)
app/schemas.py           request and response bodies (Pydantic, camelCase JSON)
app/directory.py         the fake people directory
sql/schema.sql           creates the tables
config.yaml, config.<env>.yaml   settings, no passwords
scripts/build_zip.py     builds the zip for Azure App Service; startup.sh starts it there
tests/
```

- **Sign-in.** A token must be signed by the tenant, not expired, issued for this API
  (`entra.api_audience`), carry the user's object id (`oid`) and this API's scope
  (`entra.required_scope`), so a service's app-only token is refused. A token for the Agent Server is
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
| API docs | scalar-fastapi | Scalar's own package; the page script's version is pinned |
| Tooling | uv, Ruff, ty, pytest | uv, Ruff and pytest are the current standards. ty (from Astral, like uv and Ruff) is chosen for speed; it is beta, so `uv.lock` pins it |
| Test database | pixeltable-pgserver | A real PostgreSQL without Docker or a system install (testcontainers needs Docker, pytest-postgresql an installed PostgreSQL) |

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
`GRANT USAGE ON SCHEMA staat` and `SELECT, INSERT, UPDATE, DELETE` on the two tables.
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
  `DATABASE_PASSWORD=...` (and `ENTRA_CLIENT_SECRET=...` once the API calls other APIs).
  Optional: `WEB_CONCURRENCY=2` runs two worker processes instead of one (uvicorn reads it); a
  common start is one or two per CPU core of the App Service plan.
- Health check path: `/healthz`.
- Fill in `config.prod.yaml` (database host, the web app's origin) and create the tables
  (see [Database tables](#database-tables)).

**Each deploy**, one of two zips:

```bash
# Full: our code and all packages. The first time, and whenever uv.lock changed.
uv run scripts/build_zip.py full
az webapp deploy -g <resource-group> -n <app-name> --type zip \
  --src-path dist/agent-workspace-api-full.zip --clean true

# App only: our code. The packages already on the server stay.
uv run scripts/build_zip.py app
az webapp deploy -g <resource-group> -n <app-name> --type zip \
  --src-path dist/agent-workspace-api-app.zip --clean false
```

`--clean true` empties the app folder first; `--clean false` overwrites only the files in the
zip. So an app-only deploy does not remove a file you deleted or renamed in the repo; the next
full deploy does. Both restart the app. The full zip is about 30 MB, the app zip a few KB.

`Dockerfile` builds an image instead (`fastapi run` on port 8000, non-root user), in case you
move to containers; it is not built or tested here.
