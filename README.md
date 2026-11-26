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

Needs [uv](https://docs.astral.sh/uv/) and a PostgreSQL 13+ (`compose.yaml` starts one with Docker).

```bash
uv sync                         # creates .venv with the exact versions in uv.lock
cp .env.example .env            # fill in ENTRA_TENANT_ID and ENTRA_API_AUDIENCE
docker compose up -d            # PostgreSQL on :5432, matching DATABASE_URL in .env.example
uv run alembic upgrade head     # create / update the tables
uv run fastapi dev              # http://localhost:8000, reloads on change
```

API docs: http://localhost:8000/docs ([Scalar](https://scalar.com)). To try a route, enter an
access token as the bearer token under **Authentication**; it is not stored in the browser.

## Configuration

Environment variables, or `.env` in development. The app refuses to start while a required one
is missing.

| Variable | Required | Meaning |
|---|---|---|
| `ENTRA_TENANT_ID` | yes | Directory (tenant) id |
| `ENTRA_API_AUDIENCE` | yes | Audience(s) of **this API's** app registration, comma separated, e.g. `api://<client-id>,<client-id>` |
| `ENTRA_REQUIRED_SCOPE` | no | A scope every token must carry, e.g. `access_as_user` |
| `DATABASE_URL` | yes | `postgresql://user:password@host:5432/database` (Azure: add `?sslmode=require`) |
| `CORS_ORIGINS` | no | Origins of the web app, comma separated. Default `http://localhost:5173` |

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
app/core/config.py       settings, read once from the environment (and .env)
app/core/db.py           the database engine, and one session per request
app/core/security.py     reads and checks Entra access tokens
app/api/deps.py          what routes ask for: SessionDep, CurrentUserDep
app/api/routes/          health.py, people.py, projects.py
app/models.py            tables (SQLAlchemy)
app/schemas.py           request and response bodies (Pydantic, camelCase JSON)
app/directory.py         the fake people directory
migrations/              Alembic
tests/
```

- **Sign-in.** A token must be signed by the tenant, not expired, issued for this API
  (`ENTRA_API_AUDIENCE`) and carry the user's object id (`oid`). A token for the Agent Server is
  refused, so this API needs its own app registration (or its own scope) and the web app asks for
  a token per service. There is no switch to turn the check off; tests replace the dependency.
- **Whose data.** Every project row has an `owner`, the caller's `oid`, and every statement
  filters on it. Chats are referenced by thread id only; the Agent Server decides who may read
  a chat.
- **Database.** PostgreSQL through SQLAlchemy 2 (async) and psycopg 3. Routes run statements
  (`select`, `update`, `delete`, upsert) and commit themselves. When the database cannot be
  reached, project routes and `/readyz` answer 503 and the rest keeps working.
- **Schema changes** are Alembic migrations, applied as a deploy step and never by the app at
  startup, so the app's database user needs no rights to create tables.
- **`async def` or `def`.** The routes are `async def` and use the async database session: while
  one waits for PostgreSQL, the same process serves other requests. The token check is a plain
  `def` on purpose: it sometimes fetches Microsoft's signing keys over HTTP, a blocking call, and
  FastAPI runs a plain `def` on a worker thread, so the server keeps answering meanwhile. The
  rule for new code: inside `async def`, only `await` async libraries (the session, `httpx`);
  anything blocking goes in a plain `def`. Ruff's `ASYNC` rules catch the common mistakes.

## Adding a route

1. Bodies: request and response models in `app/schemas.py`.
2. A new table or column: change `app/models.py`, run
   `uv run alembic revision --autogenerate -m "add x"` and review the new file in
   `migrations/versions/`.
3. The route, in `app/api/routes/`. It takes `user: CurrentUserDep` and `session: SessionDep`,
   filters on `user.id` and calls `await session.commit()` after a change. A new file needs its
   router included in `app/main.py`, on `api` when it needs sign-in.
4. A test in `tests/`: the `api` fixture is a signed-in client on a freshly migrated database.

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

## Migrations

```bash
uv run alembic upgrade head                           # apply
uv run alembic revision --autogenerate -m "add x"     # after changing app/models.py; review the file
uv run alembic check                                  # fails if models and migrations differ
uv run alembic upgrade head --sql                     # print the SQL instead (e.g. for a DBA)
uv run alembic downgrade -1                           # undo the last one
```

## Tests

The database tests need a PostgreSQL and are skipped without one:

```bash
TEST_DATABASE_URL=postgresql://agent_workspace:agent_workspace@localhost:5432/agent_workspace uv run pytest
```

Each test creates its own schema, runs the migrations into it and drops it afterwards, so the
database's own tables are not touched.

## Performance

PERFORMANCE_PLACEHOLDER

## Deploy

`Dockerfile` builds an image that runs `fastapi run` on port 8000 as a non-root user. Run the
migrations first with the same image and environment: `alembic upgrade head`. Use `/healthz`
and `/readyz` as the liveness and readiness probes.
