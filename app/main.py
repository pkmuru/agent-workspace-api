"""The application. Development: `fastapi dev`; production: `fastapi run` (see README)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.api.deps import get_current_user
from app.api.routes import health, people, projects
from app.core.config import Settings
from app.core.db import create_engine, create_sessionmaker

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    engine = create_engine(app.state.settings.database_url)
    app.state.sessionmaker = create_sessionmaker(engine)
    yield
    await engine.dispose()


async def database_unavailable(request: Request, exc: Exception) -> JSONResponse:
    """The database cannot be reached (or the pool is exhausted): 503 instead of a bare 500."""
    logger.error("Database unavailable for %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse({"detail": "The database is unavailable."}, status.HTTP_503_SERVICE_UNAVAILABLE)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Builds the app. Tests pass their own settings; otherwise they come from the environment."""
    app = FastAPI(title="Agent Workspace API", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings or Settings()

    # The web app is on another origin and sends a bearer token (no cookies).
    app.add_middleware(
        CORSMiddleware,
        allow_origins=app.state.settings.cors_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
    app.add_exception_handler(OperationalError, database_unavailable)
    app.add_exception_handler(PoolTimeoutError, database_unavailable)

    app.include_router(health.router)
    # Everything under /api needs a signed-in user.
    api = APIRouter(prefix="/api", dependencies=[Depends(get_current_user)])
    api.include_router(people.router)
    api.include_router(projects.router)
    app.include_router(api)
    return app


app = create_app()
