"""The application. Development: `fastapi dev`; production: `fastapi run` (see README)."""

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from scalar_fastapi import AgentScalarConfig, add_scalar_reference
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.api.deps import get_current_user
from app.api.routes import catalog, files, health, people, projects, prompts, skills
from app.core import storage
from app.core.config import settings
from app.core.db import engine

logger = logging.getLogger(__name__)

# The API docs page loads this script. Pinned, so an update is a deliberate change: people paste
# access tokens into that page. Newer versions: https://www.npmjs.com/package/@scalar/api-reference
SCALAR_JS_URL = "https://cdn.jsdelivr.net/npm/@scalar/api-reference@1.84.0"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    yield
    await engine.dispose()  # on shutdown: close the database connections
    await storage.close()  # and the storage account's


# Swagger UI and ReDoc are switched off; /docs is Scalar (below).
app = FastAPI(title="Agent Workspace API", version="0.1.0", lifespan=lifespan, docs_url=None, redoc_url=None)

# The web app is on another origin and sends a bearer token (no cookies).
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
    # Lets the web app read a claims challenge (see token_on_behalf_of in app/core/security.py).
    expose_headers=["WWW-Authenticate"],
)


@app.exception_handler(OperationalError)
@app.exception_handler(PoolTimeoutError)
async def database_unavailable(request: Request, exc: Exception) -> JSONResponse:
    """The database cannot be reached (or every connection is busy): 503 instead of a bare 500."""
    logger.error("Database unavailable for %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "The database is unavailable."},
    )


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    """A body or parameter that does not fit its model: 422 saying what is wrong and where, as
    FastAPI does by default, but without sending the input back. A skill can be megabytes, and
    an input with a broken character could not be sent back as JSON at all."""
    problems = []
    for error in exc.errors():
        problems.append({"type": error["type"], "loc": error["loc"], "msg": error["msg"]})
    return JSONResponse(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, content={"detail": problems})


# The probes need no sign-in; everything under /api does. The published_routers check the token
# themselves: the MCP server and the agents call them with an app-only token, which
# get_current_user refuses. They come first, so `/api/skills/published` is not taken for a
# skill named "published" by `/api/skills/{name}`.
app.include_router(health.router)
app.include_router(catalog.published_router, prefix="/api")
app.include_router(skills.published_router, prefix="/api")
app.include_router(prompts.published_router, prefix="/api")
api = APIRouter(prefix="/api", dependencies=[Depends(get_current_user)])
api.include_router(people.router)
api.include_router(projects.router)
api.include_router(catalog.router)
api.include_router(skills.router)
api.include_router(prompts.router)
api.include_router(files.router)
app.include_router(api)

# API docs at /docs (Scalar), with the token field ready to fill in. Off: the AI chat ("Agent")
# and the developer tools bar (Share, Generate SDK), which send our API description to Scalar's
# cloud.
add_scalar_reference(
    app,
    route="/docs",
    scalar_js_url=SCALAR_JS_URL,
    authentication={"preferredSecurityScheme": "HTTPBearer"},
    agent=AgentScalarConfig(disabled=True),
    show_developer_tools="never",
)
