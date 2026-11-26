"""The Entra token check, with tokens signed by a key made here instead of Entra's."""

import time
from types import SimpleNamespace
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.core import security
from app.core.config import settings

TENANT = settings.entra_tenant_id
AUDIENCE = settings.entra_api_audience[0]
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


def test_a_required_scope_must_be_in_the_token(anonymous, tenant_key, monkeypatch):
    monkeypatch.setattr(settings, "entra_required_scope", "access_as_user")
    assert call(anonymous, f"Bearer {token(tenant_key)}").status_code == 200
    assert call(anonymous, f"Bearer {token(tenant_key, scp='openid access_as_user')}").status_code == 200
    for scp in ("other_scope", None):
        response = call(anonymous, f"Bearer {token(tenant_key, scp=scp)}")
        assert response.status_code == 403
        assert response.json() == {"detail": "Missing required scope"}
