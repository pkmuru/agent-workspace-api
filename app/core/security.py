"""Microsoft Entra ID tokens.

- Incoming: the web app gets an access token for this API with MSAL and sends it as a bearer
  token; `read_access_token` checks it (PyJWT, as Microsoft advises for Python web APIs).
- Outgoing: `token_on_behalf_of` exchanges the user's token for a token for another API,
  such as Microsoft Graph (the on-behalf-of flow, with MSAL Python).
"""

import base64
import functools
import logging
from dataclasses import dataclass, field
from typing import Any

import jwt
import msal
from fastapi import HTTPException, status
from fastapi.concurrency import run_in_threadpool

from app.core.config import credentials, settings

logger = logging.getLogger(__name__)

TENANT = settings.entra.tenant_id
AUTHORITY = f"https://login.microsoftonline.com/{TENANT}"

# v2.0 and v1.0 access tokens name the tenant differently.
ISSUERS = [f"{AUTHORITY}/v2.0", f"https://sts.windows.net/{TENANT}/"]

# The tenant's public signing keys. Nothing is fetched until the first token arrives;
# PyJWKClient then keeps the keys for five minutes.
jwks_client = jwt.PyJWKClient(f"{AUTHORITY}/discovery/v2.0/keys")


@dataclass(frozen=True)
class CurrentUser:
    id: str  # the user's Entra object id (`oid`): the same in every app of the tenant
    name: str
    # The bearer token the user sent, for calls on their behalf. repr=False: never in logs.
    access_token: str = field(repr=False)
    # The user's GPN, from the claim named by user_claims.gpn; None when the token has none.
    gpn: str | None = None
    # Sign-in name (upn, else preferred_username or unique_name) and email (the `email` optional
    # claim); None when the token has neither.
    upn: str | None = None
    email: str | None = None


def read_access_token(token: str) -> dict[str, Any]:
    """Returns the token's claims after checking its signature, expiry, issuer and audience.

    Fits a user's token and an app-only token (a service signed in as itself) alike: both carry
    `oid`, the object id of the user or of the service's service principal.
    Raises jwt.PyJWTError for a token that is not acceptable.
    Blocking: the signing keys are fetched over HTTP when they are not in the cache.
    """
    signing_key = jwks_client.get_signing_key_from_jwt(token)
    return jwt.decode(
        token,
        signing_key.key,
        algorithms=["RS256"],
        audience=settings.entra.api_audience,
        issuer=ISSUERS,
        options={"require": ["exp", "iss", "aud", "oid"]},
    )


@functools.cache
def msal_app() -> msal.ConfidentialClientApplication:
    """This API as an Entra client (its own app registration and client secret).

    Made on first use and then kept (functools.cache): making it contacts Entra, so the app
    starts, and the tests run, without network.
    """
    if credentials.entra_client_secret is None:
        raise RuntimeError("ENTRA_CLIENT_SECRET is not set; it is needed to call another API for the user")
    return msal.ConfidentialClientApplication(
        client_id=settings.entra.client_id,
        client_credential=credentials.entra_client_secret.get_secret_value(),
        authority=AUTHORITY,
    )


async def token_on_behalf_of(user: CurrentUser, scopes: list[str]) -> str:
    """An access token for another API, for this user (on-behalf-of flow).

    `scopes` are the other API's delegated permissions, e.g.
    ["https://graph.microsoft.com/User.Read"]; this API's app registration needs them.
    Every call asks Entra (MSAL does not cache on-behalf-of tokens). MSAL is blocking, so it
    runs on a worker thread and the server keeps answering meanwhile.
    """

    def ask_entra() -> dict[str, Any]:
        return msal_app().acquire_token_on_behalf_of(user_assertion=user.access_token, scopes=scopes)

    result = await run_in_threadpool(ask_entra)
    if "access_token" in result:
        return result["access_token"]

    # Details only in the log: they can describe this API's configuration.
    logger.warning(
        "On-behalf-of token for %s failed: %s %s",
        scopes,
        result.get("error"),
        result.get("error_description"),
    )
    if result.get("claims"):
        # Conditional Access (for example MFA) for the other API: only the web app can ask the
        # user. As Microsoft advises, answer 401 with the claims challenge; the web app gets a
        # new token with these claims (MSAL.js: `claims` option) and tries again.
        claims = base64.b64encode(result["claims"].encode()).decode()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sign in again to meet your organization's access policy.",
            headers={"WWW-Authenticate": f'Bearer error="insufficient_claims", claims="{claims}"'},
        )
    raise HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail="Could not get a token for a downstream service.",
    )
