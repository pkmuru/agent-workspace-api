"""Shared fixtures.

Every test talks to the one `app` (app/main.py) through a TestClient. A test takes ONE of
these fixtures (they all set up that same app):

- `anonymous`    the real token check; the database cannot be reached
- `no_database`  signed in as a test user; the database cannot be reached
- `api`          signed in as a test user, on a freshly migrated database schema of its own.
                 Needs TEST_DATABASE_URL (see README) and is skipped without it.
"""

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Annotated

import pytest

# The app reads its settings when it is imported, so the tests' values are set before the
# imports below. They win over a local .env file. Nothing listens on port 1, so the tests can
# never reach a real database by accident.
os.environ["ENTRA_TENANT_ID"] = "11111111-1111-1111-1111-111111111111"
os.environ["ENTRA_API_AUDIENCE"] = "api://agent-workspace-api"
os.environ["ENTRA_REQUIRED_SCOPE"] = ""
os.environ["DATABASE_URL"] = "postgresql://nobody:nothing@127.0.0.1:1/none"
os.environ["CORS_ORIGINS"] = "http://localhost:5173"

from alembic import command
from alembic.config import Config
from fastapi import Header
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.deps import get_current_user
from app.core.db import get_session
from app.core.security import CurrentUser
from app.main import app

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "").strip()
MIGRATIONS = Path(__file__).parent.parent / "migrations"


def fake_user(x_test_user: Annotated[str, Header()] = "anna") -> CurrentUser:
    """Stands in for the Entra token check; a test picks the user with the X-Test-User header."""
    return CurrentUser(id=x_test_user, name=x_test_user.title())


@pytest.fixture(autouse=True)
def reset_overrides() -> Iterator[None]:
    """What one test replaces in the app must not leak into the next test."""
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def anonymous() -> Iterator[TestClient]:
    """The real token check, and a database that cannot be reached."""
    with TestClient(app) as client:
        yield client


@pytest.fixture
def no_database() -> Iterator[TestClient]:
    """Signed in, with a database that cannot be reached."""
    app.dependency_overrides[get_current_user] = fake_user
    with TestClient(app) as client:
        yield client


@pytest.fixture
def api() -> Iterator[TestClient]:
    """Signed in, on a freshly migrated schema of its own."""
    if not TEST_DATABASE_URL:
        pytest.skip("Set TEST_DATABASE_URL to a PostgreSQL database to run the database tests")

    url = make_url(TEST_DATABASE_URL).set(drivername="postgresql+psycopg")
    schema = f"test_{uuid.uuid4().hex[:12]}"
    # Only the test schema is on the search path, so nothing here can touch tables in "public".
    schema_url = url.update_query_dict({"options": f"-csearch_path={schema}"})

    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        migrate(schema_url.render_as_string(hide_password=False))

        # NullPool: a connection per request, so none is shared between the test's event loops.
        test_engine = create_async_engine(schema_url, poolclass=NullPool)

        async def get_test_session() -> AsyncIterator[AsyncSession]:
            async with AsyncSession(test_engine) as session:
                yield session

        app.dependency_overrides[get_session] = get_test_session
        app.dependency_overrides[get_current_user] = fake_user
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
