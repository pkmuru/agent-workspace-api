"""The Entra token check, with tokens signed by a key made here instead of Entra's, and the
on-behalf-of token for other APIs, with a stand-in for MSAL."""

import asyncio
import base64
import time
from types import SimpleNamespace
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core import security
from app.core.config import settings
from app.core.security import CurrentUser

TENANT = settings.entra.tenant_id
AUDIENCE = settings.entra.api_audience[0]
V2_ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"
V1_ISSUER = f"https://sts.windows.net/{TENANT}/"


@pytest.fixture(scope="module")
def tenant_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(autouse=True)
def tenant_signing_keys(tenant_key, monkeypatch) -> None:
    """Stands in for the tenant's published signing keys."""
    fake_client = SimpleNamespace(
        get_signing_key_from_jwt=lambda token: SimpleNamespace(key=tenant_key.public_key())
    )
    monkeypatch.setattr(security, "jwks_client", fake_client)


def token(key: rsa.RSAPrivateKey, **claims: Any) -> str:
    """An access token like Entra's; pass `claim=None` to leave a claim out."""
    payload = {
        "iss": V2_ISSUER,
        "aud": AUDIENCE,
        "exp": int(time.time()) + 300,
        "oid": "00000000-0000-0000-0000-00000000a11a",
        "name": "Anna Keller",
        "scp": "access_as_user",
    } | claims
    return jwt.encode({k: v for k, v in payload.items() if v is not None}, key, algorithm="RS256")


def call(client: TestClient, bearer: str | None):
    headers = {"Authorization": bearer} if bearer else {}
    return client.get("/api/people", headers=headers)


def test_accepts_a_token_for_this_api(anonymous, tenant_key):
    assert call(anonymous, f"Bearer {token(tenant_key)}").status_code == 200
    # v1.0 access tokens carry the other issuer form.
    assert call(anonymous, f"Bearer {token(tenant_key, iss=V1_ISSUER)}").status_code == 200


def test_refuses_a_missing_or_malformed_token(anonymous, tenant_key):
    for bearer in (None, "Bearer not-a-jwt", f"Basic {token(tenant_key)}"):
        response = call(anonymous, bearer)
        assert response.status_code == 401, bearer
        assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "api://the-agent-server"},  # a token for another API
        {"aud": None},
        {"iss": "https://login.microsoftonline.com/another-tenant/v2.0"},
        {"exp": int(time.time()) - 60},
        {"exp": None},
        {"oid": None},  # no user
    ],
)
def test_refuses_a_token_that_is_not_for_this_api_and_user(anonymous, tenant_key, claims):
    response = call(anonymous, f"Bearer {token(tenant_key, **claims)}")
    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid token"}


def test_refuses_a_token_signed_by_someone_else(anonymous):
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert call(anonymous, f"Bearer {token(other_key)}").status_code == 401


def test_refuses_an_unsigned_token(anonymous, tenant_key):
    claims = jwt.decode(token(tenant_key), options={"verify_signature": False})
    unsigned = jwt.encode(claims, key="", algorithm="none")
    assert call(anonymous, f"Bearer {unsigned}").status_code == 401


def test_the_token_must_carry_this_apis_scope(anonymous, tenant_key):
    assert call(anonymous, f"Bearer {token(tenant_key)}").status_code == 200
    assert call(anonymous, f"Bearer {token(tenant_key, scp='openid access_as_user')}").status_code == 200
    # Another scope, or none: an app-only token (a service, no user) has roles instead of scp.
    for scp in ("other_scope", None):
        response = call(anonymous, f"Bearer {token(tenant_key, scp=scp, roles=['Reader'])}")
        assert response.status_code == 403
        assert response.json() == {"detail": "Missing required scope"}


# ---- On-behalf-of tokens (MSAL is replaced, so nothing goes to Entra) ------------------------

USER = CurrentUser(id="oid-1", name="Anna", access_token="incoming-token")
GRAPH = ["https://graph.microsoft.com/User.Read"]


class FakeMsal:
    """Stands in for msal.ConfidentialClientApplication; answers with `response`."""

    def __init__(self, response: dict[str, str]) -> None:
        self.response = response
        self.asked: list[tuple[str, list[str]]] = []

    def acquire_token_on_behalf_of(self, user_assertion: str, scopes: list[str]) -> dict[str, str]:
        self.asked.append((user_assertion, scopes))
        return self.response


def test_on_behalf_of_exchanges_the_users_token(monkeypatch):
    msal = FakeMsal({"access_token": "graph-token"})
    monkeypatch.setattr(security, "msal_app", lambda: msal)
    assert asyncio.run(security.token_on_behalf_of(USER, GRAPH)) == "graph-token"
    assert msal.asked == [("incoming-token", GRAPH)]


def test_on_behalf_of_failure_is_a_502_without_details(monkeypatch):
    msal = FakeMsal({"error": "invalid_grant", "error_description": "AADSTS65001: consent missing"})
    monkeypatch.setattr(security, "msal_app", lambda: msal)
    with pytest.raises(HTTPException) as failure:
        asyncio.run(security.token_on_behalf_of(USER, GRAPH))
    assert failure.value.status_code == 502
    assert "AADSTS" not in failure.value.detail


def test_conditional_access_goes_back_to_the_web_app_as_a_claims_challenge(monkeypatch):
    claims = '{"access_token":{"polids":{"essential":true,"values":["policy-1"]}}}'
    msal = FakeMsal(
        {"error": "interaction_required", "error_description": "AADSTS50076: MFA", "claims": claims}
    )
    monkeypatch.setattr(security, "msal_app", lambda: msal)
    with pytest.raises(HTTPException) as failure:
        asyncio.run(security.token_on_behalf_of(USER, GRAPH))
    assert failure.value.status_code == 401
    challenge = (failure.value.headers or {})["WWW-Authenticate"]
    assert challenge.startswith('Bearer error="insufficient_claims", claims="')
    assert base64.b64decode(challenge.split('claims="')[1].rstrip('"')).decode() == claims


def test_on_behalf_of_needs_the_client_secret():
    with pytest.raises(RuntimeError, match="ENTRA_CLIENT_SECRET"):
        security.msal_app()


def test_the_users_token_is_never_shown():
    assert "incoming-token" not in repr(USER)
