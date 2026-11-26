"""The database: one engine (a pool of connections) for the app, one session per request."""

from collections.abc import AsyncGenerator

from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import credentials, settings

DATABASE_URL = URL.create(
    "postgresql+psycopg",  # psycopg 3, the PostgreSQL driver
    username=settings.database.user,
    password=credentials.database_password.get_secret_value(),
    host=settings.database.host,
    port=settings.database.port,
    database=settings.database.name,
    query={
        "sslmode": settings.database.ssl_mode,
        # The app's tables are in this schema, and only it is on the search path: the queries
        # name tables without a schema (app/models.py), so they find exactly these.
        "options": f"-csearch_path={settings.database.schema_name}",
    },
)

# Connecting is lazy: the app starts even when the database is down (see /readyz).
# pool_pre_ping replaces connections that the database or a firewall has closed.
engine = create_async_engine(DATABASE_URL, pool_pre_ping=True)


async def get_session() -> AsyncGenerator[AsyncSession]:
    """A session for one request. Routes commit themselves; anything uncommitted is rolled back."""
    # expire_on_commit=False: objects stay readable after commit() (in async code, reloading
    # them on access would fail).
    async with AsyncSession(engine, expire_on_commit=False) as session:
        yield session
