"""Dependencies shared by the routes: the database session, the signed-in user, the catalog admin,
the file store."""

from typing import Annotated, Any

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage
from app.core.config import settings
from app.core.db import get_session
from app.core.security import CurrentUser, read_access_token
from app.core.storage import FileStore

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def get_file_store() -> FileStore:
    """Where the files' bytes are kept; 503 when no storage account is configured."""
    if storage.file_store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="File storage is not configured on this server.",
        )
    return storage.file_store


FileStoreDep = Annotated[FileStore, Depends(get_file_store)]

# Reads the `Authorization: Bearer <token>` header (401 when it is missing). It also tells the
# API docs (/docs) that these routes take a bearer token.
bearer = HTTPBearer(description="Microsoft Entra ID access token for this API")

BearerDep = Annotated[HTTPAuthorizationCredentials, Depends(bearer)]


def checked_claims(credentials: HTTPAuthorizationCredentials) -> dict[str, Any]:
    """The token's claims, or 401 when the token is not acceptable (see read_access_token)."""
    try:
        return read_access_token(credentials.credentials)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def require_scope(claims: dict[str, Any]) -> None:
    """The token carries this API's scope: the user let the web app call this API for them.
    403 otherwise."""
    if settings.entra.required_scope not in str(claims.get("scp", "")).split():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Missing required scope")


def get_current_user(credentials: BearerDep) -> CurrentUser:
    """The signed-in user, from the access token.

    Not `async` on purpose: FastAPI then runs it on a worker thread, which keeps the (HTTP)
    signing key lookup off the event loop.
    """
    claims = checked_claims(credentials)
    # A token without this API's scope (for example an app-only token from another service) is
    # refused.
    require_scope(claims)
    gpn = claims.get(settings.user_claims.gpn)
    return CurrentUser(
        id=claims["oid"],
        name=claims.get("name", ""),
        access_token=credentials.credentials,
        gpn=gpn if isinstance(gpn, str) and gpn else None,
    )


CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]


def catalog_edit_refusal(user: CurrentUser) -> str | None:
    """Why the user may not edit the catalog, or None when they may: their GPN must be in
    catalog.admin_users (compared as exact strings, so "012323" is not "12323")."""
    if user.gpn is None:
        return f"Your token has no {settings.user_claims.gpn} claim."
    if user.gpn not in settings.catalog.admin_users:
        return "You are not in catalog.admin_users."
    return None


def require_catalog_admin(user: CurrentUserDep) -> CurrentUser:
    """The signed-in user, who must be a catalog admin (403 otherwise, saying why).

    Changing the catalog is guarded because a tool decides where the MCP server sends the
    agents' users' tokens.
    """
    if refusal := catalog_edit_refusal(user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=refusal)
    return user


CatalogAdminDep = Annotated[CurrentUser, Depends(require_catalog_admin)]


def get_catalog_reader(credentials: BearerDep) -> None:
    """Who may read the published catalog: any valid token for this API.

    That is a user's token (with this API's scope, as for every other route) or an app-only
    token: the MCP server signs in as itself (client credentials), so its token has no `scp`,
    and no role is needed either. get_current_user refuses such a token, so the route that
    uses this one is not under it (see app/main.py).

    So any app in the tenant that can get a token for this API may read the published
    catalog. That is why the catalog never holds a secret: a backend names the MCP server's
    secret (`api_key_ref`), never its value.
    """
    claims = checked_claims(credentials)
    if "scp" in claims:  # a user's token
        require_scope(claims)
