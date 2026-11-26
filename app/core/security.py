"""Microsoft Entra ID access tokens: the web app gets one with MSAL and sends it as a bearer token."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import jwt

from app.core.config import Settings


@dataclass(frozen=True)
class CurrentUser:
    id: str
    """The user's Entra object id (`oid`): the same in every app of the tenant."""
    name: str


class MissingScope(Exception):
    """The token is valid but does not carry the required scope."""


@lru_cache
def signing_keys(tenant_id: str) -> jwt.PyJWKClient:
    """The tenant's public signing keys; PyJWKClient fetches and caches them."""
    return jwt.PyJWKClient(f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys")


def validate_access_token(token: str, settings: Settings) -> CurrentUser:
    """Checks signature, expiry, issuer, audience and scope.

    Raises jwt.PyJWTError for a token that is not acceptable and MissingScope for a missing scope.
    Blocking: the signing keys are fetched over HTTP.
    """
    tenant = settings.entra_tenant_id
    key = signing_keys(tenant).get_signing_key_from_jwt(token).key
    claims = jwt.decode(
        token,
        key,
        algorithms=["RS256"],
        audience=settings.entra_api_audience,
        # v2.0 and v1.0 access tokens name the tenant differently.
        issuer=[f"https://login.microsoftonline.com/{tenant}/v2.0", f"https://sts.windows.net/{tenant}/"],
        options={"require": ["exp", "iss", "aud", "oid"]},
    )
    scopes = str(claims.get("scp", "")).split()
    if settings.entra_required_scope and settings.entra_required_scope not in scopes:
        raise MissingScope(settings.entra_required_scope)
    return CurrentUser(id=claims["oid"], name=claims.get("name", ""))
