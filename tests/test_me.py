"""GET /api/me: the signed-in user, from their access token (no database involved)."""

from app.core.config import settings


def test_answers_with_the_signed_in_user(no_database):
    response = no_database.get("/api/me", headers={"X-Test-User": "anna", "X-Test-GPN": "012323"})
    assert response.status_code == 200
    assert response.json() == {"oid": "anna", "name": "Anna", "upn": None, "email": None, "gpn": "012323"}


def test_reads_each_field_from_the_users_token(anonymous, sign):
    token = sign(
        scp=settings.entra.required_scope,
        oid="00000000-0000-0000-0000-0000000000aa",
        name="Anna Keller",
        preferred_username="anna.keller@example.com",  # a v2 token has no upn unless it is configured
        email="anna@example.com",
        **{settings.user_claims.gpn: "012323"},
    )
    response = anonymous.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.json() == {
        "oid": "00000000-0000-0000-0000-0000000000aa",
        "name": "Anna Keller",
        "upn": "anna.keller@example.com",
        "email": "anna@example.com",
        "gpn": "012323",  # a string: the leading zero stays
    }


def test_a_claim_the_token_lacks_is_null(anonymous, sign):
    token = sign(scp=settings.entra.required_scope, upn="anna@example.com")
    response = anonymous.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    body = response.json()
    assert body["upn"] == "anna@example.com"
    assert (body["name"], body["email"], body["gpn"]) == (None, None, None)


def test_requires_a_users_token(anonymous, sign):
    assert anonymous.get("/api/me").status_code == 401
    # An app-only token (no scp), such as the MCP server's own, is no user: refused.
    app_only = anonymous.get("/api/me", headers={"Authorization": f"Bearer {sign()}"})
    assert app_only.status_code == 403
