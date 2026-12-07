"""Shared fixtures.

Every test talks to the one `app` (app/main.py) through a TestClient. A test takes ONE of
these fixtures (they all set up that same app):

- `anonymous`    the real token check; the database cannot be reached
- `no_database`  signed in as a test user; the database cannot be reached
- `api`          signed in as a test user, on a fresh database schema of its own, made by
                 sql/schema.sql in a PostgreSQL that the tests start themselves. Files are
                 kept in `blobs`, an in-memory blob container, never in Azure.

A test that takes `api` may also take `schema_url`, the URL of that same schema, to read or write
rows directly, and `sign`, to make real access tokens for the routes that check the token
themselves (GET /api/catalog/published and the skills routes the agents call).
"""

import os
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Any, cast

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

# The app reads its settings when it is imported, so these are set before the imports below:
# the tests' settings are config.test.yaml, and the password wins over a local .env.
os.environ["APP_ENV"] = "test"
os.environ["DATABASE_PASSWORD"] = "nothing"
os.environ["AZURE_STORAGE_CONNECTION_STRING"] = ""  # no storage account, even one in .env

import pixeltable_pgserver
from azure.core.exceptions import AzureError, ResourceExistsError, ResourceNotFoundError
from azure.storage.blob import ContentSettings
from azure.storage.blob.aio import ContainerClient
from fastapi import Header
from fastapi.testclient import TestClient
from sqlalchemy import URL, create_engine, make_url, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.deps import get_current_user, get_file_store
from app.core import security
from app.core.config import settings
from app.core.db import get_session
from app.core.security import CurrentUser
from app.core.storage import FileStore
from app.main import app

SCHEMA_SQL = Path(__file__).parent.parent / "sql" / "schema.sql"


def fake_user(
    x_test_user: Annotated[str, Header()] = "anna", x_test_gpn: Annotated[str, Header()] = ""
) -> CurrentUser:
    """Stands in for the Entra token check; a test picks the user with the X-Test-User header,
    and the user's GPN with X-Test-GPN (none by default, as a token without the GPN claim)."""
    return CurrentUser(
        id=x_test_user, name=x_test_user.title(), access_token="test-token", gpn=x_test_gpn or None
    )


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


@pytest.fixture(scope="session")
def database(tmp_path_factory: pytest.TempPathFactory) -> Iterator[URL]:
    """A real PostgreSQL, started once for the whole test run and deleted afterwards.

    pixeltable-pgserver (a dev dependency) brings the PostgreSQL programs inside the Python
    package: no Docker and nothing to install. The first start takes a few seconds.
    """
    with pixeltable_pgserver.get_server(tmp_path_factory.mktemp("pgdata"), cleanup_mode="delete") as server:
        yield make_url(server.get_uri()).set(drivername="postgresql+psycopg")


@pytest.fixture
def schema_url(database: URL) -> Iterator[URL]:
    """A schema of the test's own, with the tables of sql/schema.sql; dropped afterwards."""
    schema = f"test_{uuid.uuid4().hex[:12]}"
    admin = create_engine(database, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        # Only the test schema is on the search path, so nothing here can touch tables in "public".
        url = database.update_query_dict({"options": f"-csearch_path={schema}"})
        create_tables(url)
        yield url
    finally:
        with admin.connect() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture
def api(schema_url: URL, blobs: "MemoryContainer") -> Iterator[TestClient]:
    """Signed in, on a schema of its own, made by sql/schema.sql; files in `blobs`."""
    # NullPool: a connection per request, so none is shared between the test's event loops.
    test_engine = create_async_engine(schema_url, poolclass=NullPool)

    async def get_test_session() -> AsyncIterator[AsyncSession]:
        async with AsyncSession(test_engine) as session:
            yield session

    app.dependency_overrides[get_session] = get_test_session
    app.dependency_overrides[get_current_user] = fake_user
    app.dependency_overrides[get_file_store] = lambda: FileStore(cast(ContainerClient, blobs))
    with TestClient(app) as client:
        yield client


class MemoryContainer:
    """Stands in for an Azure blob container (azure.storage.blob.aio.ContainerClient): the calls
    FileStore makes, with the errors Azure raises. Set `failure` to make every call raise it."""

    def __init__(self) -> None:
        self.blobs: dict[str, tuple[bytes, str | None]] = {}
        self.failure: AzureError | None = None

    def _check(self) -> None:
        if self.failure is not None:
            raise self.failure

    async def upload_blob(
        self, name: str, data: bytes, *, overwrite: bool, content_settings: ContentSettings
    ) -> None:
        self._check()
        if name in self.blobs and not overwrite:
            raise ResourceExistsError("The specified blob already exists.")
        self.blobs[name] = (bytes(data), content_settings.content_type)

    async def download_blob(self, blob: str) -> SimpleNamespace:
        self._check()
        if blob not in self.blobs:
            raise ResourceNotFoundError("The specified blob does not exist.")
        content = self.blobs[blob][0]

        async def readall() -> bytes:
            return content

        return SimpleNamespace(readall=readall)

    async def delete_blob(self, blob: str) -> None:
        self._check()
        if self.blobs.pop(blob, None) is None:
            raise ResourceNotFoundError("The specified blob does not exist.")


@pytest.fixture
def blobs() -> MemoryContainer:
    """The blob container of the `api` fixture."""
    return MemoryContainer()


def create_tables(url: URL) -> None:
    """Runs sql/schema.sql, as you would with psql, so the tests also cover that file."""
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.exec_driver_sql(SCHEMA_SQL.read_text())
    engine.dispose()


@pytest.fixture
def sign(monkeypatch) -> Callable[..., str]:
    """Makes Entra-like access tokens that this API accepts; pass `claim=None` to leave one out.
    The default is a service's app-only token (the MCP server's, an agent's): no `scp`."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    fake_client = SimpleNamespace(
        get_signing_key_from_jwt=lambda token: SimpleNamespace(key=key.public_key())
    )
    monkeypatch.setattr(security, "jwks_client", fake_client)

    def make(**claims: Any) -> str:
        payload = {
            "iss": f"https://login.microsoftonline.com/{settings.entra.tenant_id}/v2.0",
            "aud": settings.entra.api_audience[0],
            "exp": int(time.time()) + 300,
            "oid": "00000000-0000-0000-0000-0000000000cc",  # the service's service principal
        } | claims
        return jwt.encode({k: v for k, v in payload.items() if v is not None}, key, algorithm="RS256")

    return make
