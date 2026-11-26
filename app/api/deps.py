"""Dependencies shared by the routes: the database session and the signed-in user."""

from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_session
from app.core.security import CurrentUser, read_access_token

SessionDep = Annotated[AsyncSession, Depends(get_session)]

# Reads the `Authorization: Bearer <token>` header (401 when it is missing). It also tells the
# API docs (/docs) that these routes take a bearer token.
bearer = HTTPBearer(description="Microsoft Entra ID access token for this API")


def get_current_user(credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)]) -> CurrentUser:
    """The signed-in user, from the access token.

    Not `async` on purpose: FastAPI then runs it on a worker thread, which keeps the (HTTP)
    signing key lookup off the event loop.
    """
    try:
        claims = read_access_token(credentials.credentials)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    # The token must carry this API's scope: the user let the web app call this API for them.
    # A token without it (for example an app-only token from another service) is refused.
    if settings.entra.required_scope not in str(claims.get("scp", "")).split():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Missing required scope")

    return CurrentUser(id=claims["oid"], name=claims.get("name", ""), access_token=credentials.credentials)


CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]
