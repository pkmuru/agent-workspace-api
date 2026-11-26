"""Microsoft Entra ID access tokens: the web app gets one with MSAL and sends it as a bearer token."""

from dataclasses import dataclass
from typing import Any

import jwt

from app.core.config import settings

TENANT = settings.entra_tenant_id

# v2.0 and v1.0 access tokens name the tenant differently.
ISSUERS = [f"https://login.microsoftonline.com/{TENANT}/v2.0", f"https://sts.windows.net/{TENANT}/"]

# The tenant's public signing keys. Nothing is fetched until the first token arrives;
# PyJWKClient then keeps the keys for five minutes.
jwks_client = jwt.PyJWKClient(f"https://login.microsoftonline.com/{TENANT}/discovery/v2.0/keys")


@dataclass(frozen=True)
class CurrentUser:
    id: str  # the user's Entra object id (`oid`): the same in every app of the tenant
    name: str


def read_access_token(token: str) -> dict[str, Any]:
    """Returns the token's claims after checking its signature, expiry, issuer and audience.

    Raises jwt.PyJWTError for a token that is not acceptable.
    Blocking: the signing keys are fetched over HTTP when they are not in the cache.
    """
    signing_key = jwks_client.get_signing_key_from_jwt(token)
    return jwt.decode(
        token,
        signing_key.key,
        algorithms=["RS256"],
        audience=settings.entra_api_audience,
        issuer=ISSUERS,
        options={"require": ["exp", "iss", "aud", "oid"]},
    )
