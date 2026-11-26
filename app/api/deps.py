"""Dependencies shared by the routes."""

from __future__ import annotations

from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.db import get_session
from app.core.security import CurrentUser, MissingScope, validate_access_token

# Declared so /docs gets an "Authorize" button; auto_error=False to answer 401 ourselves.
bearer = HTTPBearer(auto_error=False, description="Microsoft Entra ID access token for this API")


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


SettingsDep = Annotated[Settings, Depends(get_settings)]


def get_current_user(
    settings: SettingsDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> CurrentUser:
    """The signed-in user. Not `async` on purpose: FastAPI then runs it in a worker thread,
    which keeps the (HTTP) signing key lookup off the event loop."""
    if credentials is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Missing bearer token", {"WWW-Authenticate": "Bearer"}
        )
    try:
        return validate_access_token(credentials.credentials, settings)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Invalid token", {"WWW-Authenticate": "Bearer"}
        ) from exc
    except MissingScope as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Missing required scope") from exc


CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
