"""The database: one engine (a pool of connections) for the app, one session per request."""

from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import settings

# Connecting is lazy: the app starts even when the database is down (see /readyz).
# pool_pre_ping replaces connections that the database or a firewall has closed.
engine = create_async_engine(settings.database_url, pool_pre_ping=True)


async def get_session() -> AsyncGenerator[AsyncSession]:
    """A session for one request. Routes commit themselves; anything uncommitted is rolled back."""
    # expire_on_commit=False: objects stay readable after commit() (in async code, reloading
    # them on access would fail).
    async with AsyncSession(engine, expire_on_commit=False) as session:
        yield session
