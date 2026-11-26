"""Probes for the platform (no sign-in): is the process up, and can it serve requests."""

from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import text

from app.api.deps import SessionDep

router = APIRouter(tags=["health"])


@router.get("/healthz")
def alive() -> dict[str, str]:
    """Liveness: the process answers."""
    return {"status": "ok"}


@router.get("/readyz")
async def ready(session: SessionDep) -> dict[str, str]:
    """Readiness: the database answers (503 otherwise, see app/main.py)."""
    await session.execute(text("SELECT 1"))
    return {"status": "ok"}
