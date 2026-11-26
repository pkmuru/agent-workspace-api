"""Database access: one async engine per app, one session per request."""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine


def create_engine(database_url: str) -> AsyncEngine:
    # Connecting is lazy: the app starts even when the database is down (see /readyz).
    # pool_pre_ping replaces connections that the database or a firewall has closed.
    return create_async_engine(database_url, pool_pre_ping=True)


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """A session for one request. Routes commit themselves; anything uncommitted is rolled back."""
    async with request.app.state.sessionmaker() as session:
        yield session
