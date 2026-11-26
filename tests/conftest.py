"""Shared fixtures.

Tests that need a database use the `api` fixture: set TEST_DATABASE_URL to a PostgreSQL
database (see README); without it those tests are skipped. Each test gets its own schema,
created with the Alembic migrations and dropped afterwards.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI, Header
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, make_url, text

# Importing app.main builds the default app from the environment; give it harmless values.
os.environ.setdefault("ENTRA_TENANT_ID", "unused")
os.environ.setdefault("ENTRA_API_AUDIENCE", "unused")
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from app.api.deps import get_current_user  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.core.security import CurrentUser  # noqa: E402
from app.main import create_app  # noqa: E402

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "").strip()
MIGRATIONS = Path(__file__).parent.parent / "migrations"

TENANT = "11111111-1111-1111-1111-111111111111"
AUDIENCE = "api://agent-workspace-api"
UI_ORIGIN = "http://localhost:5173"
# Nothing listens on port 1: connecting fails at once.
UNREACHABLE_DATABASE = "postgresql://nobody:nothing@127.0.0.1:1/none"


def make_settings(database_url: str = UNREACHABLE_DATABASE, **overrides: Any) -> Settings:
    """Settings that never come from the environment or a .env file."""
    values: dict[str, Any] = {
        "entra_tenant_id": TENANT,
        "entra_api_audience": [AUDIENCE],
        "database_url": database_url,
        "cors_origins": [UI_ORIGIN],
    }
    return Settings(_env_file=None, **(values | overrides))


def fake_user(x_test_user: Annotated[str, Header()] = "anna") -> CurrentUser:
    """Stands in for the Entra token check; a test picks the user with a header."""
    return CurrentUser(id=x_test_user, name=x_test_user.title())


def signed_in(app: FastAPI) -> FastAPI:
    app.dependency_overrides[get_current_user] = fake_user
    return app


@pytest.fixture
def anonymous() -> Iterator[TestClient]:
    """The real token check, and a database that cannot be reached."""
    with TestClient(create_app(make_settings())) as client:
        yield client


@pytest.fixture
def no_database() -> Iterator[TestClient]:
    """Signed in, with a database that cannot be reached."""
    with TestClient(signed_in(create_app(make_settings()))) as client:
        yield client


@pytest.fixture
def api() -> Iterator[TestClient]:
    """Signed in, on a freshly migrated schema of its own."""
    if not TEST_DATABASE_URL:
        pytest.skip("Set TEST_DATABASE_URL to a PostgreSQL database to run the database tests")
    url = make_url(make_settings(TEST_DATABASE_URL).database_url)
    schema = f"test_{uuid.uuid4().hex[:12]}"
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    # Only the test schema is on the search path, so nothing here can touch tables in "public".
    scoped = url.update_query_dict({"options": f"-csearch_path={schema}"})
    try:
        migrate(scoped.render_as_string(hide_password=False))
        app = signed_in(create_app(make_settings(scoped.render_as_string(hide_password=False))))
        with TestClient(app) as client:
            yield client
    finally:
        with admin.connect() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def migrate(database_url: str) -> None:
    """`alembic upgrade head` on this database, so the tests also cover the migrations."""
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    engine = create_engine(database_url)
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    engine.dispose()
